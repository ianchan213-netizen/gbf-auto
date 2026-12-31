# -*- coding: utf-8 -*-
"""GBF 自動刷本 —— CDP 版（不搶滑鼠、不搶 foreground）。

與 gbf-auto 完全獨立的另一份實作，兩邊可以分開執行（但不要同時開啟，會互相衝突）。

做法：
- 輸入：CDP `Input.dispatchMouseEvent`（頁面收到的是 isTrusted 真事件，
  但**不會移動你機器的實體游標**、不需要前景視窗）
- 讀遊戲狀態：`Runtime.evaluate` 直接讀 DOM
  （救援一覧每張卡的 HP%、人數、倒數、位置全部是 DOM 元素，不用靠看圖估計）
- 看戰鬥畫面：`Page.captureScreenshot`（TURN 模板比對用）
- 更新頁面：`Page.reload`；返回列表：`Page.navigate`

座標系：**viewport CSS px**（與 `Input.dispatchMouseEvent` 一致）。
列表頁所有按鈕都用 DOM selector／文字定位，不靠座標；
戰鬥畫面是 canvas，只有少數座標常數要校準（`CFG` 有註明）。

停止：console Ctrl+C。
"""

import argparse
import base64
import io
import json
import math
import os
import random
import re
import signal
import sys
import threading
import time
from collections import deque
from datetime import datetime
from urllib.parse import urlsplit
from uuid import uuid4

import numpy as np
from PIL import Image

import cdp
import gbf_config
from battle_refresh import BattleRefresh
from cdp_engine import policy, rewards, salute
from cdp_engine.idle import IdleWatch, IDLE_MAX_SECONDS, fingerprint
from cdp_engine.targets import INTERACTABLE_JS
from cdp_engine.verification import (CHALLENGE_MARK_SELS, FORM_JS, challenge_signals,
                                     prompt_present, verification_tones)
from gbf_runtime import (RT, StopRequested, check_stop, set_phase, sleep_i,
                         stop_requested)

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(HERE, 'gbf_cdp.log')
PORT_FILE = os.path.join(HERE, '.debug_port')
_REF_IMG = Image.open(os.path.join(HERE, 'cdp_engine', 'ref_turn1.png')).convert('L')
REF = np.asarray(_REF_IMG, dtype=float).ravel()
REF_NORM = (REF - REF.mean()) / (REF.std() + 1e-6)
REF_SHAPE = _REF_IMG.size      # ref_turn1.png 的 (w, h)

# ===================== 可調設定 =====================
# 預設值與「設定頁要顯示什麼」都住在 gbf_config.py —— 那是設定的唯一真相來源。
# 啟動時會讀 config.json 覆蓋這裡（見 load_config()／apply_config()），
# 所以命令列版與 UI 版看到的一定是同一組預設值。
CFG = gbf_config.defaults()
# 設定的版本號只有一個來源：`RT.config_rev`（每次 apply_config() +1）。
# 刻意不再另外維護一個模組層的計數器 —— 兩個版本號一定會有人忘記同步。
_PROBE_CACHE = {}      # (RT.config_rev, skip_cutin) -> 已經編好的 PROBE_JS

# 掛上日誌檔：保持單一句柄、超過 5 MB 就輪替（舊版每寫一行都 open/close 一次，
# 而且檔案會無限長大）。
try:
    RT.attach_log_file(LOG_FILE)
except Exception:
    pass

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass


class CaptchaDetected(Exception):
    """Access Verification 出現：一定要立即停止 input，交回人手。"""


class TabLost(Exception):
    """GBF 分頁／CDP 連線不見了。"""


class SupporterOKTimeout(TimeoutError):
    """Quest confirmation timed out on the supporter page or the previous result."""


class UnexpectedOneCycleRaid(RuntimeError):
    """The game opened a raid before this round confirmed entry."""


class NeedsLogin(Exception):
    """停在登入／帳號選擇／遊戲初始設定畫面：要人手介入，不是程式壞了。

    刻意做成例外而不是 `return`：這樣 `run_session()` 才能把「結束原因」
    講清楚（UI 顯示的是結束原因，不是 console 訊息）。
    """


TAB = None          # cdp.CDP 連線
TARGET_ID = None    # 目前連線的 target id
LIST_URL = None     # 返回列表要 navigate 到哪裡
PORT = None
STOPPED = False     # 已經進入安全停止（案發現場都留好了）—— 不再送出任何輸入
BATTLES_DONE = 0
MAX_BATTLES = 0     # >0 時打到這麼多場就正常結束（方便做有界的測試）
KEEP_CHROME = False
SKIP_CUTIN = True   # 偵測到長動畫（cut-in）就 reload 跳過；--no-skip-cutin 可關
ASSIST_PRESET = 1   # 這次執行要用的救援設定（1 = 不看名稱／HP／人數，直接進第一張）
ASSIST_PRESETS = (1, 2, 3, 4)
FAST_REFRESH_POLL = 0.08
ONE_CYCLE_URL = 'https://game.granbluefantasy.jp/#quest/supporter/104061/3'
ONE_CYCLE_RESULT_URL = 'https://game.granbluefantasy.jp/#result/empty/2093624658'
RAID_MENU_SEL = '.btn-raid-menu.menu'
ONE_CYCLE_URL_RE = re.compile(r'^quest/supporter/(\d+)/(\d+)/?$')
ONE_CYCLE_RAID_RE = re.compile(r'raid(?:_multi)?/([0-9]+)/?')


def one_cycle_url_parts(url):
    """從 #quest/supporter/<quest_id>/<type_id> 取出兩個數字；不符合回 None。"""
    if not isinstance(url, str):
        return None
    s = url.strip()
    if not s or len(s) > 500 or any(ch.isspace() or ord(ch) < 32 for ch in s):
        return None
    try:
        parsed = urlsplit(s)
    except ValueError:
        return None
    m = ONE_CYCLE_URL_RE.match(parsed.fragment or '')
    if not m:
        return None
    return m.group(1), m.group(2)


def normalize_one_cycle_url(value):
    """只接受 GBF 官網的 https://game.granbluefantasy.jp/#quest/supporter/<id>/<type>。"""
    if not isinstance(value, str):
        return None
    s = value.strip()
    try:
        parsed = urlsplit(s)
    except ValueError:
        return None
    if (parsed.scheme != 'https' or parsed.netloc != 'game.granbluefantasy.jp'
            or parsed.path not in ('', '/') or parsed.query or parsed.username
            or parsed.password or parsed.port):
        return None
    parts = one_cycle_url_parts(s)
    if not parts:
        return None
    return 'https://game.granbluefantasy.jp/#quest/supporter/%s/%s' % parts


def one_cycle_supporter_ok_selector(url):
    """サポーター OK 的 selector 跟著所選網址的 quest id／type id 走，不用通用 OK。"""
    parts = one_cycle_url_parts(url)
    if not parts:
        return None
    return '.btn-usual-ok[data-quest-id="%s"][data-type-id="%s"]' % parts


ONE_CYCLE_SUPPORTER_OK_SEL = one_cycle_supporter_ok_selector(ONE_CYCLE_URL)
_MOUSE = [300, 300]   # 上次送出到頁面的 hover 位置（CDP 讀不到真實 hover，所以自己記錄）
_VP = [None]

# 最近做過什麼：停止時一起寫進 JSON，方便回放排查
TRAIL = deque(maxlen=40)


def log(*a):
    """印到 console，同時寫進日誌檔（由 RT 負責）並更新執行狀態。"""
    text = ' '.join(str(x) for x in a)
    line = time.strftime('%H:%M:%S') + ' ' + text
    print(line, flush=True)
    try:
        RT.emit(text, ts=line[:8])
    except Exception:
        pass


def note(action, **extra):
    """記錄一個動作到 TRAIL（不印 log，避免洗畫面）。"""
    item = {'t': time.strftime('%H:%M:%S'), 'a': action}
    for key, value in extra.items():
        item[key] = value
    TRAIL.append(item)
    try:
        RT.note_action(item)
    except Exception:
        pass
    return item


def trail_snapshot(n=20):
    return list(TRAIL)[-n:]


# ===================== 模擬真人隨機性 =====================
def rnd(a, b):
    return random.uniform(a, b)


# ===================== 連線管理 =====================
def connect(port, prefer_id=None):
    """連線到 GBF 分頁；回傳 (CDP, target_id)。"""
    target = None
    if prefer_id:
        for t in cdp.list_targets(port):
            if t.get('id') == prefer_id:
                target = t
                break
    if target is None or target.get('type') != 'page':
        target = cdp.find_gbf_target(port, CFG['url_marker'], CFG['title_markers'])
    if not target:
        raise TabLost('找不到 GBF 分頁（請確認 Chrome 開著 game.granbluefantasy.jp）')
    ws_url = target.get('webSocketDebuggerUrl')
    if not ws_url:
        raise TabLost('target 沒有 webSocketDebuggerUrl')
    return cdp.CDP(ws_url), target.get('id')


def bind(port, prefer_id=None):
    global TAB, TARGET_ID
    if TAB is not None:
        try:
            TAB.close()
        except Exception:
            pass
    TAB, TARGET_ID = connect(port, prefer_id)
    _VP[0] = None
    _MOUSE[:] = [300, 300]        # 新 document：hover 位置要重新累積
    try:
        RT.set_chrome(port=port, connected=True)
    except Exception:
        pass
    return TAB


def _send_cdp(method, params=None, timeout=None):
    if isinstance(TAB, cdp.CDP):
        try:
            return TAB.send(method, params, timeout, cancel_event=RT.stop_event)
        except cdp.CDPCancelled as e:
            raise StopRequested('使用者要求立即停止') from e
    return TAB.send(method, params, timeout)


def _evaluate_cdp(expression, timeout=None):
    if isinstance(TAB, cdp.CDP):
        try:
            return TAB.evaluate(expression, timeout, cancel_event=RT.stop_event)
        except cdp.CDPCancelled as e:
            raise StopRequested('使用者要求立即停止') from e
    return TAB.evaluate(expression, timeout)


def cdp_call(method, params=None, timeout=None):
    """只用於安全的讀取／導航 command（這類 command 才可以在斷線重連後重試）。"""
    global TAB
    try:
        return _send_cdp(method, params, timeout)
    except (ConnectionError, TimeoutError, OSError):
        check_stop()
        log('！CDP 連線斷了 -> 重新連線')
        bind(PORT, TARGET_ID)
        return _send_cdp(method, params, timeout)


def evaluate(expression, timeout=None):
    try:
        return _evaluate_cdp(expression, timeout)
    except (ConnectionError, TimeoutError, OSError):
        check_stop()
        log('！CDP 連線斷了 -> 重新連線')
        bind(PORT, TARGET_ID)
        return _evaluate_cdp(expression, timeout)


def send_input(method, params=None, timeout=None):
    """送出不可安全重試的輸入；立即停止時取消尚未完成的 CDP 等待。"""
    return _send_cdp(method, params, timeout)


def page_url():
    return page_info()[0]


def page_title():
    return page_info()[1]


GFB_INFO_JS = "({url: String(location.href), title: String(document.title)})"


def page_info():
    """一次 CDP 呼叫同時拿到網址與標題。

    舊版 `is_gbf_page()` 要打兩次 `Runtime.evaluate`（先讀 location.href，
    再讀 document.title），而它是最常被呼叫的函式 —— 每次點擊前後各一次。
    合併之後等於把最熱的路徑砍掉一半。
    """
    try:
        info = evaluate(GFB_INFO_JS)
    except Exception as e:
        raise TabLost('讀網址／標題失敗：%r' % (e,))
    if not isinstance(info, dict):
        # 正常瀏覽器一定回物件；回別的東西（極端情況／假 TAB）就當作讀不到，
        # 讓上層走「不是 GBF 分頁」的安全路徑，而不是在這裡爆掉。
        return '', ''
    return info.get('url') or '', info.get('title') or ''


def is_gbf_page():
    """GBF 分頁還在嗎？標題／URL 對不上就當作不是（例如 CAPTCHA 頁會變成英文標題）。"""
    try:
        url, title = page_info()
    except TabLost:
        return False
    try:
        RT.set_chrome(connected=True, url=url, title=title)
    except Exception:
        pass
    if CFG['url_marker'] and CFG['url_marker'] not in url:
        return False
    return any(m in title for m in CFG['title_markers'])


# ===================== 畫面：文字／截圖 =====================
def captcha_present(txt):
    return prompt_present(txt, CFG['captcha_markers'])


def check_challenge(state):
    """probe 結果有驗證跡象就立刻拋 CaptchaDetected（由呼叫端負責停機）。"""
    signals = challenge_signals(state)
    if signals:
        raise CaptchaDetected('；'.join(signals[:4]))
    return signals


# ===================== 安全停止：留下完整案發現場 =====================
def _notify(message, title='GBF CDP 已停止', urgent=False):
    """本機通知：console bell + Windows 系統嗶聲（不阻塞、不搶焦點）。

    CFG['notify_popup'] 打開才會額外跳一個 MessageBox。
    """
    try:
        sys.stdout.write('\a')
        sys.stdout.flush()
    except Exception:
        pass

    def _beep():
        try:
            import winsound
            if urgent:
                verification_tones()
            else:
                for freq in (880, 660, 880):
                    winsound.Beep(freq, 180)
        except Exception:
            pass

    try:
        threading.Thread(target=_beep, daemon=True).start()
    except Exception:
        pass

    if not CFG['notify_popup']:
        return

    def _popup():
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, '%s\n\n%s' % (message, title), title,
                0x00000030 | 0x00040000)          # MB_ICONWARNING | MB_TOPMOST
        except Exception:
            pass

    try:
        threading.Thread(target=_popup, daemon=True).start()
    except Exception:
        pass


def _stop_screenshot(tab, port, target_id):
    params = {'format': 'png', 'fromSurface': True, 'captureBeyondViewport': False}
    try:
        if tab is None:
            raise TabLost('沒有可截圖的 Chrome 分頁')
        result = tab.send('Page.captureScreenshot', params, timeout=4)
    except (ConnectionError, TimeoutError, OSError, TabLost):
        if not port or not target_id:
            raise
        target = next((item for item in cdp.list_targets(port)
                       if item.get('id') == target_id and item.get('type') == 'page'), None)
        if not target or not target.get('webSocketDebuggerUrl'):
            raise
        connection = cdp.CDP(target['webSocketDebuggerUrl'])
        try:
            result = connection.send('Page.captureScreenshot', params, timeout=4)
        finally:
            connection.close()
    if not result.get('data'):
        raise TabLost('Chrome 沒有回傳截圖')
    with Image.open(io.BytesIO(base64.b64decode(result['data']))) as image:
        return image.convert('RGB')


def stop_and_capture(reason, kind='stop', extra=None, capture=True, *, tab=None):
    """安全停止：留下截圖 + JSON 案發現場，之後不再送出任何輸入。

    capture=False 用在「使用者自己按停止」的情況：那種情況沒有必要留截圖
    （也少一次 CDP 呼叫），但仍然要寫下原因，方便日後回看。
    """
    global STOPPED
    STOPPED = True
    if kind == 'captcha':
        # 先鳴警報，再做可能較慢的截圖與現場記錄。
        _notify('偵測到驗證頁，已停止自動輸入。%s' % reason, urgent=True)
    now = datetime.now()
    stamp = now.strftime('%Y-%m-%d %H:%M:%S')
    prefix = 'captcha_stop' if kind == 'captcha' else 'stop_%s' % kind
    stem = f'{prefix}_{now:%Y%m%d_%H%M%S_%f}_{uuid4().hex[:8]}'
    source_tab = TAB if tab is None else tab
    port, target_id = (PORT, TARGET_ID) if tab is None else (None, None)
    url = title = ''
    vp = []
    try:
        if source_tab is not None:
            context = source_tab.evaluate(
                '({url:location.href,title:document.title,viewport:[innerWidth,innerHeight]})',
                timeout=2) or {}
            url = context.get('url', '')
            title = context.get('title', '')
            vp = context.get('viewport', [])
    except Exception:
        vp = []
    shot_name = None
    shot_error = None
    if capture:
        try:
            with _stop_screenshot(source_tab, port, target_id) as image:
                image.save(os.path.join(HERE, stem + '.png'))
            shot_name = stem + '.png'
        except Exception as e:
            shot_error = repr(e)
            log('停止截圖失敗', shot_error)
    json_name = stem + '.json'
    record = {
        'time': stamp,
        'kind': kind,
        'reason': reason,
        'url': url,
        'title': title,
        'viewport': vp,
        'battles_done': BATTLES_DONE if tab is None else RT.stats_get('battles_done'),
        'cooldown': {k: CFG[k] for k in ('max3_rest', 'list_wait', 'battle_turn_wait')},
        'screenshot': shot_name,
        'screenshot_error': shot_error,
        'json': json_name,
        'recent_actions': trail_snapshot(20) if tab is None else [],
        'recent_logs': RT.log_entries(limit=200)['entries'],
    }
    if extra:
        record.update(extra)
    try:
        with open(os.path.join(HERE, json_name), 'x', encoding='utf-8') as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log('寫入停止記錄失敗', repr(e))
        json_name = None
    record['json'] = json_name
    log('！' * 24)
    log('！！ 安全停止（%s）：%s' % (kind, reason))
    log('！！ 時間 %s' % stamp)
    log('！！ 網址 %s' % (url or '?'))
    shot_status = shot_name or ('(截圖失敗)' if capture else '(未截圖)')
    log('！！ 現場 %s / %s' % (shot_status, json_name or '(記錄失敗)'))
    log('！' * 24)
    try:
        RT.set_stop_record(record)
        RT.set_phase('error' if kind in ('captcha', 'error', 'offpage', 'disconnect')
                     else 'stopping')
    except Exception:
        pass
    if kind != 'captcha':
        _notify('%s\n%s' % (reason, url or ''))
    return record


def handle_captcha_stop(reason='Access Verification 出現'):
    """向後相容的入口；實際工作交給 stop_and_capture。"""
    return stop_and_capture(reason, kind='captcha')


def read_text():
    txt = evaluate('document.body ? document.body.innerText : ""') or ''
    if captcha_present(txt):
        raise CaptchaDetected('Access Verification：%r' % txt[:80])
    return txt


VIEWPORT_JS = "({x: window.scrollX, y: window.scrollY, w: window.innerWidth, h: window.innerHeight})"


def viewport():
    if _VP[0] is None:
        metrics = cdp_call('Page.getLayoutMetrics')
        vp = metrics.get('cssLayoutViewport') or metrics.get('layoutViewport') or {}
        width = int(vp.get('clientWidth') or 0)
        height = int(vp.get('clientHeight') or 0)
        if not width or not height:
            info = evaluate(VIEWPORT_JS) or {}
            width, height = int(info.get('w') or 0), int(info.get('h') or 0)
        _VP[0] = (width, height)
    return _VP[0]


def refresh_viewport(width, height):
    """用 probe 順便回報的視窗尺寸更新快取。

    舊版快取只在 bind() 時清掉，所以**執行中把 Chrome 視窗拉大或縮小**之後，
    點擊座標會一直被夾在舊的 width/height 裡 —— 這是實測使用者會遇到的情況。
    這裡只在差距夠大（>16px，一定是真的被調整大小）才更新，避免白做工。
    """
    if not width or not height:
        return
    try:
        width, height = int(width), int(height)
    except (TypeError, ValueError):
        return
    cur = _VP[0]
    if cur is None:
        _VP[0] = (width, height)
    elif abs(cur[0] - width) > 16 or abs(cur[1] - height) > 16:
        log('視窗尺寸改變 %sx%s -> %sx%s' % (cur[0], cur[1], width, height))
        _VP[0] = (width, height)


def screenshot():
    """viewport 截圖，scale=1，所以圖上 pixel == viewport CSS px == click 座標。"""
    info = evaluate(VIEWPORT_JS) or {}
    width, height = viewport()          # clientWidth/Height：不包含 scrollbar
    result = cdp_call('Page.captureScreenshot', {
        'format': 'png',
        'fromSurface': True,
        'captureBeyondViewport': False,
        'clip': {'x': int(info.get('x') or 0), 'y': int(info.get('y') or 0),
                 'width': width, 'height': height, 'scale': 1},
    }, timeout=20)
    data = result.get('data')
    if not data:
        raise TabLost('Page.captureScreenshot 沒有回傳圖片')
    return Image.open(io.BytesIO(base64.b64decode(data))).convert('RGB')


def turn_sim(img):
    """TURN1 模板比對；crop 用 viewport CSS 座標（會 resize 到模板大小）。"""
    crop = img.crop(CFG['turn_crop']).convert('L')
    if crop.size != REF_SHAPE:
        crop = crop.resize(REF_SHAPE)
    c = np.asarray(crop, dtype=float).ravel()
    a = (c - c.mean()) / (c.std() + 1e-6)
    return float((a * REF_NORM).mean())


# 畫面狀態：一次 probe 就把「回合、FULL 是否出現、有沒有彈窗、是不是結算頁、
# 有沒有驗證跡象」全部拿回來（小 payload）。
#
# 為什麼要合併：舊版這一圈每輪打兩次 Runtime.evaluate（一次整頁 innerText、
# 一次讀回合），每輪間隔 0.4~0.7 秒、最多跑 90 秒 —— 單場戰鬥約 600 次
# round-trip，而且一半是把整頁 innerText 序列化過 WebSocket。現在一輪只打一次。
#
# - #js-turn-num-count 裡的 num-infoN = 現在第幾回合（TURN1 -> num-info1）
# - .btn-auto 可見 = 戰鬥畫面已經可以出招
# - .btn-usual-ok 可見 = 有彈窗，這時候才值得去做昂貴的 innerText 讀取
PROBE_JS = """
(() => {
  const vis = function (el) {
    if (!el) return false;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };
  const digits = Array.prototype.map.call(
      document.querySelectorAll('#js-turn-num-count > div'), function (e) {
        const m = /num-info(\\d)/.exec(e.className || '');
        return m ? m[1] : '';
      }).join('');
  const frames = [];
  try {
    Array.prototype.forEach.call(document.querySelectorAll('iframe'), function (f) {
      try { frames.push(String(f.src || '')); } catch (e) { frames.push(''); }
    });
  } catch (e) {}
  const marks = [];
  try {
    __MARK_SELS__.forEach(function (s) {
      try { if (document.querySelector(s)) marks.push(s); } catch (e) {}
    });
  } catch (e) {}
  const verificationForm = (__FORM_JS__)(vis);
  __HELPERS__
  const cutin = [];
  try {
    __CUTIN_SELS__.forEach(function (s) {
      try {
        const el = document.querySelector(s);
        const label = String(el?.textContent || '').trim();
        if (label && __displayed(el)) cutin.push(label);
      } catch (e) {}
    });
  } catch (e) {}
  const url = String(document.URL);
  const onQuestResult = url.includes('#result/') || url.includes('#result_multi/');
  const support = __salute();
  const popupSelector = '.pop-show,.pop-usual,.prt-popup,[role="dialog"]';
  const okButtons = [...document.querySelectorAll(__OK_SEL__)];
  let ok = null, okDialog = null, resultView = false;
  if (onQuestResult) {
    const roots = [...document.querySelectorAll('.cnt-result')].filter(__displayed);
    const content = roots.length === 1 ? (roots[0].innerText || '').trim() : '';
    resultView = !!content && !/^loading[. …]*$/i.test(content);
    const controls = 'button,a,[role="button"],[class*="btn-"],[data-button-name],[data-buton-name]';
    const buttons = okButtons.some(__displayed) ? okButtons :
      [...document.querySelectorAll(controls)].filter(el =>
        [el.innerText, el.getAttribute('data-button-name'), el.getAttribute('data-buton-name')]
          .some(v => (v || '').trim().toUpperCase() === 'OK'));
    const hits = buttons.filter(el => /^(?:OK)?$/i.test((el.innerText || '').trim()) &&
      !el.closest('.disabled,.disable,.btn-disabled,.is-disabled,.btn-usual-cancel'))
      .map(__hitPoint).filter(Boolean);
    if (hits.length === 1) {
      ok = hits[0];
      const hit = document.elementFromPoint(...ok);
      const popup = hit?.closest(popupSelector);
      // Only use the clicked button's own dialog, never reward text behind a popup.
      if (popup && __displayed(popup) &&
          ![...popup.querySelectorAll(controls)].some(el =>
            __displayed(el) && !el.contains(hit) && !hit.contains(el) && __hitPoint(el))) {
        okDialog = (popup.innerText || '').trim();
      }
    }
  }
  return {
    turn: onQuestResult && !vis(document.querySelector('#js-turn-num-count')) ? null : digits || null,
    ready: vis(document.querySelector(__AUTO_SEL__)),
    full_active: !!document.querySelector(__AUTO_SEL__) &&
      document.querySelector(__AUTO_SEL__)?.matches(
        '[aria-pressed="true"],.active,.on,.is-active,.btn-auto-on'),
    attack: vis(document.querySelector('.btn-attack-start')),
    epoch: performance.timeOrigin,
    salute: support,
    commandEnd: !onQuestResult && [...document.querySelectorAll('.prt-command-end .btn-result')].some(__displayed),
    battlePopup: !onQuestResult && [...document.querySelectorAll('.pop-show,[role="dialog"]')].some(__displayed),
    ok, okDialog, resultView,
    dialog: !!support || !!ok || okButtons.some(onQuestResult ? __displayed : vis) ||
      (onQuestResult && [...document.querySelectorAll(popupSelector)].some(__displayed)),
    result: url.includes('#result_multi/') || url.includes('#result/empty/'),
    url: url,
    // 與 Page.getLayoutMetrics 的 cssLayoutViewport 同義（不含 scrollbar），
    // 用來偵測「執行中 Chrome 視窗被調整大小」，讓 viewport 快取不會過期。
    w: document.documentElement ? document.documentElement.clientWidth : 0,
    h: document.documentElement ? document.documentElement.clientHeight : 0,
    frames: frames,
    marks: marks,
    verification_form: verificationForm,
    cutin: cutin.join(' ').slice(0, 300)
  };
})()
""".strip()


def _probe_js():
    """已經把 selector 填好的 PROBE_JS，依「設定版本 + 跳動畫開關」快取。

    舊版每一次 `battle_state()` 都對同一段 50 行字串做 4 次 `.replace()`；
    一場戰鬥大約 50 輪，等於每場白做 200 次字串掃描。
    """
    key = (RT.config_rev, bool(SKIP_CUTIN))
    js = _PROBE_CACHE.get(key)
    if js is None:
        # cut-in 的 selector 只在真的要跳過動畫時才編進 probe，不然每輪白做一次查詢
        cutin_sels = list(CFG['cutin_sels']) if SKIP_CUTIN else []
        js = (PROBE_JS
              .replace('__HELPERS__', INTERACTABLE_JS)
              .replace('__FORM_JS__', FORM_JS)
              .replace('__MARK_SELS__', _jstr(list(CHALLENGE_MARK_SELS)))
              .replace('__CUTIN_SELS__', _jstr(cutin_sels))
              .replace('__AUTO_SEL__', _jstr(CFG['full_attack_sel']))
              .replace('__OK_SEL__', _jstr(CFG['ok_sel'])))
        _PROBE_CACHE.clear()          # 只留最新的那一份
        _PROBE_CACHE[key] = js
    return js


def _battle_state_raw():
    """同 battle_state()，但讀取失敗會拋錯；安全前置檢查用（不可以把失敗當成不在戰鬥）。"""
    st = evaluate(_probe_js()) or {}
    refresh_viewport(st.get('w'), st.get('h'))
    return st


_IDLE_WATCH = IdleWatch(observe=lambda value: RT.stats(idle_observation=value))
_IDLE_SAMPLE = 0.0
_IDLE_ENABLED = False


def battle_state():
    """Read the battle probe and monitor sustained inactivity during live runs."""
    global _IDLE_SAMPLE
    try:
        state = _battle_state_raw()
        if (not _IDLE_ENABLED or not RT.running or RT.paused or RT.phase == "rest" or stop_requested()
                or state.get("dialog") or state.get("cutin")
                or not state.get("url", "").startswith("https://game.granbluefantasy.jp/")):
            _IDLE_WATCH.reset()
            _IDLE_SAMPLE = 0.0
            return state
        now = time.monotonic()
        if now >= _IDLE_SAMPLE:
            check_challenge(state)
            state["text"] = read_text()
            _IDLE_SAMPLE = now + 3
            if _IDLE_WATCH.due(state):
                reload("頁面靜止超過隨機 60–100 秒，自動刷新一次")
                _IDLE_SAMPLE = 0.0
                return {}
        return state
    except (CaptchaDetected, StopRequested, NeedsLogin):
        raise
    except Exception as e:
        _IDLE_WATCH.reset()
        _IDLE_SAMPLE = 0.0
        log("讀畫面狀態失敗", repr(e))
        return {}


def check_live_challenge():
    """每次 click 前做不可略過的即時驗證檢查；讀取失敗時讓呼叫端停止動作。"""
    check_challenge(_battle_state_raw())
    read_text()


def turn_number(state=None):
    """現在第幾回合（讀 DOM）；讀不到回傳 None。"""
    st = state if state is not None else battle_state()
    try:
        return int(st.get('turn'))
    except (TypeError, ValueError, AttributeError):
        return None


def wait_battle_ready(timeout=45.0, honor_safe_stop=True, allow_attack=False, *,
                      handle_processing=False, expected_raid=None):
    """等戰鬥畫面出現 FULL 按鈕（＝可以輸入指令），順便取得回合數。

    一次 probe 就同時拿到回合／ready／驗證跡象，不再每輪多打一次 innerText。
    間隔從 poll_min 開始退避到 poll_max。
    """
    deadline = time.time() + timeout
    interval = CFG['poll_min']
    set_phase('wait_ready')
    dismissed = refreshed = extended = False
    raid = expected_raid
    unconfirmed_since = None
    if handle_processing:
        idle = _IDLE_WATCH
        idle.reset()
        hard_end = deadline + IDLE_MAX_SECONDS + CFG['poll_max']
    while True:
        check_stop()                     # 被要求立即停止就不要再等了
        if honor_safe_stop and stop_requested():   # 安全停止：不要在這個時候才進新的一場
            log('收到停止要求 -> 不再等戰鬥畫面')
            return None
        st = _battle_state_raw() if handle_processing else battle_state()
        check_challenge(st)
        if handle_processing:
            url = st.get('url') or ''
            if st.get('result') or (url and not re.fullmatch(
                    r'https://game[.]granbluefantasy[.]jp/#raid(?:_multi)?/[0-9]+/?', url)):
                return None
            if not url:
                if time.time() >= deadline:
                    return None
                sleep_i(interval)
                continue
            if raid and raid != url:
                log('！單次流程：重新整理後戰鬥編號已改變，未點擊 OK')
                return None
            raid = url
            st['text'] = read_text()
            point = _processing_ok(url) if st.get('dialog') else None
            if st.get('dialog') and not point:
                now = time.time()
                if unconfirmed_since is None:
                    unconfirmed_since = now
                if now - unconfirmed_since >= 3 or now >= deadline:
                    log('！單次流程：無法確認回合處理提示，停止')
                    return None
                sleep_i(interval)
                continue
            unconfirmed_since = None
            if point and not dismissed:
                dismissed = click_viewport(
                    point['x'], point['y'], jit=0, label='turn processing OK',
                    guard=lambda x, y: (x, y) == (point['x'], point['y']) and _processing_ok(url) == point)
                if not dismissed:
                    if time.time() >= deadline:
                        return None
                    sleep_i(interval)
                    continue
                log('單次流程：上一回合處理中，已按一次 OK，重新確認戰鬥畫面')
                idle.reset()
            if not st.get('dialog') and st.get('ready') and (turn_number(st) or 0) >= 2:
                return st
            if not refreshed and not stop_requested() and not RT.paused:
                if idle.due(st):
                    fresh = _battle_state_raw()
                    check_challenge(fresh)
                    fresh['text'] = read_text()
                    if (fresh.get('url') != raid or fresh.get('result') or
                            fresh.get('dialog') and not _processing_ok(raid)):
                        return None
                    if fingerprint(fresh) != fingerprint(st):
                        continue
                    before = document_token()
                    if before is None or stop_requested() or RT.paused:
                        return None
                    check_live_challenge()
                    check_stop()
                    reload('單次流程：回合畫面靜止達門檻，防呆刷新一次')
                    refreshed = True
                    if not wait_new_document(before, timeout):
                        return None
                    deadline = time.time() + timeout
                    continue
                if time.time() >= deadline and idle.since is not None:
                    if not extended:
                        log('單次流程：尚未恢復 TURN 2，繼續監測靜止狀態（本次門檻 %.1f 秒）' % idle.limit)
                        extended = True
                    remaining = idle.limit - (idle.now() - idle.since)
                    deadline = min(hard_end, time.time() + max(0, remaining) + CFG['poll_max'])
            else:
                idle.reset()
        elif st.get('salute'):
            return st
        elif not st.get('dialog') and turn_number(st) is not None and (
            st.get('ready') or (allow_attack and st.get('attack')
            and not st.get('dialog') and not st.get('cutin')
            and re.search(r'#raid(?:_multi)?/', st.get('url') or ''))
        ):
            return st
        now = time.time()
        if now >= deadline:
            return None
        sleep_i(min(interval, max(0.05, deadline - now)))
        interval = min(interval * CFG['poll_growth'], CFG['poll_max'])


def document_token():
    """這個 document 的身分；換頁／reload 之後一定會變。讀不到就回傳 None。

    用 `performance.timeOrigin`（這個 document 開始導覽的時間戳）。它是唯讀的，
    所以不需要往頁面寫任何東西 —— 不必像以前那樣在 window 上掛一個
    `__gbfReloadMark`，也就不會污染遊戲自己的全域命名空間、或跟它撞名。
    """
    try:
        return evaluate('performance.timeOrigin')
    except Exception:
        return None


def reload_and_wait_battle(timeout=45.0, allow_attack=False):
    """reload 之後要等**新 document** 真的載入了，否則會點擊到舊 DOM（點不到 FULL）。

    做法：reload 前記下 `performance.timeOrigin`，reload 後見到它變了就是新 document。
    """
    before = document_token()
    reload('battle reset')
    if before is not None:
        wait_new_document(before, timeout)
    return wait_battle_ready(timeout, allow_attack=True) if allow_attack else wait_battle_ready(timeout)


def wait_new_document(before, timeout):
    """等 reload 之後的新 document 真的到達（這期間不要碰 DOM）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        check_stop()
        sleep_i(0.4)
        now = document_token()
        if now is not None and now != before:
            return True
    return False


def find_anim_marker(txt):
    return policy.find_anim_marker(txt, CFG['anim_skip_markers'])


def anim_skip_reason(txt, skips_done, waited, force_due):
    return policy.anim_skip_reason(
        txt, skips_done, waited, force_due,
        markers=CFG['anim_skip_markers'], maximum=CFG['anim_skip_max'],
    )


# ===================== 輸入（CDP，不移動實體游標） =====================
def _dispatch(mouse_type, x, y, buttons, button='none', click_count=0):
    send_input('Input.dispatchMouseEvent', {
        'type': mouse_type,
        'x': float(x),
        'y': float(y),
        'button': button,
        'buttons': buttons,
        'clickCount': click_count,
        'pointerType': 'mouse',
    })


def mouse_move(tx, ty):
    """分幾步 hover 過去（不會移動你機器的游標）。"""
    sx, sy = _MOUSE
    dx, dy = tx - sx, ty - sy
    dist = (dx * dx + dy * dy) ** 0.5
    if dist < 4:
        _dispatch('mouseMoved', tx, ty, 0)
        _MOUSE[0], _MOUSE[1] = tx, ty
        return
    off = rnd(-0.10, 0.10) * dist
    cx = sx + dx * rnd(0.35, 0.65) - dy / dist * off
    cy = sy + dy * rnd(0.35, 0.65) + dx / dist * off
    steps = max(3, min(10, int(dist / 70) + random.randint(1, 3)))
    for i in range(1, steps + 1):
        t = i / steps
        x = int(round((1 - t) ** 2 * sx + 2 * (1 - t) * t * cx + t * t * tx))
        y = int(round((1 - t) ** 2 * sy + 2 * (1 - t) * t * cy + t * t * ty))
        _dispatch('mouseMoved', x, y, 0)
        sleep_i(rnd(0.004, 0.012))
    _dispatch('mouseMoved', tx, ty, 0)
    _MOUSE[0], _MOUSE[1] = tx, ty


def click_viewport(tx, ty, jit=4, label=None, *, guard=None):
    """viewport CSS 座標 click 一下。不需要 foreground，不會搶你的游標。"""
    check_stop()          # 已經被要求立即停止 -> 不要再送出任何輸入
    if not is_gbf_page():
        log('！現在不是 GBF 分頁 -> 不點擊')
        return False
    check_live_challenge()
    width, height = viewport()
    original_x, original_y = tx, ty
    tx += random.randint(-jit, jit)
    ty += random.randint(-jit, jit)
    tx = min(max(tx, 2), max(2, width - 3))
    ty = min(max(ty, 2), max(2, height - 3))
    mouse_move(tx, ty)
    sleep_i(rnd(0.05, 0.20))
    if not is_gbf_page():
        log('！點擊前分頁已經不是 GBF -> 不點擊')
        return False
    check_stop()
    # hover 期間也可能彈出驗證；mousePressed 之前再檢查一次，擋住下一個遊戲動作。
    check_live_challenge()
    if guard is not None:
        if not guard(tx, ty):
            return False
        check_stop()
    _dispatch('mousePressed', tx, ty, 1, 'left', 1)
    sleep_i(rnd(0.03, 0.08))
    _dispatch('mouseReleased', tx, ty, 0, 'left', 1)
    RT.observe_click(tx - original_x, ty - original_y, jit)
    sleep_i(rnd(0.02, 0.06))
    note('click', what=label or 'xy', x=tx, y=ty)
    return True


FIND_JS = """
(() => {
  __HELPERS__
  const want = __WANT__;
  const nodes = document.querySelectorAll('a,button,input,div,span,li,p,label');
  let best = null, bestArea = Infinity;
  for (const el of nodes) {
    if ((el.textContent || '').trim() !== want) continue;
    const r = el.getBoundingClientRect();
    if (r.bottom < 0 || r.top > window.innerHeight) continue;
    if (!__interactable(el)) continue;
    const area = r.width * r.height;
    if (area < bestArea) {
      bestArea = area;
      best = {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
    }
  }
  return best;
})()
""".strip()

POINT_JS = """
(() => {
  __HELPERS__
  const el = document.querySelector(__SEL__);
  if (!el) return null;
  if (el.getBoundingClientRect().bottom < 0) return null;
  if (el.getBoundingClientRect().top > window.innerHeight) return null;
  if (!__interactable(el)) return null;
  const r = el.getBoundingClientRect();
  return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
})()
""".strip()


def click_text(name, jit=2):
    """用文字找按鈕，再用真 CDP click 點擊（不使用 element.click()，避免 isTrusted=false）。"""
    try:
        point = evaluate(_js(FIND_JS, want=name))
    except Exception as e:
        log('click_text 找不到', name, repr(e))
        return False
    if not point:
        log('click_text：畫面沒有「%s」' % name)
        return False
    return click_viewport(int(point['x']), int(point['y']), jit, label='text:%s' % name)


def click_sel(selector, jit=3):
    """用 CSS selector 找按鈕再點擊（不靠座標）。"""
    point = evaluate(_js(POINT_JS, sel=selector))
    if not point:
        log('click_sel：找不到 %s' % selector)
        return False
    return click_viewport(int(point['x']), int(point['y']), jit, label='sel:%s' % selector)


def click_data_name(name, jit=3):
    """支援遊戲使用的兩種屬性拼法。"""
    label = json.dumps(name, ensure_ascii=False)
    return click_sel(f'[data-buton-name={label}],[data-button-name={label}]', jit)


def click_ok(fallback=None):
    """彈窗 OK：GBF 標準 .btn-usual-ok -> 文字『OK』-> 座標。

    （順序對調：`.btn-usual-ok` 幾乎一定存在，可以少一次 JS 查詢和少一行 log 噪音。）
    """
    if click_sel(CFG['ok_sel'], jit=2):
        return True
    if click_text('OK'):
        return True
    if fallback:
        # click_viewport 會在 mousePressed 前重新檢查驗證狀態，未知彈窗不會被盲點。
        log('沒有 OK 元素 -> 用座標', fallback)
        return click_viewport(*fallback)
    return False


def click_close(fallback=None):
    """彈窗「閉じる」：文字 -> 標準 class -> 座標。"""
    if click_text('閉じる'):
        return True
    if click_sel(CFG['close_sel'], jit=2):
        return True
    if fallback:
        log('沒有 閉じる 元素 -> 用座標', fallback)
        return click_viewport(*fallback)
    return False


def _finish_raid_salute(st, expected_url=None):
    """Preset raids share the desktop dialog checks. Read-only probes never send input."""
    if not st or not st.get('salute'):
        return False
    check_stop()
    check_challenge(st)
    if expected_url and st.get('url') != expected_url:
        raise salute.SaluteError('應援前戰鬥已切換，未繼續')

    def read():
        check_stop()
        fresh = _battle_state_raw()
        check_challenge(fresh)
        return fresh

    def press(snapshot):
        point = snapshot['salute']['point']
        return click_viewport(*point, jit=0, label='Salute',
                              guard=lambda x, y: [x, y] == point and salute.same_action(snapshot, read()))

    if not salute.acknowledge(st, read=read, press=press, sleep=sleep_i, emit=log):
        raise salute.SaluteError('應援畫面已變更，未重複操作')
    return_to_list()
    return True


def attack_fallback():
    """One attack only when the battle has no visible FULL control."""
    st = _battle_state_raw()
    check_challenge(st)
    if _finish_raid_salute(st):
        return True
    if (not st or st.get('ready') or not st.get('attack') or not turn_number(st)
            or st.get('dialog') or st.get('result') or st.get('cutin')
            or not re.search(r'#raid(?:_multi)?/', st.get('url') or '')):
        return False
    if not click_sel('.btn-attack-start', jit=0):
        return False
    log('找不到 FULL，已按攻擊，等待 5–10 秒後刷新')
    sleep_i(rnd(5, 10))
    fresh = _battle_state_raw()
    check_challenge(fresh)
    if _finish_raid_salute(fresh, st.get('url')):
        return True
    if fresh.get('result'):
        return_to_list()
        return True
    if fresh.get('url') != st.get('url') or fresh.get('dialog'):
        raise NeedsLogin('攻擊後頁面已變更，未刷新')
    before = document_token()
    if before is None:
        raise NeedsLogin('無法確認戰鬥頁，未刷新')
    reload('attack fallback')
    if not wait_new_document(before, 45):
        raise NeedsLogin('攻擊後刷新未完成，請手動檢查')
    return_to_list()
    return True


def record_fallback():
    global BATTLES_DONE
    BATTLES_DONE += 1
    RT.stats(battles_done=BATTLES_DONE, candidate=None)
    if CFG['unclaimed_every'] and BATTLES_DONE % CFG['unclaimed_every'] == 0:
        clear_unclaimed()
    return bool(MAX_BATTLES and BATTLES_DONE >= MAX_BATTLES)


def click_full():
    """戰鬥畫面的 FULL（自動攻擊）：有 DOM 按鈕就用，沒有才用座標。"""
    if click_sel(CFG['full_attack_sel'], jit=3):
        return True
    return click_viewport(*CFG['full_attack'])


PRESET_STATE_JS = """
(() => {
  const el = document.querySelector(__SEL__);
  if (!el) return {found: false, active: false, supported: false};
  const stateWord = /(^|[\\s_-])(active|selected|current|checked|on)(?=$|[\\s_-])/i;
  const isActive = (node) => {
    const current = node.getAttribute('aria-current');
    return stateWord.test(String(node.className || ''))
        || node.getAttribute('aria-selected') === 'true'
        || node.getAttribute('aria-pressed') === 'true'
        || (!!current && current !== 'false');
  };
  let supported = isActive(el);
  const all = document.querySelectorAll('.btn-search-switch');
  for (let i = 0; i < all.length; i++) {
    if (isActive(all[i])) {
      supported = true;
      break;
    }
  }
  return {found: true, active: isActive(el), supported: supported};
})()
""".strip()


def normalize_assist_preset(value, default=1):
    """救援設定只接受 1／2／3／4；其他值（含壞掉的 API 參數）回到預設 1。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return n if n in ASSIST_PRESETS else default


def assist_preset_selector(preset=None):
    """遊戲的救援設定分頁：設定1～4 → slot1～slot4。"""
    n = normalize_assist_preset(ASSIST_PRESET if preset is None else preset)
    return '.btn-search-switch.slot%d' % n


def assist_raid_name(preset=None):
    """目前救援設定要用的 Raid 名稱；設定 1 不看名稱，回空字串。"""
    n = normalize_assist_preset(ASSIST_PRESET if preset is None else preset)
    if n == 1 and not CFG.get('filter_1', False):
        return ''
    return CFG.get('raid_%d' % n) or ''


def preset_state(selector):
    """盡量讀出目標分頁有沒有選中；讀不到就回 supported=False，由呼叫端用點擊後等待處理。"""
    try:
        return evaluate(_js(PRESET_STATE_JS, sel=selector)) or {}
    except Exception as e:
        log('讀救援設定狀態失敗', repr(e))
        return {}


def ensure_assist_preset(preset=None, timeout=2.0):
    """確保目前在指定的救援設定；回傳 active／switched／missing／unconfirmed。

    遊戲不一定有可靠的「選中」class／aria 可供辨識。有標記就等到目標亮起；
    完全沒有標記時只能像舊版一樣點下去後短暫等待。若完全找不到按鈕或不確認，
    回傳失敗讓主迴圈重試，不要用錯的名單去點卡。
    """
    n = normalize_assist_preset(ASSIST_PRESET if preset is None else preset)
    selector = assist_preset_selector(n)
    state = preset_state(selector)
    if not state.get('found'):
        return 'missing'
    if state.get('active'):
        return 'active'
    log('切換到救援設定 %d（%s）' % (n, selector))
    if not click_sel(selector):
        return 'missing'
    if not state.get('supported'):
        log('救援設定選中標記讀不到 -> 點擊後短暫等待再更新')
        sleep_i(rnd(0.45, 0.75))
        return 'switched'
    polls = max(1, int(float(timeout) / FAST_REFRESH_POLL))
    for _ in range(polls):
        check_stop()
        sleep_i(FAST_REFRESH_POLL)
        if preset_state(selector).get('active'):
            sleep_i(rnd(0.25, 0.45))       # 等名單把新分頁的卡片畫出來
            return 'switched'
    return 'unconfirmed'


RETREAT_MENU_POINT_JS = """
(() => {
  __HELPERS__
  // 不要檢查整個 popup 的 pointer-events：GBF 的覆蓋層可能設 none，真正可點的
  // 按鈕子元素再設 auto。只認「撤退按鈕自己確實可點」。
  const pops = document.querySelectorAll('.pop-raid-menu');
  const sels = ['.btn-withdrow', '.btn-withdraw'];
  for (let j = 0; j < pops.length; j++) {
    for (let i = 0; i < sels.length; i++) {
      const el = pops[j].querySelector(sels[i]);
      if (!el || !__interactable(el)) continue;
      const r = el.getBoundingClientRect();
      return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
    }
  }
  return null;
})()
""".strip()


RAID_MENU_POINT_JS = """
(() => {
  __HELPERS__
  const els = document.querySelectorAll(__SEL__);
  for (let i = 0; i < els.length; i++) {
    if (!__interactable(els[i])) continue;
    const r = els[i].getBoundingClientRect();
    return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
  }
  return null;
})()
""".strip()


RETREAT_CONFIRM_POINT_JS = r"""
(() => {
  __HELPERS__
  if (!/^#raid(?:_multi)?\/[0-9]+\/?$/.test(location.hash)) return null;
  if ([...document.querySelectorAll('.prt-command-end.retire,.prt-loading,.loading,[aria-busy="true"]')]
      .some(__displayed)) return null;
  const clean = s => String(s || '').normalize('NFKC').replace(/[\u200b-\u200f]/g,'')
    .trim().replace(/\s+/g,' ');
  const boxes = [...document.querySelectorAll('.pop-result-withdraw,.pop-usual,.pop-show,.prt-popup,[role="dialog"]')]
    .filter(box => __displayed(box) && !box.matches('.pop-raid-menu'));
  // Nested wrappers can represent one popup. Do not mix its warning with
  // buttons from a second popup that opened over it.
  const dialogs = boxes.filter(box => !boxes.some(other => other !== box && box.contains(other)));
  if (dialogs.length !== 1) return null;
  const controls = 'button,a,[role="button"],[class*="btn-"],[data-button-name],[data-buton-name]';
  const confirmWord = /撤退確認|撤退しますか|バトルを撤退し|バトルから撤退し/;
  const english = /^(?:confirm retreat|retreat confirmation|(?:are you sure you want to |do you want to )?retreat(?: from (?:this |the )?(?:raid )?battle)?\?)$/i;
  const loss = /if you retreat, the items, rupies, and exp that you collected will be lost[.!]?/i;
  const turn = [...document.querySelectorAll('#js-turn-num-count > div')]
    .map(e => /num-info(\d)/.exec(e.className)?.[1] || '').join('');
  const hits = new Map();
  const box = dialogs[0];
  const raw = box.innerText || '';
  const message = clean(raw);
  const withdraw = boxes.some(el => el.classList.contains('pop-result-withdraw'));
  // The English loot warning has a red Retreat button, often without an OK label.
  const loot = loss.test(message) && (withdraw || /loot collected/i.test(message));
  const known = loot || confirmWord.test(message) ||
    raw.split(/\r?\n/).some(line => english.test(clean(line))) ||
    (withdraw && /撤退した場合|^(?:Retreat|撤退)(?: Cancel Retreat)?$/i.test(message));
  if (!known) return null;
  for (const button of box.querySelectorAll(controls)) {
    if (button.matches('.btn-usual-cancel,.btn-usual-close,.disabled,.disable') ||
        button.closest('.pop-raid-menu,[aria-busy="true"]')) continue;
    const name = clean(button.innerText || button.getAttribute('aria-label') ||
                       button.getAttribute('title'));
    const named = /^(?:Retreat|撤退(?:する)?)$/i.test(name);
    const ok = button.matches('.btn-usual-ok') && /^(?:OK)?$/i.test(name);
    if (!named && !ok) continue;
    const p = __hitPoint(button);
    if (!p) continue;
    hits.set(button, {x:p[0], y:p[1], label:name || 'OK', message, turn,
                      url:location.href, epoch:performance.timeOrigin});
  }
  return hits.size === 1 ? [...hits.values()][0] : null;
})()
""".strip()


RETIRE_DONE_JS = """
(() => {
  __HELPERS__
  // 實測 GBF 確認撤退後 URL 仍是 #raid/...，但戰鬥 DOM 會切到
  // .prt-command-end.retire 並出現 .btn-result（畫面右側的「Next ▶」）。
  // 這就代表撤退已完成；下一步由 _click_retire_next_and_wait_result() 按它一次。
  const box = document.querySelector('.prt-command-end.retire');
  if (!box || !__displayed(box)) return false;
  const result = box.querySelector('.btn-result');
  return !!(result && __visible(result));
})()
""".strip()


RETIRE_NEXT_POINT_JS = """
(() => {
  __HELPERS__
  // 實測 2026-12-24：確認撤退後 .prt-command-end.retire 裡的 .btn-result 就是
  // 畫面右側的「Next ▶」（按鈕本身沒有文字，不能用文字找）。只認撤退完成框
  // 裡那一顆，而且中心點真的點得到；其他 .btn-result 或別處的 Next 圖示不碰。
  const boxes = document.querySelectorAll('.prt-command-end.retire');
  for (let i = 0; i < boxes.length; i++) {
    const el = boxes[i].querySelector('.btn-result');
    if (!el || !__interactable(el)) continue;
    const r = el.getBoundingClientRect();
    return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
  }
  return null;
})()
""".strip()


def retreat_menu_point():
    """戰鬥選單裡的「撤退」按鈕（只有選單打開且在畫面上才會有座標）。"""
    return evaluate(_js(RETREAT_MENU_POINT_JS))


def raid_menu_point():
    """右上角戰鬥 menu：頁面可能有多個同 class 的重疊節點，逐一找真正可點的那個。"""
    return evaluate(_js(RAID_MENU_POINT_JS, sel=RAID_MENU_SEL))


def retreat_confirm_point():
    """Return a single confirmed Retreat action and its dialog/document identity."""
    return evaluate(_js(RETREAT_CONFIRM_POINT_JS))


def one_cycle_retired():
    """畫面上是否已進入 GBF 的「撤退完成」狀態（.prt-command-end.retire）。"""
    try:
        return bool(evaluate(_js(RETIRE_DONE_JS)))
    except (StopRequested, CaptchaDetected, NeedsLogin):
        raise
    except Exception as e:
        log('讀撤退完成狀態失敗（先不當作完成）', repr(e))
        return None


def retire_next_point():
    """撤退完成畫面的 Next（.prt-command-end.retire .btn-result）座標；不可點回 None。"""
    return evaluate(_js(RETIRE_NEXT_POINT_JS))


def reload(tag='reload'):
    """等同 F5（用 CDP，不需要前景視窗）。"""
    cdp_call('Page.reload', {'ignoreCache': False}, timeout=25)
    note('reload', tag=tag)
    log(tag, '-> Page.reload')
    return True


# ===================== 救援一覧：DOM 讀取／捲動 =====================
CARDS_JS = """
(() => {
  __HELPERS__
  const RAID = __RAID__;
  const MATCH_NAME = __MATCH_NAME__;
  const out = [];
  // 實測 raids 名字可能是全形「ＨＬ」，設定則常打成半形「HL」；NFKC 正規化後再比對。
  const norm = (s) => String(s || '').normalize('NFKC').replace(/\\s+/g, ' ').trim().toLowerCase();
  const RAID_NORM = norm(RAID);
  const cards = document.querySelectorAll(__CARD_SEL__);
  for (let i = 0; i < cards.length; i++) {
    const c = cards[i], r = c.getBoundingClientRect();
    if (r.width < 40 || r.height < 30) continue;
    // 看不到的卡片不要當成候選：選中了卻點不到，會讓主迴圈一直重選同一張。
    // （這裡只用 __visible，因為候選本來就可能還在畫面外，要靠捲動才進得來。）
    if (!__visible(c)) continue;
    const q = (s) => { const e = c.querySelector(s); return e ? (e.textContent || '').trim() : ''; };
    const name = q('.txt-raid-name');
    if (MATCH_NAME && RAID && norm(name).indexOf(RAID_NORM) < 0) continue;
    let hp = null;
    const g = c.querySelector('.prt-raid-gauge-inner');
    if (g) { const m = /([0-9.]+)%/.exec(g.style.width || ''); if (m) hp = parseFloat(m[1]); }
    let count = null, cap = null;
    // 實測 2026-12-24：人數不再固定 /6 —— 同一張列表有 1/6、1/18、5/30。
    // 讀成「目前人數 / 上限」；滿員與否用 cap 判斷。
    const m2 = /([0-9]+)\\s*\\/\\s*([0-9]+)/.exec(q('.prt-flees-in'));
    if (m2) {
      count = parseInt(m2[1], 10);
      cap = parseInt(m2[2], 10);
      if (!(cap > 0)) cap = null;
    }
    out.push({i: i, name: name, count: count, cap: cap, hp: hp,
              time: q('.prt-remaining-time'), request: q('.txt-request'),
              top: Math.round(r.top), bottom: Math.round(r.bottom)});
  }
  return out;
})()
""".strip()

SCROLL_JS = """
(() => {
  const cards = document.querySelectorAll(__CARD_SEL__);
  const first = cards[0];
  let box = first ? first.parentElement : null;
  while (box && box !== document.documentElement) {
    const st = getComputedStyle(box);
    if ((st.overflowY === 'auto' || st.overflowY === 'scroll')
        && box.scrollHeight - box.clientHeight > 5) break;
    box = box.parentElement;
  }
  if (!box || box === document.documentElement) return {ok: false, reason: 'no scroll box'};
  const before = box.scrollTop;
  __ACTION__
  return {ok: true, before: Math.round(before), after: Math.round(box.scrollTop),
          max: box.scrollHeight - box.clientHeight};
})()
""".strip()

CARD_POINT_JS = """
(() => {
  __HELPERS__
  const cards = document.querySelectorAll(__CARD_SEL__);
  const c = cards[__I__];
  if (!c) return null;
  c.scrollIntoView({block: 'center'});
  const g = c.querySelector(__GAUGE__) || c;
  const r = g.getBoundingClientRect();
  if (r.bottom < 4 || r.top > window.innerHeight - 4) return null;
  if (!__interactable(g)) return null;
  return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
})()
""".strip()


def _js(template, **kw):
    out = template.replace('__HELPERS__', INTERACTABLE_JS)
    for key, value in kw.items():
        out = out.replace('__%s__' % key.upper(), json.dumps(value, ensure_ascii=False))
    return out


def _jstr(value):
    """放入 Python 字串到 JS 表達式（保留日文，方便看 log）。"""
    return json.dumps(value, ensure_ascii=False)


def list_cards(match_name=True):
    """讀目前 DOM 裡的救援卡；match_name=False 連名稱都不篩（救援設定 1／指紋用）。"""
    return evaluate(_js(CARDS_JS, raid=assist_raid_name(), card_sel=CFG['card_sel'],
                        match_name=bool(match_name))) or []


def list_fingerprint(cards):
    """列表內容的輕量指紋：不含位置，只比對名稱／HP／人數／倒數／救援者。"""
    return tuple(
        (c.get('i'), c.get('name'), c.get('count'), c.get('hp'),
         c.get('time'), c.get('request'))
        for c in (cards or [])
    )


def wait_fresh_candidate(old_fp, timeout=6.0):
    """救援設定 1 的快速等待：名單一更新就回傳第一張卡，不掃描、不排序。

    回傳 (狀態, 卡片)：狀態是 candidate／dialog／timeout。只有卡片指紋真的
    變了才接受，避免按到更新前已經在畫面上的舊卡；代價是若更新後內容完全
    相同（例如一筆新救援都沒有），會沿用原本的 6 秒上限後重新更新。
    """
    deadline = time.time() + float(timeout)
    polls = 0
    while time.time() < deadline:
        polls += 1
        check_stop()
        sleep_i(FAST_REFRESH_POLL)
        # 快速輪詢每 4 次（約 0.32 秒）順便做一次安全檢查；平常不讀整頁 innerText。
        if polls == 1 or polls % 4 == 0:
            st = battle_state() or {}
            check_challenge(st)
            if st.get('dialog'):
                txt = read_text()
                if dismiss_ended_dialog(txt) or dismiss_max3_dialog(txt):
                    return 'dialog', None
        cards = list_cards(match_name=False)
        if cards and list_fingerprint(cards) != old_fp:
            RT.stats(cards_seen=len(cards))
            return 'candidate', cards[0]
    return 'timeout', None


def _scroll(action):
    # action 是 JS 語句，不可以 json 編碼（否則會變成一條無作用的字串）
    js = SCROLL_JS.replace('__CARD_SEL__', _jstr(CFG['card_sel'])).replace('__ACTION__', action)
    try:
        return evaluate(js) or {}
    except Exception as e:
        log('scroll 失敗', repr(e))
        return {}


def scroll_top():
    return _scroll('box.scrollTop = 0;')


def scroll_bottom():
    return _scroll('box.scrollTop = box.scrollHeight;')


def scroll_step():
    """向下捲一頁；回傳 scrollTop 有沒有變。"""
    r = _scroll('box.scrollTop = before + Math.round(box.clientHeight * %s);' % CFG['list_scroll_ratio'])
    return bool(r.get('ok')) and r.get('before') != r.get('after')


def click_card(index):
    """把卡片捲到畫面中再點擊（回傳 True 代表點擊到）。"""
    point = evaluate(_js(CARD_POINT_JS, card_sel=CFG['card_sel'], gauge=CFG['gauge_sel'], i=index))
    if not point:
        log('卡片 %d 點不到（捲不進畫面？）' % index)
        return False
    return click_viewport(int(point['x']), int(point['y']))


def preset_thresholds(preset=None):
    n = normalize_assist_preset(ASSIST_PRESET if preset is None else preset)
    return CFG.get('hp_thresholds_%d' % n) or CFG['hp_thresholds']


def ok_cand(v):
    # Pre-capacity snapshots used six players. Keep the console's proportional tiers.
    capacity = v.get('cap')
    return policy.eligible(v.get('count'), v.get('hp'),
                           6 if capacity is None else capacity,
                           preset_thresholds(), proportional=True)


is_priority_candidate = policy.is_priority_candidate


def find_candidate_on_list(max_scrolls=None):
    """由頂掃到底：先選擇任何 1 人參戰且 HP90+ 的；沒有就回傳第一個符合原規則的候選。"""
    if max_scrolls is None:
        max_scrolls = CFG['list_scroll_max']
    scroll_top()
    sleep_i(rnd(0.2, 0.4))
    first_normal = None
    last_sig = None
    seen_names = []          # 這輪掃到的卡片名稱（沒有候選時要告訴使用者他看到了什麼）
    for step in range(max_scrolls + 1):
        check_stop()
        cards = list_cards()
        RT.stats(cards_seen=len(cards))
        log('view' if step == 0 else 'view(scroll%d)' % step,
            [(c['i'], c['count'], c['hp'], (c.get('name') or '')[:14]) for c in cards])
        for c in cards:
            name = (c.get('name') or '').strip()
            if name and name not in seen_names:
                seen_names.append(name)
        eligible = [c for c in cards if ok_cand(c)]
        priority = next((c for c in eligible if is_priority_candidate(c)), None)
        if priority:
            return priority
        if first_normal is None and eligible:
            first_normal = eligible[0]
        sig = [(c['i'], c['time'], c['request']) for c in cards]
        if sig == last_sig:          # 捲完都沒有新卡 -> 已經到底，不用再捲
            break
        last_sig = sig
        if step >= max_scrolls:
            break
        if not scroll_step():
            # 捲不動（可能已經到底）：再確認一次是不是真的到底
            before = _scroll('') or {}
            if not before.get('ok') or before.get('after') == before.get('max'):
                break
            scroll_bottom()
        sleep_i(rnd(0.35, 0.6))
    if first_normal is None:
        # 這是全新使用者最常見的「什麼都沒發生」：raid 名稱對不上，或 HP／人數
        # 都不到門檻。把「設定的名字」與「實際看到的名字」一起印出來，才查得下去。
        log('！這輪沒有可打的候選。設定的 Raid 名稱（救援設定 %d）＝%r'
            % (ASSIST_PRESET, assist_raid_name()))
        log('！列表上看到的名稱：%s' % ('、'.join(seen_names[:8]) if seen_names else '(一張卡都沒掃到)'))
        log('！名字對不上就改「救援設定 %d Raid 名稱」（控制台 → 設定）；都沒有卡就想一下'
            '目前救援設定的列表是不是空的，或 HP 門檻太高。' % ASSIST_PRESET)
    return first_normal


# ===================== 彈窗／返回 =====================
def is_list_screen(txt):
    return all(s in txt for s in ('救援依頼一覧', '新着マルチ', '救援検索'))


is_max3_dialog = policy.is_limit


def dismiss_ended_dialog(txt):
    if '終了しているマルチバトル' not in txt:
        return False
    log('ended-raid dialog -> OK, 返回更新列表')
    click_ok()
    sleep_i(rnd(0.4, 0.9))
    return True


def dismiss_max3_dialog(txt):
    """受注上限：點擊 OK、休息一輪，再重新導向到列表 URL。回傳 True 代表已處理。"""
    if not is_max3_dialog(txt):
        return False
    rest = rnd(*CFG['max3_rest'])
    log('max3 dialog -> OK, rest %.0fs' % rest)
    click_ok()
    rest_seconds(rest)
    return_to_list()
    return True


def rest_seconds(seconds, check_every=10.0):
    """可中斷、會倒數、而且會定期檢查驗證頁的長等待（「最大3つ」休息用）。

    舊版是 `time.sleep(175~200)`：那段時間完全無法叫停（UI 按停止要等三分鐘
    才有反應），也完全不檢查驗證頁 —— 偏偏那正是最可能被丟驗證頁的時候
    （閒置、請求量突然下降）。

    這裡每 `check_every` 秒醒一次：更新 UI 的休息倒數、檢查停止旗標，並用一次
    `battle_state()`（10 秒一次，成本可忽略）確認沒有跳出驗證頁。
    回傳 True 代表睡滿，False 代表被「立即停止」打斷。
    """
    total = float(seconds)
    RT.begin_rest(total, until=time.time() + total)
    set_phase('rest')
    log('休息中：%.0f 秒（倒數可以在控制台看；期間每 %.0f 秒確認一次驗證頁）'
        % (total, check_every))
    # 固定分段數（不是「跑到 deadline」）：這樣就算時間被凍結或測試把
    # time.sleep mock 掉，也一定會收斂，不會無限打轉。
    steps = max(1, int(math.ceil(total / max(check_every, 1.0))))
    per = total / steps
    try:
        for i in range(steps):
            if not sleep_i(per):
                return False
            RT.tick_rest(max(0.0, total - per * (i + 1)))
            check_stop()
            if stop_requested():
                log('收到停止要求 -> 中斷休息，直接回列表')
                return False
            try:
                check_challenge(battle_state())
            except CaptchaDetected:
                raise
            except StopRequested:
                raise
            except Exception as e:       # 休息期間讀不到畫面不必當成錯誤
                log('休息期間讀畫面失敗（忽略）', repr(e))
        return True
    finally:
        RT.end_rest()


RESULT_MARKERS = policy.RESULT_MARKERS


def is_result_screen(txt, url=None):
    """多人戰結算或單人關卡的無掉落結算頁。"""
    if url is None:
        try:
            url = page_url()
        except Exception:
            url = ''
    return policy.is_result(txt, url)


def handle_result_screen(txt):
    """勝利／結算畫面：一路點擊 OK，最後點擊「救援依頼一覧へ」返回列表。回傳 True 代表已處理。"""
    if not is_result_screen(txt):
        return False
    log('result screen -> 處理結算')
    set_phase('result')
    for _ in range(12):
        check_stop()
        if click_data_name('救援依頼一覧へ') or click_text('救援依頼一覧へ'):
            sleep_i(rnd(1.5, 2.5))
            return True
        if not click_ok():
            break
        sleep_i(rnd(1.5, 2.5))
        txt = read_text()
        if is_list_screen(txt):
            return True
    log('結算畫面處理完，還沒見到列表 -> navigate 返回列表')
    return return_to_list(skip_result=True)


UNCLAIMED_ITEM_JS = """
(() => {
  __HELPERS__
  const els = document.querySelectorAll('.btn-multi-raid.lis-raid');
  if (!els.length) return null;
  const e = els[0];
  e.scrollIntoView({block: 'center'});
  const r = e.getBoundingClientRect();
  if (r.width < 40 || r.height < 20) return null;
  if (!__interactable(e)) return null;
  return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
          n: els.length, t: (e.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 34)};
})()
""".strip()


def clear_unclaimed(max_items=None):
    """清「未確認バトル」：只要開啟結果頁就已經確認（獎勵會入帳）。

    不清的話累積到 5 件，遊戲就會拒絕參加任何 multi battle
    （彈「未確認バトルを確認して下さい。」）—— 舊版最容易導致帳號被鎖的地方。
    """
    if max_items is None:
        max_items = CFG['unclaimed_max']
    log('清理未確認バトル ...')
    set_phase('unclaimed')
    done = 0
    for _ in range(max_items):
        check_stop()
        if stop_requested():
            log('收到停止要求 -> 中止未確認バトル清理（已清 %d 件）' % done)
            return done
        try:
            if page_url() != CFG['unclaimed_url']:
                cdp_call('Page.navigate', {'url': CFG['unclaimed_url']}, timeout=30)
                sleep_i(rnd(2.5, 3.5))
            item = evaluate(_js(UNCLAIMED_ITEM_JS))
        except CaptchaDetected:
            raise
        except Exception as e:
            log('未確認バトル：讀取失敗', repr(e))
            return done
        if not item:
            log('未確認バトル：清完 ✓（這次清了 %d 件）' % done)
            if LIST_URL and 'unclaimed' in page_url():
                cdp_call('Page.navigate', {'url': LIST_URL}, timeout=30)
                sleep_i(rnd(2.0, 3.0))
            return done
        log('  確認未確認バトル：%s' % item.get('t'))
        click_viewport(int(item['x']), int(item['y']))
        sleep_i(rnd(2.0, 3.0))
        # 結果頁：點擊「救援依頼一覧へ」或者 OK 走完它（點不到也可以，開過就當確認）
        for _ in range(4):
            txt = read_text()
            if 'unclaimed' in page_url():
                break
            if not (is_result_screen(txt) or 'btn-usual-ok' in txt or '報酬' in txt):
                break
            if click_data_name('救援依頼一覧へ') or click_text('救援依頼一覧へ') or click_ok():
                sleep_i(rnd(1.2, 2.0))
                break
            sleep_i(rnd(0.8, 1.5))
        done += 1
    log('未確認バトル：處理了 %d 件（可能還有）' % done)
    return done


def return_to_list(skip_result=False):
    """返回「救援依頼一覧」：navigate 到列表 URL（舊版點擊書籤「本」）。"""
    if not LIST_URL:
        log('！沒有列表 URL，無法返回列表')
        return False
    # 如果現在在結算／勝利畫面，先點擊「救援依頼一覧へ」（不要直接 navigate 離開，會漏掉結算）
    if not skip_result:
        try:
            txt = read_text()
            if is_result_screen(txt, page_url()):
                handle_result_screen(txt)
                if is_list_screen(read_text()):
                    return True
        except CaptchaDetected:
            raise
        except Exception:
            pass
    for attempt in range(3):
        try:
            if page_url() != LIST_URL:
                cdp_call('Page.navigate', {'url': LIST_URL}, timeout=30)
                note('navigate', url=LIST_URL)
            else:
                reload('already on list url')
        except Exception as e:
            log('navigate 失敗', repr(e))
        deadline = time.time() + CFG['list_wait']
        while time.time() < deadline:
            check_stop()
            sleep_i(rnd(0.4, 0.8))
            try:
                if is_list_screen(read_text()):
                    log('back to list (attempt %d)' % (attempt + 1))
                    return True
            except CaptchaDetected:
                raise
            except Exception:
                pass
        log('navigate 完仍未見到列表 (attempt %d)' % (attempt + 1))
    log('！返回列表失敗')
    return False


# ===================== 主流程 =====================
def finish_stop_request():
    """使用者按了「安全停止」：先盡量回到救援依頼一覧再收工。

    在列表頁停手才不會多留一件未確認バトル（那是最容易害自己被封鎖參戰的
    東西）。真的回不去就照樣結束，不硬撐。
    """
    log('收到停止要求 -> 先回到救援依頼一覧再結束')
    try:
        if not is_list_screen(read_text()):
            return_to_list()
    except StopRequested:
        raise
    except Exception as e:
        log('停止收尾失敗（直接結束）', repr(e))
    return True


def run(dry=False):
    global LIST_URL, BATTLES_DONE
    non_list_streak = 0
    error_streak = 0
    offpage_streak = 0
    rebind_fail_streak = 0
    no_cand_streak = 0
    while True:
        try:
            check_stop()                       # 「立即停止」：直接往上拋
            if STOPPED:
                return
            if stop_requested():
                finish_stop_request()
                return
            if RT.paused:
                _IDLE_WATCH.reset()
            RT.wait_if_paused()                # 暫停時卡在這裡（每 0.2 秒看一次）
            if stop_requested():
                finish_stop_request()
                return
            if TAB is None or TAB.closed:
                bind(PORT, TARGET_ID)
            if not is_gbf_page():
                offpage_streak += 1
                RT.stats(offpage_streak=offpage_streak)
                log('！現在不是 GBF 分頁（標題／URL 不對）-> 暫停 %d/%d'
                    % (offpage_streak, CFG['max_consecutive_offpage']))
                # 先確認是不是驗證頁：是就立刻停，不要當成暫時性問題無限空轉
                try:
                    check_challenge(battle_state())
                except CaptchaDetected as e:
                    stop_and_capture('分頁不是 GBF，且偵測到驗證跡象：%s' % e, kind='captcha')
                    return
                if offpage_streak >= CFG['max_consecutive_offpage']:
                    stop_and_capture(
                        '連續 %d 次不是 GBF 分頁（可能被登出或被導向其他頁面）' % offpage_streak,
                        kind='offpage')
                    return
                sleep_i(CFG['tab_rebind_wait'])
                bind(PORT, TARGET_ID)
                continue
            offpage_streak = 0
            RT.stats(offpage_streak=0)
            if dry:
                set_phase('list')
                scroll_top()          # 捲回頂端再讀（純 JS，不會移動到滑鼠）
                sleep_i(rnd(0.2, 0.4))
                txt = read_text()
                info = evaluate(VIEWPORT_JS) or {}
                log('title', page_title())
                log('url', page_url())
                log('viewport', viewport(), 'dpr', evaluate('devicePixelRatio'), 'scroll', info)
                log('textlen', len(txt))
                cards = list_cards()
                log('cards', [(c['i'], c['count'], c['hp'], c['time'], c['request'][:12]) for c in cards])
                img = screenshot()
                log('turn_sim', round(turn_sim(img), 3))
                log('is_list_screen', is_list_screen(txt))
                log('refresh at', evaluate(_js(POINT_JS, sel=CFG['refresh_sel'])))
                preset_sel = assist_preset_selector()
                log('assist preset', ASSIST_PRESET, preset_sel,
                    'state', preset_state(preset_sel),
                    'at', evaluate(_js(POINT_JS, sel=preset_sel)))
                img.save(os.path.join(HERE, '_page.png'))
                log('screenshot saved: _page.png', img.size)
                return
            scroll_top()
            sleep_i(rnd(0.1, 0.4))
            txt = read_text()
            if dismiss_ended_dialog(txt):
                continue
            if dismiss_max3_dialog(txt):
                continue
            if '未確認バトルを確認して下さい' in txt:
                log('！遊戲說未確認バトル太多（>=5 就不能參加 raid）-> 點擊 OK 去清')
                click_ok()
                sleep_i(rnd(1.5, 2.5))
                clear_unclaimed()
                continue
            if ('ログインするアカウントを選択してください' in txt) or ('ゲーム初期設定' in txt) \
                    or ('ログイン' in txt and 'キャンセル' in txt):
                log('！！！ 現在是 GBF 登入／帳號選擇畫面 -> 停手，請手動登入一次'
                    '（在彈出的那個 Chrome 視窗登入，之後這個 profile 會記住）')
                raise NeedsLogin('現在是登入／帳號選擇畫面')
            if not is_list_screen(txt):
                if is_result_screen(txt):
                    log('現在在勝利／結算畫面 -> 先走完結算')
                    handle_result_screen(txt)
                    non_list_streak = 0
                    continue
                non_list_streak += 1
                log('not list screen; wait', non_list_streak, txt[:40].replace('\n', ' '))
                if non_list_streak >= 3:
                    log('！連續', non_list_streak, '次不是列表 -> navigate 返回列表')
                    return_to_list()
                    non_list_streak = 0
                    continue
                sleep_i(rnd(0.5, 2.0))
                continue
            non_list_streak = 0
            error_streak = 0            # 確認還好好的在列表頁 -> 斷路器歸零
            set_phase('list')
            RT.stats(error_streak=0)
            preset_result = ensure_assist_preset()
            if preset_result in ('missing', 'unconfirmed'):
                log('！無法確認目前是救援設定 %d（%s）-> 稍後重試'
                    % (ASSIST_PRESET, preset_result))
                sleep_i(rnd(0.25, 0.6))
                continue
            if preset_result == 'switched' and ASSIST_PRESET != 1:
                txt = read_text()
            set_phase('refresh')
            fast_pick = ASSIST_PRESET == 1 and not CFG.get('filter_1', False)
            old_fp = None
            if fast_pick:
                # 更新前先記住名單；名稱不篩、HP／人數也不看，更新後第一張就進。
                old_fp = list_fingerprint(list_cards(match_name=False))
            click_sel(CFG['refresh_sel'])
            if fast_pick:
                fresh, cand = wait_fresh_candidate(old_fp)
                if fresh == 'dialog':
                    continue
                if fresh != 'candidate':
                    no_cand_streak += 1
                    RT.stats(no_candidate_streak=no_cand_streak)
                    if no_cand_streak in (3, 10, 30) or no_cand_streak % 50 == 0:
                        log('！救援設定 1 已連續 %d 輪更新後等不到新卡，繼續刷新。'
                            % no_cand_streak)
                    else:
                        log('救援設定 1：6 秒內等不到更新後的新卡 -> 重新更新')
                    sleep_i(rnd(0.3, 0.8))
                    continue
                set_phase('pick')
            else:
                old_txt = txt
                refreshed = False
                dismissed = False
                deadline = time.time() + 6.0
                while time.time() < deadline:
                    sleep_i(rnd(0.3, 0.55))
                    txt = read_text()
                    if dismiss_ended_dialog(txt):
                        dismissed = True
                        break
                    if is_max3_dialog(txt):
                        dismiss_max3_dialog(txt)
                        dismissed = True
                        break
                    if not txt:
                        continue
                    if txt != old_txt:
                        refreshed = True
                        break
                if dismissed:
                    continue
                if not refreshed:
                    log('list not refreshed within 6s -> retry')
                    sleep_i(rnd(0.3, 0.8))
                    continue
                sleep_i(rnd(0.35, 0.65))
                set_phase('pick')
                cand = find_candidate_on_list()
            if not cand:
                no_cand_streak += 1
                RT.stats(no_candidate_streak=no_cand_streak)
                if no_cand_streak in (3, 10, 30) or no_cand_streak % 50 == 0:
                    log('！連續 %d 輪都找不到可打的候選 —— 最可能是「Raid 名稱」'
                        '設錯（現在是 %r），或這個列表本來就沒有能打的。'
                        % (no_cand_streak, assist_raid_name()))
                continue
            no_cand_streak = 0
            log('CANDIDATE', cand)
            RT.stats(candidate=cand)
            set_phase('party')
            if not click_card(cand['i']):
                sleep_i(rnd(0.3, 0.8))
                continue
            sleep_i(rnd(1.0, 2.0))
            txt = read_text()
            if dismiss_ended_dialog(txt):
                continue
            if dismiss_max3_dialog(txt):
                continue
            if 'サポーター' not in txt:
                if ('参戦人数' in txt) or ('上限' in txt):
                    log('limit dialog (after candidate) -> OK')
                    click_ok()
                    sleep_i(rnd(0.5, 1.5))
                    continue
                sleep_i(rnd(0.5, 1.5))
                txt = read_text()
                if dismiss_ended_dialog(txt):
                    continue
                if dismiss_max3_dialog(txt):
                    continue
                if 'サポーター' not in txt:
                    log('party screen not reached -> retry')
                    continue
            for _ in range(5):
                if 'パーティ編成変更' in txt:
                    log('party change confirm -> OK')
                    click_ok(CFG['party_change_ok'])
                elif 'サポーター' in txt:
                    click_ok(CFG['party_confirm'])
                else:
                    break
                sleep_i(rnd(1.0, 2.0))
                txt = read_text()
                if dismiss_ended_dialog(txt):
                    break
                if is_max3_dialog(txt):
                    dismiss_max3_dialog(txt)
                    break
            if '終了しているマルチバトル' in txt:
                continue
            if ('サポーター' in txt) or ('パーティ編成変更' in txt):
                log('party flow stuck -> 返回列表')
                return_to_list()
                continue
            if dismiss_max3_dialog(txt):
                continue
            if '参戦人数' in txt or '上限' in txt:
                log('limit dialog -> dismiss')
                click_ok(CFG['victory_ok'])
                sleep_i(rnd(0.3, 1.2))
                continue
            # ---- 戰鬥：等 DOM 說「可以出招」-> reload 清入場動畫 -> 點擊 FULL -> 等回合轉 ----
            set_phase('battle')
            st = wait_battle_ready(45, allow_attack=True)
            if _finish_raid_salute(st):
                if record_fallback():
                    return
                continue
            if st and not st.get('ready'):
                if attack_fallback():
                    if record_fallback():
                        return
                    continue
                stop_and_capture('攻擊按鈕已變更，未點擊', kind='stop')
                return
            if not st:
                if attack_fallback():
                    if record_fallback():
                        return
                    continue
                log('battle screen not ready in 45s -> continue')
                continue
            log('battle ready (TURN %s)' % st.get('turn'))
            battle_url = st.get('url')
            refresh_rule = BattleRefresh()
            if refresh_rule.entered():
                log('全局規則 · 入場 30% 機率刷新一次')
                st = reload_and_wait_battle(45, allow_attack=True)
                if _finish_raid_salute(st, battle_url):
                    if record_fallback():
                        return
                    continue
            if st and not st.get('ready'):
                if attack_fallback():
                    if record_fallback():
                        return
                    continue
                stop_and_capture('攻擊按鈕已變更，未點擊', kind='stop')
                return
            if not st:
                if attack_fallback():
                    if record_fallback():
                        return
                    continue
                log('reload 之後戰鬥畫面未 ready -> continue')
                continue
            turn0 = turn_number(st)
            if battle_url and st.get('url') != battle_url:
                log('全局規則 · 戰鬥頁面已切換，停止操作')
                return
            if random.random() < 0.04:
                d = rnd(0.3, 1.5)
                log('hesitate %.1fs' % d)
                sleep_i(d)
            log('點擊 FULL (TURN %s)' % turn0)
            if not click_full():
                log('找不到 FULL 按鈕 -> 返回列表')
                return_to_list()
                continue
            broke = False
            to_list = True
            battle_start = time.time()
            delay = refresh_rule.full_started(turn0)
            if delay is not None:
                log('全局規則 · FULL 後 %.1f 秒刷新一次' % delay)
            deadline = battle_start + max(CFG['battle_turn_wait'], (delay or 0) + 20)
            next_force = battle_start + CFG['anim_skip_after']
            interval = CFG['poll_min']
            polls = 0
            text_reads = 0
            anim_skips = 0
            while True:
                polls += 1
                st = battle_state()
                check_challenge(st)
                if _finish_raid_salute(st, battle_url):
                    broke, to_list = True, False
                    break
                # 只有 probe 說「畫面跳出東西」或每 text_every 輪，才做昂貴的 innerText
                txt = None
                if bool(st.get('dialog')) or bool(st.get('result')) \
                        or polls % CFG['text_every'] == 0:
                    text_reads += 1
                    txt = read_text()
                    if dismiss_ended_dialog(txt):
                        broke = True
                        break
                    if is_max3_dialog(txt):
                        dismiss_max3_dialog(txt)
                        broke = True
                        to_list = False
                        break
                    if is_result_screen(txt, st.get('url')):
                        log('勝利／結算畫面 -> 走完它')
                        handle_result_screen(txt)
                        broke = True
                        to_list = False
                        break
                t2 = turn_number(st)
                if battle_url and st.get('url') != battle_url:
                    log('全局規則 · 戰鬥頁面已切換，停止操作')
                    return
                if (t2 is not None and turn0 is not None and t2 != turn0
                        and not refresh_rule.pending):
                    log('TURN %s -> %s（回合已轉換）' % (turn0, t2))
                    RT.stats(turn=str(t2))
                    broke = True
                    break
                # 回合還沒轉 -> 看看是不是卡在 full-auto 的長動畫上。
                # cutin 是 probe 每一輪就順便拿到的小元素文字（零額外 CDP 呼叫），
                # 比讀整頁 innerText 可靠得多 —— 那個 banner 只出現約 1 秒。
                # 預設開啟（--no-skip-cutin 可關）。
                # ⚠️ reload 之後一定要補按一次 FULL（見下面的 wait_battle_ready +
                # click_full）：reload 會把遊戲退回「等輸入」，不補按的話回合數字
                # 永遠不會動，整場會空轉到 battle_turn_wait 逾時。
                reason = None
                timed_refresh = False
                if not st.get('dialog') and refresh_rule.due():
                    reason = '全局規則 · TURN 1 FULL 後 10–15 秒刷新一次'
                    timed_refresh = True
                if SKIP_CUTIN and t2 == turn0:
                    reason = reason or anim_skip_reason(st.get('cutin') or txt, anim_skips,
                                              time.time() - battle_start,
                                              time.time() >= next_force)
                if reason:
                    anim_skips += int(not timed_refresh)
                    next_force = time.time() + CFG['anim_skip_after']   # 重新上發條
                    log('長動畫跳過：%s -> reload（第 %d/%d 次）'
                        % (reason, anim_skips, CFG['anim_skip_max']))
                    t_reload = time.time()
                    before_doc = document_token()
                    reload('skip long animation')
                    if before_doc is not None:
                        if not wait_new_document(before_doc, 20.0):
                            log('全局規則 · 刷新未完成，停止操作')
                            return
                    # reload 之後遊戲會停在「等輸入」的狀態。不在這裡補按一次 FULL，
                    # 回合數字就永遠不會動，整場會空轉到 battle_turn_wait 逾時 ——
                    # 這才是之前量到「變慢」的原因，不是 reload 本身貴。
                    st2 = wait_battle_ready(CFG['anim_skip_ready_wait'])
                    if _finish_raid_salute(st2, battle_url):
                        broke, to_list = True, False
                        break
                    if st2 and battle_url and st2.get('url') != battle_url:
                        log('全局規則 · 刷新後戰鬥已切換，停止操作')
                        return
                    if st2 and turn_number(st2) != turn0:
                        if not refresh_rule.pending:
                            broke = True
                            break
                        continue
                    if st2 and click_full():
                        log('  reload 後補按 FULL（TURN %s），從 reload 起算 %.1fs'
                            % (st2.get('turn'), time.time() - t_reload))
                    else:
                        log('  ！reload 後 %.1fs 內等不到 FULL（沒有補按，會繼續等回合）'
                            % (time.time() - t_reload))
                    interval = CFG['poll_min']          # reload 之後重新加速輪詢
                    continue
                now = time.time()
                if now >= deadline:
                    break
                sleep_i(min(interval, max(0.05, deadline - now)))
                interval = min(interval * CFG['poll_growth'], CFG['poll_max'])
            log('本場輪詢 %d 次（innerText %d 次、長動畫跳過 %d 次）'
                % (polls, text_reads, anim_skips))
            RT.stats(polls_last=polls, text_reads_last=text_reads,
                     anim_skips_last=anim_skips)
            if not broke:
                log('等了 %.0fs 仍未見回合轉換／結算 -> 照樣返回列表' % CFG['battle_turn_wait'])
            if to_list:
                return_to_list()
            BATTLES_DONE += 1
            RT.stats(battles_done=BATTLES_DONE, candidate=None)
            if CFG['unclaimed_every'] and BATTLES_DONE % CFG['unclaimed_every'] == 0:
                log('打了 %d 場 -> 順便清未確認バトル（5 件以上會封鎖參戰）' % BATTLES_DONE)
                clear_unclaimed()
            if MAX_BATTLES and BATTLES_DONE >= MAX_BATTLES:
                log('已達 --max-battles %d -> 正常結束（會走 shutdown 收尾）' % MAX_BATTLES)
                return
        except KeyboardInterrupt:
            print('STOP')
            break
        except StopRequested as e:
            # 「立即停止」：所有等待點都會拋這個，這裡就是它的終點。
            log('已收到立即停止要求（%s）-> 不再送出任何輸入' % e)
            return
        except salute.SaluteError as exc:
            stop_and_capture(str(exc), kind='stop')
            return
        except NeedsLogin:
            # 要人手介入，不是「未預期例外」：直接往上拋給 run_session 決定結束原因
            # （不這樣做的話會被下面的 `except Exception` 當成錯誤重試 8 次）。
            raise
        except CaptchaDetected as e:
            stop_and_capture('偵測到 CAPTCHA／Access Verification：%s' % e, kind='captcha')
            return
        except TabLost as e:
            log('！GBF 分頁連線有問題 -> 重新連線', repr(e))
            sleep_i(rnd(0.5, 1.5))
            try:
                bind(PORT, TARGET_ID)
                rebind_fail_streak = 0
            except Exception as e2:
                rebind_fail_streak += 1
                log('重新連線失敗 (%d/%d)'
                    % (rebind_fail_streak, CFG['max_consecutive_rebind']), repr(e2))
                if rebind_fail_streak >= CFG['max_consecutive_rebind']:
                    stop_and_capture('CDP 重新連線連續失敗 %d 次' % rebind_fail_streak,
                                     kind='disconnect')
                    return
                sleep_i(CFG['tab_rebind_wait'])
        except Exception as e:
            error_streak += 1
            RT.stats(error_streak=error_streak)
            RT.set_error('%r' % (e,))
            log('ERR (%d/%d)' % (error_streak, CFG['max_consecutive_errors']), repr(e))
            if error_streak >= CFG['max_consecutive_errors']:
                stop_and_capture('連續 %d 次未預期錯誤：%r' % (error_streak, e), kind='error')
                return
            sleep_i(rnd(0.5, 2.0))


# ===================== CLI =====================
def read_sticky_port():
    try:
        with open(PORT_FILE, 'r', encoding='utf-8') as f:
            return int(f.read().strip())
    except Exception:
        return None


def write_sticky_port(port):
    try:
        with open(PORT_FILE, 'w', encoding='utf-8') as f:
            f.write(str(port))
    except Exception:
        pass


def existing_port(profile):
    """已經有 Chrome 開著這個 profile？有就回傳它的 debug port（還生存才算）。"""
    for probe in (lambda: cdp.read_active_port(profile),
                  lambda: cdp.find_debug_port_for_profile(profile)):
        try:
            port = probe()
        except Exception:
            port = None
        if port and cdp.port_alive(port):
            return port
    return None


def _opt(opts, key, default=None):
    """同時吃 argparse.Namespace 與 dict（UI 傳進來的是 JSON dict）。"""
    if isinstance(opts, dict):
        return opts.get(key, default)
    return getattr(opts, key, default)


def find_live_port(profile_dir=None):
    """目前活著的 debug port：先看 .debug_port，再掃這個 profile 的 Chrome。"""
    sticky = None if profile_dir else read_sticky_port()
    if sticky and cdp.port_alive(sticky):
        return sticky
    return existing_port(profile_dir or os.path.join(HERE, 'chrome-profile'))


def chrome_targets(port=None, profile_dir=None):
    """等於 `--check`：列出目前 debug Chrome 的分頁。

    刻意**不會**順手開一個 Chrome（UI 的「連線檢查」按鈕用得到）。
    """
    port = port or find_live_port(profile_dir)
    if not port:
        return {'port': None, 'alive': False, 'targets': []}
    try:
        targets = cdp.list_targets(port)
    except Exception as e:
        return {'port': port, 'alive': False, 'targets': [], 'error': repr(e)}
    return {
        'port': port,
        'alive': True,
        'targets': [{'type': t.get('type'), 'title': t.get('title') or '',
                     'url': t.get('url') or '', 'id': t.get('id')}
                    for t in targets],
    }


def ensure_chrome(opts):
    """回傳 debug port。已經有 debug Chrome 就沿用，沒有就開一個。

    注意：Chrome 由 90 版左右開始**不准用預設 profile 開 remote debugging**
    （會出 "DevTools remote debugging requires a non-default data directory"），
    所以一定要用一個獨立 profile 資料夾（預設 `chrome-profile/`）。
    """
    want_port = _opt(opts, 'port')
    if want_port:
        if not cdp.port_alive(want_port):
            raise SystemExit('port %d 沒有 DevTools 回應（Chrome 有沒有用 --remote-debugging-port 開？）' % want_port)
        return want_port
    sticky = read_sticky_port()
    if sticky and cdp.port_alive(sticky):
        log('沿用上次的 debug Chrome (port %d)' % sticky)
        return sticky
    if _opt(opts, 'no_launch'):
        raise SystemExit('沒有開著的 debug Chrome，而 --no-launch 又不准我開。')
    chrome = _opt(opts, 'chrome') or cdp.find_chrome()
    if not chrome:
        raise SystemExit('找不到 chrome.exe，請用 --chrome 指定路徑。')
    profile = _opt(opts, 'profile_dir') or os.path.join(HERE, 'chrome-profile')
    # 同一個 profile 已經有 Chrome 開著（例如上次關了 console 但 Chrome 沒死）：
    # 再開新 instance 只會交給它，新 port 不會 listen —— 直接使用它的 port。
    active = existing_port(profile)
    if active:
        log('偵測到已經有 Chrome 開著這個 profile -> 直接連線 port %d' % active)
        write_sticky_port(active)
        return active
    port = cdp.free_port()
    log('開 Chrome（隨機 debug port %d，profile：%s）' % (port, profile))
    cdp.launch_chrome(port, profile, url=_opt(opts, 'url') or cdp.DEFAULT_URL, chrome=chrome)
    if not cdp.wait_debug_port(port, timeout=float(_opt(opts, 'launch_timeout') or 45.0)):
        active = existing_port(profile)
        if active:
            log('新 port 沒有 listen，但找到現成的 debug Chrome (%d) -> 使用它' % active)
            write_sticky_port(active)
            return active
        raise SystemExit('等不到 Chrome DevTools（port %d）' % port)
    write_sticky_port(port)
    return port


def shutdown():
    """先斷 WebSocket，再收拾「本次啟動」的 Chrome。

    沿用既有 debug Chrome 的情況（--port、或偵測到同 profile 已經開著）不會動它，
    所以 .debug_port 的沿用流程不受影響。--keep-chrome 可以完全跳過清理。
    """
    global TAB
    if TAB is not None:
        try:
            TAB.close()
        except Exception:
            pass
        TAB = None
    if KEEP_CHROME:
        cdp.release_launched_chrome()
        log('--keep-chrome：保留 debug Chrome（port %s）不關閉' % PORT)
        return
    try:
        if cdp.kill_launched_chrome():
            log('已關閉本次啟動的 Chrome（port %s）' % PORT)
        else:
            log('沒有需要關閉的 Chrome（沿用既有的 instance）')
    except Exception as e:
        log('關閉 Chrome 失敗', repr(e))


def install_signal_handlers():
    """SIGTERM／SIGBREAK 也要能走到 finally，不然 Chrome 會變孤兒。"""
    def _handler(signum, frame):
        raise SystemExit(0)
    for name in ('SIGTERM', 'SIGBREAK', 'SIGHUP'):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _handler)
        except Exception:
            pass


# ===================== 設定：讀取／套用 =====================
def load_config(path=None):
    """讀 config.json 並套用到 CFG。回傳 (values, warnings)。"""
    values, warnings = gbf_config.load(path)
    for warning in warnings:
        log('！設定：%s' % warning)
    if values:
        _, errors, _rev = apply_config(values, save=False, path=path)
        if errors:
            log('！設定套用失敗（維持預設值）', errors)
        else:
            log('已載入設定 %s（%d 項自訂）' % (path or gbf_config.config_path(), len(values)))
    else:
        RT.config_changed(RT.config_rev, path=path or gbf_config.config_path())
    return values, warnings


def apply_config(values, save=False, path=None):
    """驗證 + 套用（可選擇寫檔）。回傳 (merged, errors, rev)。

    `CFG` 是**就地**更新（不換掉那個 dict 物件），所以任何已經拿到 CFG 參照的
    程式碼都不會突然看到舊的內容。`RT.config_rev` 每次 +1，讓 PROBE_JS 快取
    失效，同時也是 UI 用來判斷「設定有沒有換過」的依據。
    """
    # Preserve custom shared thresholds from older configuration files.
    values = dict(values or {})
    if 'hp_thresholds' in values:
        for n in range(1, 5):
            values.setdefault('hp_thresholds_%d' % n, values['hp_thresholds'])
    merged, errors = gbf_config.validate(values, base=CFG)
    if errors:
        return None, errors, RT.config_rev
    try:
        new_cfg = gbf_config.to_cfg(merged)
    except Exception as e:
        return None, {'__cfg__': repr(e)}, RT.config_rev
    CFG.clear()
    CFG.update(new_cfg)
    _PROBE_CACHE.clear()
    rev = RT.config_rev + 1
    if save:
        try:
            gbf_config.save(merged, path)
        except Exception as e:
            RT.config_changed(rev, path=path or gbf_config.config_path())
            return merged, {'__file__': repr(e)}, rev
    RT.config_changed(rev, path=path or gbf_config.config_path())
    return merged, None, rev


# ===================== 單次流程：進場 → FULL AUTO → 撤退 =====================
def _one_cycle_login_screen(txt):
    txt = txt or ''
    return ('ログインするアカウントを選択してください' in txt or 'ゲーム初期設定' in txt
            or ('ログイン' in txt and 'キャンセル' in txt)
            or bool(re.search(r'\b(?:select|choose) an account to (?:log|sign) in\b', txt, re.I))
            or (bool(re.search(r'(?im)^\s*(?:log ?in|sign in)\s*$', txt)) and 'Cancel' in txt))


def _wait_for_gbf_page(timeout=30.0):
    """Chrome may expose its initial about:blank target before the game URL loads.

    The one-cycle UI starts a new Chrome and binds as soon as DevTools is ready.
    DevTools readiness can precede page navigation, so don't treat that short
    startup window as a permanent non-GBF page.
    """
    deadline = time.time() + float(timeout)
    last_url, last_title = '', ''
    while time.time() < deadline:
        check_stop()
        try:
            last_url, last_title = page_info()
            if ((not CFG['url_marker'] or CFG['url_marker'] in last_url)
                    and any(m in last_title for m in CFG['title_markers'])):
                try:
                    RT.set_chrome(connected=True, url=last_url, title=last_title)
                except Exception:
                    pass
                return True
        except (CaptchaDetected, StopRequested, NeedsLogin):
            raise
        except Exception as e:
            log('單次流程：等待 GBF 分頁載入（略過這次讀取）', repr(e))
        sleep_i(0.25)
    log('單次流程：等待 GBF 分頁逾時（url=%s title=%s）' %
        ((last_url or '')[:100], (last_title or '')[:80]))
    return False


SUPPORTER_OK_POINT_JS = r"""
(() => {
  __HELPERS__
  if (location.href.replace(/\/$/, '') !== __TARGET__) return null;
  const buttons = [...document.querySelectorAll('.btn-usual-ok')].filter(__displayed);
  if (buttons.length !== 1) return null;
  const ok = buttons[0];
  if (!ok.matches(__SEL__) || ok.closest('.disable,.disabled,.is-disabled,.btn-disabled')) return null;
  const dialogs = document.querySelectorAll('.pop-show,.pop-usual,[role="dialog"]');
  if ([...dialogs].some(box => __displayed(box) && !box.contains(ok))) return null;
  const point = __hitPoint(ok);
  return point ? {x:point[0], y:point[1], epoch:performance.timeOrigin} : null;
})()
""".strip()


def _supporter_ok_point(target):
    """EN/JP share quest attributes. Never select a summon or use a generic OK."""
    selector = one_cycle_supporter_ok_selector(target)
    if not selector:
        return None
    return evaluate(_js(SUPPORTER_OK_POINT_JS, target=target.rstrip('/'), sel=selector))


def _wait_one_cycle_supporter(target, timeout=45.0, *, method='full'):
    """Wait for the exact quest OK. A loaded summon list alone isn't a confirmation."""
    deadline = time.monotonic() + float(timeout)
    retry_at = time.monotonic() + min(12.0, float(timeout) / 2)
    retried = False
    waiting_for_ok = False
    last_url = ''
    empty_since = None
    while time.monotonic() < deadline:
        check_stop()
        try:
            txt = read_text()
            cur = page_url() or ''
            previous_url, last_url = last_url, cur
            if _one_cycle_login_screen(txt):
                raise NeedsLogin('現在是登入／帳號選擇畫面')
            if re.fullmatch(r'https://game\.granbluefantasy\.jp/#raid(?:_multi)?/[0-9]+/?', cur):
                check_live_challenge()
                raise UnexpectedOneCycleRaid(cur)
            if cur.rstrip('/') == target.rstrip('/'):
                point = _supporter_ok_point(target)
                if point:
                    return point
                if not waiting_for_ok:
                    log('單次流程：已到助戰頁，等待關卡 OK。若仍在召喚石列表，請自行選擇')
                    waiting_for_ok = True
            # A late result/empty redirect can replace the next quest navigation.
            # Let the page settle. Share the single retry with the startup fallback.
            now = time.monotonic()
            if policy.is_empty_quest_result(txt, cur):
                if empty_since is None or cur != previous_url:
                    empty_since = now
            else:
                empty_since = None
            retry_due = empty_since + 1.5 if empty_since is not None else retry_at
            if not retried and now >= retry_due:
                parts = urlsplit(cur)
                route = parts.fragment
                safe_route = (route in ('', 'mypage', 'quest/assist')
                              or route.startswith(('quest/index/', 'result/')))
                if (parts.scheme == 'https' and parts.netloc == 'game.granbluefantasy.jp'
                        and safe_route and cur != target):
                    st = _battle_state_raw()
                    check_challenge(st)
                    if (st.get('url') == cur and not st.get('dialog')
                            and (method == 'attack' or not st.get('ready'))
                            and not st.get('turn') and not st.get('attack')):
                        check_stop()
                        retried = True
                        if empty_since is not None:
                            log('單次流程：仍在無掉落結算頁，重新開啟原關卡一次')
                        else:
                            log('單次流程：頁面回到安全首頁／列表，重新開啟目標一次')
                        cdp_call('Page.navigate', {'url': target}, timeout=30)
                        note('navigate', url=target)
        except (CaptchaDetected, StopRequested, NeedsLogin, UnexpectedOneCycleRaid):
            raise
        except Exception as e:
            log('單次流程：等待頁面載入中（略過這次讀取）', repr(e))
        sleep_i(rnd(0.35, 0.65))
    if last_url.rstrip('/') == target.rstrip('/'):
        # Do not leave the summon list for the result link on subsequent loops.
        raise SupporterOKTimeout(f'已到助戰頁，{timeout:g} 秒內未找到可點的關卡 OK')
    if empty_since is not None:
        # Do not feed this back into the legacy loop that opens a fixed result URL.
        raise SupporterOKTimeout(f'{timeout:g} 秒後仍在無掉落結算頁，未能回到原關卡')
    log('單次流程：等待助戰頁逾時，最後網址', last_url[:150])
    return None


def click_one_cycle_supporter_ok(target=None):
    """Recheck this quest and the same unobstructed OK immediately before input."""
    check_stop()
    target = target or ONE_CYCLE_URL
    point = _supporter_ok_point(target)
    if not point:
        return False
    return click_viewport(
        point['x'], point['y'], jit=0, label='supporter OK',
        guard=lambda x, y: (x, y) == (point['x'], point['y']) and _supporter_ok_point(target) == point,
    )


def click_one_cycle_full(expected_raid=None):
    """按 FULL 前重新確認戰鬥 URL、ready 與 turn，只點可互動的 .btn-auto，不用座標 fallback。"""
    check_stop()
    st = battle_state() or {}
    if not st:
        log('！單次流程：按 FULL 前讀不到畫面狀態 -> 停止')
        return False
    check_challenge(st)
    url = st.get('url') or ''
    if expected_raid and url != expected_raid:
        log('！單次流程：按 FULL 前戰鬥已切換，停止')
        return False
    if ('#raid' not in url or not st.get('ready') or turn_number(st) is None
            or st.get('dialog') or st.get('result')):
        log('！單次流程：按 FULL 前戰鬥狀態已改變（%s）-> 停止' % url[:100])
        return False
    if turn_number(st) >= 2:
        log('單次流程：回合已推進，略過 FULL')
        return True
    if st.get('full_active'):
        log('單次流程：FULL 已啟動，保持目前狀態')
        return True
    selector = _js(POINT_JS, sel=CFG['full_attack_sel'])
    deadline = time.monotonic() + 4
    while True:
        check_stop()
        point = evaluate(selector)
        if point:
            def still_ready(x, y):
                fresh = _battle_state_raw()
                check_challenge(fresh)
                return (fresh.get('url') == url and turn_number(fresh) == 1
                        and fresh.get('ready') and not fresh.get('full_active')
                        and not fresh.get('dialog') and not fresh.get('result')
                        and (x, y) == (point['x'], point['y']) and evaluate(selector) == point)

            if click_viewport(point['x'], point['y'], jit=0, label='FULL', guard=still_ready):
                return True
        if time.monotonic() >= deadline:
            log('！單次流程：FULL 按鈕持續不可點，停止')
            return False
        sleep_i(0.25)
        fresh = _battle_state_raw()
        check_challenge(fresh)
        if fresh.get('url') != url or fresh.get('dialog') or fresh.get('result'):
            return False
        if fresh.get('full_active') or (turn_number(fresh) or 0) >= 2:
            return True


class _CycleDialogWait:
    """Allow the old screen to fade without treating its OK as battle input."""

    def __init__(self):
        self.since = None
        self.dismissed = False
        self.dismissals = 0

    def clear(self):
        self.since = None
        self.dismissed = False

    def wait(self, url, now, *, allow_processing):
        if self.since is None:
            self.since = now
            log('單次流程：偵測到 OK，等待換頁完成並確認提示類型')
        point = _processing_ok(url) if allow_processing else None
        if point and not self.dismissed and self.dismissals < 2:
            self.dismissed = click_viewport(
                point['x'], point['y'], jit=0, label='turn processing OK',
                guard=lambda x, y: (x, y) == (point['x'], point['y'])
                and _processing_ok(url) == point)
            if self.dismissed:
                self.dismissals += 1
                log('單次流程：已確認上一回合處理中，按 OK（第 %d 次），等待恢復' % self.dismissals)
        if now - self.since >= 5 and (not point or self.dismissals >= 2 or self.dismissed):
            log('！單次流程：彈窗持續 5 秒未解除，停止並保留畫面')
            return False
        return True


def _wait_one_cycle_battle(timeout=45.0, *, processing_raid=None, method='full'):
    """Wait for the same raid to settle. Never click an entry dialog."""
    deadline = time.time() + float(timeout)
    interval = CFG['poll_min']
    raid = processing_raid
    dialogs = _CycleDialogWait()
    while True:
        check_stop()
        st = battle_state() or {}
        check_challenge(st)
        url = st.get('url') or ''
        if st.get('result') or (raid and url and url != raid):
            log('！單次流程：等待戰鬥期間頁面已切換，停止')
            return None
        now = time.time()
        if re.fullmatch(r'https://game[.]granbluefantasy[.]jp/#raid(?:_multi)?/[0-9]+/?', url):
            raid = url
            if st.get('dialog'):
                if not dialogs.wait(url, now, allow_processing=bool(processing_raid)):
                    return None
            else:
                if dialogs.since is not None:
                    log('單次流程：換頁提示已消失，重新檢查戰鬥狀態')
                    dialogs.clear()
                if method in ('attack', 'attack_retreat'):
                    if method == 'attack_retreat' and st.get('full_active'):
                        log('！攻擊後撤退：FULL 已開啟，取消攻擊')
                        return None
                    if (turn_number(st) or 0) > 1:
                        log('！直接攻擊：進場時已離開 TURN 1，取消攻擊')
                        return None
                    if _direct_attack_available(st, url, method, 1):
                        return st
                elif st.get('ready') and turn_number(st) is not None:
                    return st
        if now >= deadline:
            if method == 'attack':
                log('！等待 ATTACK 逾時，戰鬥網址已確認=%s，回合=%s，ATTACK可見=%s，彈窗=%s，動畫=%s'
                    % (bool(raid and raid == url), st.get('turn'), st.get('attack'),
                       st.get('dialog'), bool((st.get('cutin') or '').strip())))
            else:
                log('！單次流程：等待戰鬥逾時，回合=%s，FULL可見=%s，ATTACK可見=%s，彈窗=%s'
                    % (st.get('turn'), st.get('ready'), st.get('attack'), st.get('dialog')))
            return None
        sleep_i(min(interval, max(0.05, deadline - now)))
        interval = min(interval * CFG['poll_growth'], CFG['poll_max'])


def _wait_one_cycle_turn2(timeout=None, *, refresh_rule=None, battle_url=None):
    """按 FULL AUTO 後等到回合數 >= 2；提前結算、非預期彈窗或超時都回 False。"""
    if timeout is None:
        timeout = CFG['battle_turn_wait']
    timeout = float(timeout)
    deadline = time.time() + timeout
    started = time.time()
    interval = CFG['poll_min']
    can_fallback_attack = True
    initial_attack_attempted = False
    refreshed_turn_one = False
    idle_since = None
    dialogs = _CycleDialogWait()
    log('單次流程：等待 TURN 2；FULL 未啟動時最多補按一次攻擊')
    while True:
        check_stop()
        st = battle_state() or {}
        check_challenge(st)
        url = st.get('url') or ''
        now = time.time()
        if not url or st.get('dialog'):
            idle_since = None
            if url and battle_url and url != battle_url:
                return False
            if now >= deadline:
                log('！單次流程：等待戰鬥頁面或彈窗恢復逾時')
                return False
            if url and not dialogs.wait(url, now, allow_processing=url == battle_url):
                return False
            sleep_i(min(0.3, deadline - now))
            continue
        dialogs.clear()
        if battle_url is None:
            battle_url = url
        elif url != battle_url:
            log('全局規則 · 戰鬥頁面已切換，停止操作')
            return False
        if st.get('result') or (url and '#raid' not in url):
            log('！單次流程：TURN 2 前已離開戰鬥／出現結算（%s）-> 停止' % url[:100])
            return False
        t = turn_number(st)
        if (t is not None and t >= 2 and not st.get('dialog')
                and not (refresh_rule and refresh_rule.pending)):
            RT.stats(turn=str(t))
            return True
        now = time.time()
        if refresh_rule and not st.get('dialog') and refresh_rule.due():
            before = document_token()
            reload('全局規則 · TURN 1 FULL 後 10–15 秒刷新一次')
            if before is not None and not wait_new_document(before, 20.0):
                return False
            fresh = _wait_one_cycle_battle(45.0, processing_raid=url)
            if not fresh or fresh.get('url') != url:
                return False
            if turn_number(fresh) == 1:
                if not click_one_cycle_full(url):
                    return False
                refreshed_turn_one = True
                log('單次流程：定時刷新後仍在 TURN 1，已確認或重送 FULL，等待回合推進')
            continue
        if now >= deadline:
            log('！單次流程：等了 %.0f 秒仍未到 TURN 2 -> 停止' % timeout)
            return False
        if refreshed_turn_one:
            if not can_fallback_attack or not _one_cycle_attack_ready(st, url):
                idle_since = None
            elif idle_since is None:
                idle_since = now
            elif now - idle_since >= 10:
                can_fallback_attack = False
                if _recover_refreshed_turn_one(url):
                    log('單次流程：刷新後 TURN 1 持續可操作 10 秒，已補按一次攻擊')
                else:
                    log('單次流程：刷新後攻擊狀態已變更，繼續確認回合')
        elif (can_fallback_attack and not initial_attack_attempted and now - started >= 7
                and t == 1 and st.get('attack') and not st.get('full_active')
                and not st.get('dialog') and not st.get('cutin', '').strip()):
            # A visible FULL button alone does not prove the battle started.
            fresh = battle_state() or {}
            check_challenge(fresh)
            if (fresh.get('url') == url and turn_number(fresh) == 1
                    and fresh.get('attack') and not fresh.get('full_active')
                    and not fresh.get('dialog') and not fresh.get('cutin', '').strip()):
                initial_attack_attempted = True
                if click_sel('.btn-attack-start', jit=0):
                    can_fallback_attack = False
                    log('單次流程：FULL 未推進回合，已補按一次攻擊')
                else:
                    log('單次流程：攻擊鍵已不可點，繼續確認回合，不重按')
        sleep_i(min(interval, max(0.05, deadline - now)))
        interval = min(interval * CFG['poll_growth'], CFG['poll_max'])


def _one_cycle_attack_ready(st, url):
    return (st.get('url') == url and '#raid' in url and not st.get('result')
            and turn_number(st) == 1 and st.get('ready') and st.get('attack')
            and not st.get('dialog') and not (st.get('cutin') or '').strip())


def _recover_refreshed_turn_one(url):
    selector = '.btn-attack-start'
    point = evaluate(_js(POINT_JS, sel=selector))
    if not point:
        return False

    def still_ready(x, y):
        st = battle_state() or {}
        check_challenge(st)
        return (_one_cycle_attack_ready(st, url)
                and evaluate(_js(POINT_JS, sel=selector)) == point
                and (x, y) == (point['x'], point['y']))

    return click_viewport(int(point['x']), int(point['y']), jit=0,
                          label='turn 1 recovery attack', guard=still_ready)


def _processing_ok(url):
    if not re.fullmatch(r'https://game\.granbluefantasy\.jp/#raid(?:_multi)?/[0-9]+/?', url):
        return None
    return evaluate(r"""
    (() => {
      if (location.href !== __URL__) return null;
      const hits = [];
      const processing = text => {
        const s = text.replace(/[\s\u200b\u200e\u200f]/g, '');
        if (/^ターン処理待機直前のターンを処理中です[。.]?(?:OK)?$/i.test(s)) return true;
        // The header and OK can be images. Always require the complete message.
        if (/^(?:Processing)?Waitingfor(?:the)?lastturntobeprocessed(?:\.{1,3}|…)?(?:OK)?$/i.test(s)) return true;
        const body = s.replace(/^(?:TurnProcessing|ProcessingTurn|WaitingforTurn(?:Processing)?|TurninProgress)/i, '');
        return /^(?:Thepreviousturnis(?:still)?beingprocessed|Processing(?:the)?previousturn)[.]{0,3}(?:OK)?$/i.test(body);
      };
      for (const ok of document.querySelectorAll(__OK__)) {
        const r = ok.getBoundingClientRect();
        if (r.width <= 1 || r.height <= 1 || ok.matches(':disabled,[aria-disabled="true"],.disabled,.disable')) continue;
        const x = Math.round(r.left+r.width/2), y = Math.round(r.top+r.height/2);
        const hit = document.elementFromPoint(x,y);
        if (!hit || !ok.contains(hit)) continue;
        let popup = ok.parentElement;
        while (popup && !popup.matches('body,#wrapper') &&
               !processing(popup.innerText || '')) {
          popup = popup.parentElement;
        }
        if (!popup || popup.matches('body,#wrapper')) continue;
        if ([...popup.querySelectorAll('.btn-usual-cancel,button,a,[role="button"],[class*="btn-"]')]
            .some(el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible'
                         && !ok.contains(el) && !el.contains(ok))) continue;
        hits.push({x,y,epoch:performance.timeOrigin});
      }
      return hits.length === 1 ? hits[0] : null;
    })()
    """.replace('__URL__', _jstr(url)).replace('__OK__', _jstr(CFG['ok_sel'])))


def _reload_one_cycle_turn2(timeout=45.0, *, expected_raid=None):
    """到 TURN 2 後 reload 停掉 FULL AUTO，再等回到可操作的 TURN >= 2 戰鬥畫面。"""
    check_stop()
    before = document_token()
    reload('one-cycle: TURN 2 -> reload 停 FULL AUTO')
    if before is not None and not wait_new_document(before, timeout):
        log('！單次流程：reload 後等不到新的 document')
        return None
    try:
        st = wait_battle_ready(timeout, honor_safe_stop=False, handle_processing=True,
                               expected_raid=expected_raid)
    finally:
        _IDLE_WATCH.reset()
    if not st:
        log('！單次流程：reload 後等不到可操作的戰鬥畫面')
        return None
    turn = turn_number(st)
    url = st.get('url') or ''
    if '#raid' not in url or turn is None or turn < 2:
        log('！單次流程：reload 後狀態不是 TURN >= 2 的戰鬥畫面（TURN %s，%s）'
            % (turn, url[:100]))
        return None
    log('單次流程：reload 後 FULL AUTO 已停，TURN %s 可操作' % turn)
    return st


def _click_retreat_menu_button(point):
    return click_viewport(
        int(point['x']), int(point['y']), jit=0, label='menu:撤退',
        guard=lambda x, y: (x, y) == (point['x'], point['y'])
        and retreat_menu_point() == point,
    )


def _open_raid_menu_and_click_retreat(timeout=30.0):
    """打開右上角戰鬥 menu 並點擊撤退。

    full-auto 的招式／敵方行動會用覆蓋層（active-mask）暫時擋住整個畫面；
    點擊可能在送出 mouse 事件的瞬間被它接走。若沒開成選單，就等按鈕下一次
    真的可點時再試，不在被遮住時硬點，也不改用座標猜。
    """
    check_stop()
    deadline = time.time() + float(timeout)
    last_menu_click = 0.0
    logged = False
    while True:
        check_stop()
        point = retreat_menu_point()
        if point and _click_retreat_menu_button(point):
            return True
        now = time.time()
        if now >= deadline:
            log('！單次流程：等了 %.0f 秒仍無法打開戰鬥選單並點到撤退' % timeout)
            return False
        menu_point = raid_menu_point() if not point else None
        if menu_point and now - last_menu_click >= 1.2:
            if not logged:
                log('單次流程：打開右上角戰鬥選單')
                logged = True
            # TURN 2 已先 reload 停掉 FULL AUTO，理應沒有動畫遮罩；仍只在
            # 按鈕真的可點時才點，沒開成選單就等一會兒再試。
            if click_viewport(int(menu_point['x']), int(menu_point['y']), jit=2,
                              label='menu:open'):
                last_menu_click = time.time()
                popup_deadline = min(deadline, time.time() + 1.5)
                while time.time() < popup_deadline:
                    check_stop()
                    sleep_i(rnd(0.12, 0.22))
                    point = retreat_menu_point()
                    if point and _click_retreat_menu_button(point):
                        return True
        sleep_i(rnd(0.2, 0.35))


def _retreat_stage(st, battle_url):
    """A URL change only counts as completion for the expected raid's result."""
    url = st.get('url') or ''
    if not url:
        return 'unknown'
    origin, _, route = battle_url.partition('#')
    raid = ONE_CYCLE_RAID_RE.fullmatch(route)
    if not raid:
        return 'changed'
    if url != battle_url:
        current, _, fragment = url.partition('#')
        result = (policy.QUEST_RESULT_ROUTE.fullmatch(fragment)
                  or re.fullmatch(r'result_multi/([0-9]+)/?', fragment))
        return 'left' if current == origin and result and result[1] == raid[1] else 'changed'
    retired = one_cycle_retired()
    if retired is None:
        return 'unknown'
    return 'left' if retired else 'battle'


def _wait_retreat_confirm_or_left(timeout=10.0, *, expected_raid=None):
    """Wait for the original raid's confirmation, retirement or matching result."""
    deadline = time.monotonic() + float(timeout)
    menu_since = None
    raid_url = expected_raid
    retried = False
    while True:
        check_stop()
        sleep_i(rnd(0.25, 0.4))
        st = battle_state() or {}
        check_challenge(st)
        url = st.get('url') or ''
        if raid_url is None and '#raid' in url:
            raid_url = url
        stage = _retreat_stage(st, raid_url or '')
        if stage in ('changed', 'left'):
            return stage, None
        if stage == 'unknown':
            if time.monotonic() >= deadline:
                return 'timeout', None
            menu_since = None
            continue
        point = retreat_confirm_point()
        if point:
            return 'confirm', point
        now = time.monotonic()
        if now >= deadline:
            return 'timeout', None
        if retried or st.get('dialog'):
            menu_since = None
            continue
        button = retreat_menu_point()
        if not button:
            menu_since = None
        elif menu_since is None:
            menu_since = now
        elif now - menu_since >= 1.5:
            # Only retry the menu here. Confirmation is handled separately.
            retried = True
            log('單次流程：戰鬥選單仍開啟，重新確認撤退按鈕並補點一次')
            _click_retreat_menu_button(button)


def _press_retreat_confirm(battle_url, point):
    return click_viewport(
        int(point['x']), int(point['y']), jit=0, label='retreat confirm ' + point.get('label', 'OK'),
        guard=lambda x, y: (x, y) == (point['x'], point['y'])
        and point.get('url') == battle_url and retreat_confirm_point() == point,
    )


def _wait_left_battle(timeout=20.0, *, battle_url, confirmation):
    """One retry only after continuous evidence the same action remains live."""
    start = time.monotonic()
    deadline = start + float(timeout)
    retry = bool(confirmation.get('epoch') and confirmation.get('message')
                 and confirmation.get('url') == battle_url)
    stable = 0
    retried = False
    while True:
        check_stop()
        sleep_i(rnd(0.25, 0.4))
        st = battle_state() or {}
        check_challenge(st)
        stage = _retreat_stage(st, battle_url)
        if stage == 'left':
            return True
        if stage == 'changed':
            log('！單次流程：撤退期間已離開原戰鬥，未再點擊')
            return False
        now = time.monotonic()
        if now >= deadline:
            log('！單次流程：等待撤退完成逾時，%s' %
                ('已補點一次，保留現場' if retried else '未持續確認原按鈕，不補點'))
            return False
        if not retry:
            continue
        # Once the control disappears, is obscured, or changes, an earlier click
        # may already be processing. Never re-arm it even if it later reappears.
        if (stage != 'battle' or st.get('epoch') != confirmation['epoch']
                or st.get('result') or st.get('salute') or st.get('cutin')
                or retreat_confirm_point() != confirmation):
            retry = False
            continue
        stable += 1
        if stable >= 3 and now - start >= 2.0:
            retry = False
            retried = _press_retreat_confirm(battle_url, confirmation)
            if retried:
                log('單次流程：同一撤退視窗持續可操作，已補點一次 %s，等待撤退完成'
                    % confirmation['label'])
            else:
                log('單次流程：補點前撤退按鈕已變更，僅等待原操作完成')


def _open_one_cycle_result_once(timeout=15.0):
    """從安全頁面開啟一次指定的結果連結。

    只有循環模式中「回到 supporter 網址卻等不到進場」時才用它重設頁面；
    每輪正常結束是透過撤退完成畫面的 Next 到結果畫面，不會走這裡。
    """
    check_stop()
    log('單次流程：開啟結果連結 %s' % ONE_CYCLE_RESULT_URL)
    try:
        st = _battle_state_raw() or {}
    except (CaptchaDetected, StopRequested):
        raise
    except Exception:
        return False
    check_challenge(st)
    cur = st.get('url') or ''
    if ('#raid' in cur or st.get('ready') or st.get('dialog')
            or st.get('attack') or not cur.startswith('https://game.granbluefantasy.jp/')):
        log('！單次流程：重試前畫面不安全，保留目前頁面')
        return False
    if cur.startswith(ONE_CYCLE_RESULT_URL):
        before = document_token()
        reload('one-cycle: 重開結果連結')
        if before is not None and not wait_new_document(before, timeout):
            log('！單次流程：重開結果連結後等不到新的 document')
            return False
        sleep_i(rnd(0.8, 1.2))
    else:
        cdp_call('Page.navigate', {'url': ONE_CYCLE_RESULT_URL}, timeout=30)
        note('navigate', url=ONE_CYCLE_RESULT_URL)
        deadline = time.time() + float(timeout)
        while True:
            check_stop()
            sleep_i(rnd(0.35, 0.55))
            try:
                cur = page_url() or ''
            except (CaptchaDetected, StopRequested):
                raise
            except Exception:
                cur = ''
            if cur.startswith(ONE_CYCLE_RESULT_URL):
                break
            if time.time() >= deadline:
                log('！單次流程：結果連結等不到結果頁（%s）' % cur[:100])
                return False
        sleep_i(rnd(0.8, 1.2))
    try:
        check_challenge(battle_state() or {})
        read_text()
    except (CaptchaDetected, StopRequested):
        raise
    except Exception as e:
        log('單次流程：讀取結果頁時略過一次錯誤', repr(e))
    check_stop()
    sleep_i(rnd(1.0, 1.4))
    return True


def _click_retire_next_and_wait_result(timeout=20.0, *, expected_raid=''):
    """Watch both transitions. The game may leave the retirement screen without Next.

    #result/<id> can still be loading. Wait for the matching #result/empty/<id>
    or rendered result text before the loop opens the next supporter URL.
    """
    deadline = time.monotonic() + float(timeout)
    raid_id = raid_url = None
    clicked = saw_result = False
    while True:
        check_stop()
        st = battle_state() or {}
        check_challenge(st)
        url = st.get('url') or ''
        parts = urlsplit(url)
        if url and parts.scheme != 'file' and (
                parts.scheme != 'https' or parts.netloc != 'game.granbluefantasy.jp'):
            log('！單次流程：已離開遊戲頁，停止等待結算')
            return None
        if expected_raid and url and url != expected_raid and _retreat_stage(st, expected_raid) != 'left':
            log('！單次流程：等待結算時戰鬥編號改變，未按 Next')
            return None
        route = parts.fragment
        raid = ONE_CYCLE_RAID_RE.fullmatch(route)
        result = (policy.QUEST_RESULT_ROUTE.fullmatch(route)
                  or re.fullmatch(r'result_multi/([0-9]+)/?', route))
        if result:
            saw_result = True
            if raid_id and result[1] != raid_id:
                log('！單次流程：結算編號與本場不符，停止')
                return None
            if not (st.get('dialog') or st.get('ready') or st.get('attack')):
                # The empty route is conclusive even if both labels are images.
                text = '' if policy.is_result('', url) else read_text()
                if policy.is_result(text, url):
                    if policy.is_empty_quest_result(text, url):
                        log('單次流程：已確認無掉落結算頁，不點 Quests')
                    return url
        elif raid_url and url and url != raid_url:
            log('！單次流程：等待 Next 時已離開原戰鬥，停止')
            return None
        elif raid and not (clicked or saw_result or st.get('dialog')):
            if raid_url is None:
                # Recheck the route before looking for Next. Some raids
                # advance to the result automatically during this transition.
                raid_url, raid_id = url, raid[1]
                continue
            point = retire_next_point()
            if point:
                if not click_viewport(int(point['x']), int(point['y']), jit=0,
                                      label='retire Next',
                                      guard=lambda x, y: (x, y) == (point['x'], point['y'])
                                      and page_url() == raid_url and retire_next_point() == point):
                    # Some quests advance while the pointer is moving to Next.
                    fresh = battle_state() or {}
                    check_challenge(fresh)
                    if fresh.get('url') != raid_url and _retreat_stage(fresh, raid_url) == 'left':
                        saw_result = True
                        continue
                    log('！單次流程：撤退完成畫面的 Next 點不到，停止，不補點')
                    return None
                clicked = True
                log('單次流程：已按下撤退完成畫面的 Next（只按一次），等結果畫面')
                deadline = time.monotonic() + float(timeout)
                continue
        if time.monotonic() >= deadline:
            log('！單次流程：等待%s逾時（%s），不補點 Next'
                % ('結算完成' if clicked or saw_result else '撤退畫面的 Next', url[:100]))
            return None
        sleep_i(rnd(0.15, 0.3))


def _finish_one_cycle_after_retreat(battle_url='', method='full'):
    log('單次流程：已確認撤退（%s）' % (page_url() or ''))
    result_url = _click_retire_next_and_wait_result(expected_raid=battle_url)
    if not result_url:
        return '單次流程中止：撤退完成後按不到 Next 或等不到結果畫面'
    # The automatic transition may have completed before we first probed for Next.
    raid = ONE_CYCLE_RAID_RE.fullmatch(urlsplit(battle_url).fragment)
    if raid and urlsplit(result_url).fragment.rstrip('/').split('/')[-1] != raid[1]:
        return '單次流程中止：結算編號與本場不符'
    log('單次流程：已到結果畫面（%s）' % result_url)
    action = 'FULL AUTO' if method == 'full' else 'ATTACK'
    return f'單次流程完成：進場 → {action} → TURN 2 → 撤退 → Next'


def _cycle_result_route(url):
    if not url.startswith('https://game.granbluefantasy.jp/#'):
        return None
    route = urlsplit(url).fragment
    match = policy.QUEST_RESULT_ROUTE.fullmatch(route) or re.fullmatch(r'result_multi/([0-9]+)/?', route)
    return match[1] if match else None


def _confirmed_cycle_result(st, method='full'):
    """Check the rendered result, including while resuming a timed break."""
    url = st.get('url') or ''
    result = _cycle_result_route(url)
    if (not result or any(st.get(key) for key in ('dialog', 'attack', 'turn'))
            or (method != 'attack' and st.get('ready'))):
        return None
    text = read_text()
    if _one_cycle_login_screen(text):
        raise NeedsLogin('結算頁需重新登入')
    # Some reward screens draw the title as an image. A bare #result/ID
    # is also used while loading, so require actual result content.
    heading = re.search(
        r'(?im)^\s*(?:(?:Quest|Raid|Battle) Results?|EXP Gained|Gained EXP|EXP Earned|Loot Collected|'
        r'獲得経験値|獲得アイテム|獲得EXP|獲得RP)\s*(?:$|[:：\d])', text)
    confirmed = (heading or st.get('resultView') or policy.is_empty_quest_result(text, url)
                 or any(marker in text for marker in policy.RESULT_MARKERS))
    return result if confirmed and page_url() == url else None


def _rest_result_id(method):
    st = _battle_state_raw()
    check_challenge(st)
    return _confirmed_cycle_result(st, method)


def _direct_attack_available(st, url, method, turn):
    return (st.get('url') == url and turn_number(st) == turn and st.get('attack')
            and (method == 'attack' or not st.get('full_active'))
            and not any(st.get(k) for k in ('dialog', 'result', 'salute', 'commandEnd'))
            and not (st.get('cutin') or '').strip())


_ATTACK_BUTTON = '.btn-attack-start'
_WIN_NEXT = '.prt-command-end:not(.retire):not(.lose):not(.defeat) .btn-result'
_DIRECT_POINT = """
(() => {
  __HELPERS__
  const hits = [...document.querySelectorAll(__SEL__)]
    .filter(el => !el.closest('.disable,.disabled,.is-disabled,.btn-disabled'))
    .map(__hitPoint).filter(Boolean);
  if (hits.length !== 1) return null;
  const [x, y] = hits[0];
  return {x, y, epoch: performance.timeOrigin};
})()
"""


def _direct_button(url, selector, method, *, turn=None):
    """Return None if still loading, False if the final check cancelled the click."""
    attack = selector == _ATTACK_BUTTON
    script = _js(_DIRECT_POINT, sel=selector)
    point = evaluate(script)
    if not point:
        return None

    def unchanged(x, y):
        current = _battle_state_raw()
        check_challenge(current)
        if (current.get('url') != url or current.get('dialog') or current.get('result')
                or (method != 'attack' and current.get('full_active'))
                or (attack and not _direct_attack_available(current, url, method, turn))):
            return False
        return (x, y) == (point['x'], point['y']) and evaluate(script) == point

    return click_viewport(point['x'], point['y'], jit=0,
                          label='ATTACK' if attack else 'battle Next', guard=unchanged)


def _after_direct_attack(st, turn, method):
    """Reload only the document we just attacked in, once per new turn."""
    RT.stats(turn=str(turn))
    log(f'單次流程：TURN {turn} 已按 ATTACK，等待本場結算或下一回合')
    epoch = st.get('epoch')
    if method != 'attack' or epoch is None:
        return True
    check_stop()
    read_text()  # Also stop on a text-only verification prompt.
    fresh = _battle_state_raw()
    check_challenge(fresh)
    if (fresh.get('url') != st['url'] or fresh.get('epoch') != epoch
            or turn_number(fresh) != turn
            or any(fresh.get(k) for k in ('dialog', 'result', 'salute', 'commandEnd', 'battlePopup'))):
        return True
    check_stop()
    reload(f'單次流程：TURN {turn} 攻擊後立即重新整理')
    return wait_new_document(epoch, 20.0)


def _click_cycle_receipt(st):
    """Never acknowledge a replacement popup, even if it has an OK at the same point."""
    def unchanged(x, y):
        fresh = _battle_state_raw()
        check_challenge(fresh)
        return (fresh.get('dialog') and fresh.get('ok') == [x, y]
                and not (fresh.get('attack') or fresh.get('turn'))
                and all(st.get(k) == fresh.get(k) for k in ('url', 'epoch', 'okDialog')))

    return click_viewport(*st['ok'], jit=0, label='result OK', guard=unchanged)


def _finish_attack_result(st, raid_id, method):
    """Wait through consecutive receipts, including the gap between their animations."""
    seen = set()
    deadline = time.monotonic() + CFG['battle_turn_wait']
    clean_since = dialog_since = None
    while True:
        check_stop()
        check_challenge(st)
        now = time.monotonic()
        url = st.get('url') or ''
        if url and _cycle_result_route(url) != raid_id:
            return '單次流程中止：結算編號與本場不符'
        if url and st.get('dialog'):
            clean_since = None
            if dialog_since is None:
                dialog_since = now
            key = rewards.receipt_key(st)
            if (key and key not in seen and len(seen) < 4 and st.get('ok')
                    and st.get('epoch') is not None and not (st.get('attack') or st.get('turn'))
                    and _click_cycle_receipt(st)):
                seen.add(key)
                dialog_since = now
                log('單次流程：已按結算獎勵 OK ·', ' '.join(key.split())[:32])
            elif now - dialog_since >= 8:
                return '單次流程中止：結算彈窗未關閉或無法辨識，未重複點擊'
        elif url and _confirmed_cycle_result(st, method) == raid_id:
            dialog_since = None
            if clean_since is None:
                clean_since = now
            elif now - clean_since >= 1.0:
                log('單次流程：已確認本場 ATTACK 結算', url)
                return '單次流程完成：進場 → ATTACK → 結算'
        else:
            clean_since = None
        if now >= deadline:
            return '單次流程中止：未確認本場結算完成，未進入下一輪'
        sleep_i(.2)
        st = _battle_state_raw()


def _direct_attack_round(url, method):
    """Attack once per new turn, or attack once then retreat for attack_retreat."""
    raid = ONE_CYCLE_RAID_RE.fullmatch(urlsplit(url).fragment)
    if not raid or not url.startswith('https://game.granbluefantasy.jp/#'):
        return '單次流程中止：未確認戰鬥網址'
    deadline = time.monotonic() + 5
    while True:
        check_stop()
        st = _battle_state_raw()
        check_challenge(st)
        if not _direct_attack_available(st, url, method, 1):
            return '單次流程中止：戰鬥或按鈕狀態改變，未按 ATTACK'
        sent = _direct_button(url, _ATTACK_BUTTON, method, turn=1)
        if sent:
            break
        if sent is False or time.monotonic() >= deadline:
            return '單次流程中止：ATTACK 無法點擊，未重試'
        sleep_i(.2)

    last_attack_turn = 1
    if not _after_direct_attack(st, last_attack_turn, method):
        return '單次流程中止：攻擊後重新整理逾時，未重複攻擊'
    deadline = time.monotonic() + CFG['battle_turn_wait']
    dialogs = _CycleDialogWait()
    next_sent = False
    turn2_since = None
    while time.monotonic() < deadline:
        check_stop()
        st = _battle_state_raw()
        check_challenge(st)
        current = st.get('url') or ''
        if _cycle_result_route(current):
            return _finish_attack_result(st, raid[1], method)
        elif current and current != url:
            return '單次流程中止：ATTACK 後已離開原戰鬥，未進入下一輪'
        elif current and not next_sent and st.get('dialog'):
            turn2_since = None
            if not dialogs.wait(url, time.monotonic(), allow_processing=True):
                return '單次流程中止：ATTACK 後彈窗未解除，未重複攻擊'
        elif current and not next_sent:
            dialogs.clear()
            if method == 'attack_retreat' and st.get('full_active'):
                return '單次流程中止：偵測到 FULL 已開啟，停止直接攻擊'
            # A victory can auto-navigate or expose a result button on the raid.
            sent = _direct_button(url, _WIN_NEXT, method)
            if sent is not None:
                # An automatic redirect while hovering may already be under way.
                next_sent = True
                log('單次流程：已按戰鬥結束畫面的 Next，等待結算' if sent else
                    '單次流程：Next 狀態已變更，等待自動結算，不補按')
            elif method == 'attack':
                turn = turn_number(st)
                if (turn is not None and turn > last_attack_turn
                        and _direct_attack_available(st, url, method, turn)):
                    sent = _direct_button(url, _ATTACK_BUTTON, method, turn=turn)
                    if sent is False:
                        return f'單次流程中止：TURN {turn} 點擊前畫面變化，未送出 ATTACK'
                    if sent:
                        last_attack_turn = turn
                        if not _after_direct_attack(st, turn, method):
                            return '單次流程中止：攻擊後重新整理逾時，未重複攻擊'
                        deadline = time.monotonic() + CFG['battle_turn_wait']
                        dialogs = _CycleDialogWait()
            elif (_direct_attack_available(st, url, method, 2)
                  and evaluate(_js(_DIRECT_POINT, sel=_ATTACK_BUTTON))):
                if turn2_since is None:
                    turn2_since = time.monotonic()
                elif time.monotonic() - turn2_since >= .5:
                    fresh = _battle_state_raw()
                    check_challenge(fresh)
                    if _direct_attack_available(fresh, url, method, 2):
                        return _retreat_one_cycle(url, method)
                    turn2_since = None
            else:
                turn2_since = None
        else:
            turn2_since = None
        sleep_i(.25)
    return f'單次流程中止：TURN {last_attack_turn} 攻擊後未確認結算或下一回合，未重複攻擊'


def _rest_between_cycles(clock, auto_resume, method):
    """Keep the same worker, input lease, target and battle count across a timed break."""
    clock.rest()
    if not auto_resume:
        return f'已達運行時間上限，定時休息 {clock.last_minutes} 分鐘，結束後手動繼續'
    raid_id = _rest_result_id(method)
    if not raid_id:
        return '單次流程中止：休息前無法確認本場結算，已取消自動繼續'
    _IDLE_WATCH.reset()
    RT.begin_rest(clock.left())
    set_phase('rest')
    log('迴圈執行：定時休息 %d 分鐘，結束後複查本場結算並繼續原關卡，F8 取消' % clock.last_minutes)
    try:
        while clock.left() > 0:
            check_stop()
            if stop_requested():
                return '使用者安全停止，已取消定時繼續'
            sleep_i(min(1.0, clock.left()))
            RT.tick_rest(clock.left())
        check_stop()
        if stop_requested():
            return '使用者安全停止，已取消定時繼續'
        clock.start()
        if _rest_result_id(method) != raid_id:
            return '單次流程中止：休息後無法核對原結算頁，未開啟下一輪'
    finally:
        RT.end_rest()
    set_phase('one_cycle')
    log('迴圈執行：定時休息結束，已複查本場結算，繼續原關卡')
    return None


def run_one_cycle(url=None, loop=False, *, cycle_clock=None, auto_resume=False, method='full'):
    """Keep the same target and battle method until a verified result, stop or limit."""
    global BATTLES_DONE
    if not isinstance(method, str) or method not in gbf_config.CYCLE_METHODS:
        return '單次流程未開始：戰鬥方式無效'
    target = (url or ONE_CYCLE_URL) if method == 'full' else normalize_one_cycle_url(url)
    if not one_cycle_url_parts(target):
        log('！單次流程：目標網址格式不允許（只接受 #quest/supporter/<關卡ID>/<難度>）：%r'
            % (target,))
        return '單次流程未開始：目標網址格式不允許'
    set_phase('one_cycle')
    check_stop()
    # A fresh Chrome can answer CDP before the game finishes navigating away
    # from about:blank. Wait briefly before the safe-page check below.
    if not _wait_for_gbf_page():
        global KEEP_CHROME
        KEEP_CHROME = True
        log('單次流程：GBF 分頁尚未載入；保留 Chrome 供檢查後重試')
        return '單次流程未開始：GBF 分頁載入逾時（Chrome 已保留）'
    # 不從別人的戰鬥中動手：避免把正在打的 raid 導航掉。
    try:
        st = _battle_state_raw()
    except Exception as e:
        log('！單次流程：讀不到目前畫面 -> 不執行', repr(e))
        return '單次流程未開始：讀不到目前畫面'
    if not isinstance(st, dict) or not st:
        log('！單次流程：目前畫面狀態是空的 -> 不執行')
        return '單次流程未開始：讀不到目前畫面'
    check_challenge(st)
    cur = st.get('url') or ''
    try:
        gbf_ok = bool(is_gbf_page())
    except (CaptchaDetected, StopRequested):
        raise
    except Exception:
        gbf_ok = False
    if not gbf_ok:
        log('！單次流程：目前不是 GBF 分頁 -> 不執行')
        return '單次流程未開始：目前不是 GBF 分頁'
    # A completed result page can be used to start the next explicit run.
    # Never navigate away from an active battle or an open dialog.
    result_page = bool(_cycle_result_route(cur) or re.search(r'#result(?:/|$)', cur))
    if ('#raid' in cur or (method != 'attack' and st.get('ready')) or st.get('dialog')
            or st.get('attack')
            or ((not result_page) and (st.get('result') or st.get('turn') is not None))):
        log('！單次流程：目前畫面不是安全的首頁／列表狀態（%s）-> 不執行' % cur[:100])
        return '單次流程未開始：目前畫面不是安全的首頁或列表'

    RT.stats(active_action=gbf_config.CYCLE_METHODS[method])
    log('單次／迴圈 · 戰鬥方式', gbf_config.CYCLE_METHODS[method])
    rounds = 0
    last_success = None
    retried_entry = False
    entry_failures = {
        '單次流程未開始：等不到助戰頁',
        '單次流程未開始：找不到 OK',
    }
    while True:
        check_stop()
        if rounds == 0:
            if stop_requested():
                return '使用者安全停止'
        else:
            if stop_requested():
                log('收到安全停止：已做完 %d 輪，停止再進下一輪' % rounds)
                return last_success
            if cycle_clock is not None and cycle_clock.due():
                reason = _rest_between_cycles(cycle_clock, auto_resume, method)
                if reason:
                    return reason
                check_stop()
                if stop_requested():
                    return last_success
            log('單次循環：第 %d 輪開始（回到 %s）' % (rounds + 1, target))
        result = _run_one_cycle_round(target, method=method)
        if result.startswith('單次流程完成'):
            retried_entry = False
            rounds += 1
            BATTLES_DONE += 1
            RT.stats(battles_done=BATTLES_DONE)
            last_success = result
            log('單次流程：第 %d 輪完成（%s）' % (rounds, result.partition('：')[2]))
            if not loop:
                log('執行一輪完成，停在結算頁。若要重複，請選「迴圈執行」')
                return result
            if MAX_BATTLES and rounds >= MAX_BATTLES:
                log('迴圈執行已達場數上限 %d，停在結算頁' % MAX_BATTLES)
                return result
            if method != 'attack':  # Direct results already waited for the last reward popup.
                sleep_i(rnd(0.5, 0.9))
            continue
        if method == 'full' and rounds > 0 and result in entry_failures and not stop_requested():
            if retried_entry:
                log('！單次流程：本輪已重試一次，停止重複進場')
                return result
            retried_entry = True
            log('單次流程：進場尚未觸發（%s）-> 再開結果連結重試' % result)
            if not _open_one_cycle_result_once():
                return '單次流程中止：無法開啟結果連結'
            continue
        return result


def _run_one_cycle_round(target, *, method='full'):
    """執行一輪（呼叫前必須已確認目前不是戰鬥中、可以安全導航）。"""
    global KEEP_CHROME
    log('單次流程開始：直接開啟目標', target)
    cdp_call('Page.navigate', {'url': target}, timeout=30)
    note('navigate', url=target)
    log('單次流程：已開啟目標，等待英日文助戰頁及關卡 OK')
    try:
        ready = _wait_one_cycle_supporter(target, 45.0, method=method)
    except UnexpectedOneCycleRaid as exc:
        KEEP_CHROME = True
        log('！單次流程：助戰確認前已被導向戰鬥，保留 Chrome：%s' % exc)
        return '單次流程中止：助戰確認前已進入戰鬥'
    except SupporterOKTimeout as exc:
        log('單次流程：%s，未點擊' % exc)
        return '單次流程未開始：' + str(exc)
    if not ready:
        log('單次流程：等不到助戰頁，未點擊')
        return '單次流程未開始：等不到助戰頁'
    log('單次流程：已找到目標關卡 OK，點擊前再次確認')
    if not click_one_cycle_supporter_ok(target):
        log('！單次流程：找不到目標關卡可點的 OK -> 停止')
        return '單次流程未開始：找不到 OK'
    if method != 'full':
        st = _wait_one_cycle_battle(45.0, method=method)
        if not st:
            KEEP_CHROME = True
            if method == 'attack':
                return '單次流程中止：未確認 TURN 1 的 ATTACK，請檢查戰鬥畫面與彈窗'
            return '單次流程中止：未確認 TURN 1 的 ATTACK，請檢查 FULL 及畫面'
        return _direct_attack_round(st['url'], method)
    st = _wait_one_cycle_battle(45.0)
    if not st:
        KEEP_CHROME = True
        log('！單次流程：按 OK 後等不到 FULL 可用的戰鬥畫面 -> 停止（沒有按 FULL／撤退）')
        return '單次流程中止：等不到戰鬥畫面'
    refresh_rule = BattleRefresh()
    if refresh_rule.entered():
        battle_url = st.get('url')
        before = document_token()
        reload('全局規則 · 入場 30% 機率刷新一次')
        if before is not None and not wait_new_document(before, 20.0):
            return '單次流程中止：等不到戰鬥畫面'
        st = _wait_one_cycle_battle(45.0, processing_raid=battle_url)
        if not st or (battle_url and st.get('url') != battle_url):
            return '單次流程中止：等不到戰鬥畫面'
    log('單次流程：戰鬥畫面 ready（TURN %s）-> 按 FULL AUTO，等 TURN 2' % st.get('turn'))
    battle_url = st.get('url')
    if not click_one_cycle_full(battle_url):
        log('！單次流程：按 FULL 前確認失敗 -> 停止（沒有開選單／撤退）')
        return '單次流程中止：找不到 FULL 按鈕'
    delay = refresh_rule.full_started(turn_number(st))
    if delay is not None:
        log('全局規則 · FULL 後 %.1f 秒刷新一次' % delay)
    if not _wait_one_cycle_turn2(refresh_rule=refresh_rule, battle_url=st.get('url')):
        log('！單次流程：未到 TURN 2（提前結算／超時／非預期畫面）-> 不開選單撤退，停止')
        return '單次流程中止：未到 TURN 2'
    check_stop()
    log('單次流程：已到 TURN 2 -> reload 停 FULL AUTO')
    st = _reload_one_cycle_turn2(45.0, expected_raid=battle_url)
    if st and battle_url and st.get('url') != battle_url:
        return '單次流程中止：戰鬥已變更，取消撤退'
    if not st:
        log('！單次流程：reload 後等不到可操作的 TURN >= 2 戰鬥畫面 -> 停止（不開 menu／不撤退）')
        return '單次流程中止：reload 後等不到 TURN 2 戰鬥畫面'
    return _retreat_one_cycle(st.get('url') or battle_url or '', method)


def _retreat_one_cycle(battle_url, method):
    check_stop()
    log('單次流程：開右上角 menu -> 撤退')
    if not _open_raid_menu_and_click_retreat():
        log('！單次流程：未能打開戰鬥選單並點到撤退 -> 停止')
        return '單次流程中止：無法點擊撤退'
    state, point = _wait_retreat_confirm_or_left(10.0, expected_raid=battle_url)
    if state == 'left':
        return _finish_one_cycle_after_retreat(battle_url, method)
    if state == 'changed':
        return '單次流程中止：撤退前已離開原戰鬥'
    if state != 'confirm':
        log('！單次流程：未找到可核對的 Retreat／撤退確認視窗，未點擊')
        return '單次流程中止：等不到撤退確認視窗'
    if not _press_retreat_confirm(battle_url, point):
        return '單次流程中止：撤退確認按鈕已變更，未點擊'
    log('單次流程：已送出撤退確認點擊（%s），等待撤退完成' % point.get('label', 'OK'))
    if _wait_left_battle(20.0, battle_url=battle_url, confirmation=point):
        return _finish_one_cycle_after_retreat(battle_url, method)
    return '單次流程中止：未能確認本場撤退完成'


# ===================== 一次完整的執行（CLI 與桌面版共用）=====================
SESSION_DEFAULTS = {
    'port': None, 'chrome': None, 'profile_dir': None, 'url': None,
    'list_url': None, 'no_launch': False, 'launch_timeout': 45.0,
    'dry': False, 'no_cleanup': False, 'keep_chrome': False,
    'notify': False, 'max_battles': 0, 'skip_cutin': True, 'assist_preset': 1,
    'one_cycle': False, 'one_cycle_loop': False, 'one_cycle_url': None, 'auto_resume': False,
    'one_cycle_method': 'full',
}


def session_options(values=None):
    """把使用者給的參數補齊成一份完整的執行選項（UI 與 CLI 共用同一份定義）。"""
    out = dict(SESSION_DEFAULTS)
    for key, value in (values or {}).items():
        if key in out:
            out[key] = value
    try:
        out['port'] = int(out['port']) if out['port'] else None
    except (TypeError, ValueError):
        out['port'] = None
    try:
        out['max_battles'] = max(0, int(out['max_battles'] or 0))
    except (TypeError, ValueError):
        out['max_battles'] = 0
    try:
        out['launch_timeout'] = float(out['launch_timeout'] or 45.0)
    except (TypeError, ValueError):
        out['launch_timeout'] = 45.0
    for key in ('dry', 'no_cleanup', 'keep_chrome', 'notify', 'skip_cutin', 'no_launch',
                'one_cycle', 'one_cycle_loop', 'auto_resume'):
        out[key] = bool(out[key])
    out['one_cycle_url'] = normalize_one_cycle_url(out.get('one_cycle_url'))
    out['assist_preset'] = normalize_assist_preset(out.get('assist_preset'))
    return out


from run_lock import exclusive_input, InputBusy

@exclusive_input
def run_session(opts=None, *, initialized=False, cycle_clock=None):
    """跑一次完整的自動刷本（命令列與桌面版共用的入口）。回傳結束原因字串。

    所有例外都會在這裡被收斂成「安全停止 + 案發現場」，不會丟回 UI 的執行緒
    —— UI 需要的是「結束原因」，不是 traceback。
    """
    global PORT, LIST_URL, TARGET_ID, KEEP_CHROME, MAX_BATTLES, SKIP_CUTIN
    global STOPPED, BATTLES_DONE, ASSIST_PRESET
    global _IDLE_ENABLED, _IDLE_SAMPLE

    o = session_options(opts)
    _IDLE_WATCH.reset()
    _IDLE_SAMPLE = 0.0
    _IDLE_ENABLED = not o['dry']
    # Raid Desk can start multiple consecutive sessions in the same process.
    LIST_URL = o['list_url']
    TARGET_ID = None
    PORT = None
    TRAIL.clear()
    STOPPED = False
    BATTLES_DONE = 0
    SKIP_CUTIN = o['skip_cutin']
    ASSIST_PRESET = o['assist_preset']
    KEEP_CHROME = o['keep_chrome']
    MAX_BATTLES = o['max_battles']
    CFG['notify_popup'] = o['notify']
    if initialized:
        # Raid Desk owns the session and may already have requested a stop.
        display = RT.snapshot()["options"]
        RT.set_options({**o, "rules": display.get("rules", []),
                        "record_history": display.get("record_history", True),
                        "protections": display.get("protections", [])})
    else:
        RT.clear_stop()
        RT.set_options(o)
        RT.session_start(dict(o, history_mode='cdp-cli'))
    profile = o['profile_dir'] or os.path.join(HERE, 'chrome-profile')
    reason = '正常結束'
    abnormal = False        # 非使用者意願的結束（例外、驗證頁、連線失效）→ phase=error
    end_phase = None        # 有指定就用它（例如 needs_login），否則照 abnormal 決定
    set_phase('chrome')
    try:
        check_stop()
        PORT = ensure_chrome(o)
        RT.set_chrome(port=PORT, profile=profile, connected=False)
        bind(PORT)
        RT.set_chrome(connected=True)
        log('connected target', TARGET_ID, page_title(), page_url())

        if o['one_cycle']:
            reason = run_one_cycle(url=o.get('one_cycle_url'),
                                   loop=o['one_cycle_loop'], cycle_clock=cycle_clock,
                                   auto_resume=o['auto_resume'], method=o['one_cycle_method']) or '單次流程完成'
            abnormal = reason.startswith(('單次流程中止', '單次流程未開始'))
            return reason

        if not LIST_URL:
            LIST_URL = cdp.find_bookmark_url('本', profile)
            if LIST_URL:
                log('列表 URL（書籤「本」）', LIST_URL)
        if not LIST_URL:
            try:
                if is_list_screen(read_text()):
                    LIST_URL = page_url()
                    log('列表 URL（啟動時那頁）', LIST_URL)
            except CaptchaDetected as e:
                stop_and_capture('啟動時偵測到驗證頁：%s' % e, kind='captcha')
                return '啟動時偵測到驗證頁'
            except Exception:
                pass
        if not LIST_URL and CFG['fallback_list_url']:
            # 全新下載的人沒有書籤「本」、啟動時也不在列表頁 —— 以前的結果是
            # 「永遠回不去列表」的無限空轉。這裡退回遊戲自己的救援依頼一覧網址。
            LIST_URL = CFG['fallback_list_url']
            log('列表 URL（書籤「本」與啟動那頁都不是列表 -> 用設定裡的後備值）', LIST_URL)
            log('  這個網址不對的話：控制台「設定」→「後備列表網址」，或命令列 --list-url。')

        if not o['no_cleanup'] and not o['dry']:
            set_phase('cleanup')
            try:
                clear_unclaimed()
            except CaptchaDetected as e:
                stop_and_capture('開場清理未確認バトル時偵測到驗證頁：%s' % e, kind='captcha')
                return '開場清理時偵測到驗證頁'
            except StopRequested:
                raise
            except Exception as e:
                log('開場清未確認バトル失敗', repr(e))

        run(dry=o['dry'])
    except StopRequested as e:
        reason = '使用者要求立即停止'
        log('停止：%s' % e)
    except CaptchaDetected as e:
        stop_and_capture('偵測到 CAPTCHA／Access Verification：%s' % e, kind='captcha')
        reason = '偵測到 CAPTCHA／Access Verification'
        abnormal = True
    except (TabLost, ConnectionError) as e:
        stop_and_capture('GBF 分頁／CDP 連線失效：%r' % (e,), kind='disconnect')
        reason = 'CDP 連線失效'
        abnormal = True
    except SystemExit as e:
        reason = '結束：%s' % (e,)
        log('！ %s' % (e,))
        abnormal = True
    except NeedsLogin as e:
        reason = '需要手動登入一次：在 GBF 那個 Chrome 視窗登入後，再按「開始」'
        end_phase = 'needs_login'
        KEEP_CHROME = True
        log('！ %s（%s）' % (reason, e))
        log('保留 Chrome 供手動登入；登入完成後可直接再按「開始」')
    except KeyboardInterrupt:
        RT.request_stop("now")
        reason = '使用者中斷（Ctrl+C）'
        log('收到 Ctrl+C -> 收尾')
    except Exception as e:
        log('ERR 未預期例外', repr(e))
        RT.set_error(repr(e))
        reason = '未預期例外：%r' % (e,)
        abnormal = True
    finally:
        mode = RT.stop_mode
        if abnormal and not STOPPED and mode != 'now' and not o['dry']:
            stop_and_capture(reason, kind='error')
        if mode and not STOPPED:
            source = RT.stop_source
            if mode == 'safe':
                reason = '到時間自動安全停止' if source == 'time_limit' else '手動安全停止'
            else:
                reason = '使用者立即停止'
            try:
                stop_and_capture(reason, kind='user', extra={'stop_source': source}, capture=False)
            except Exception as e:
                log('寫入停止記錄失敗', repr(e))
        try:
            shutdown()
        except Exception as e:
            log('收尾失敗', repr(e))
        RT.session_finish(reason, phase=end_phase or (
            'error' if abnormal or (STOPPED and not mode)
            or reason.startswith(('單次流程中止', '單次流程未開始')) else 'stopped'))
        log('本次執行結束：%s（已打 %d 場）' % (reason, BATTLES_DONE))
    return reason


def main():
    parser = argparse.ArgumentParser(description='GBF 自動刷本（CDP 版：不搶滑鼠、不搶 foreground）')
    parser.add_argument('--port', type=int, help='連線到已經開著的 debug port（不開新 Chrome）')
    parser.add_argument('--chrome', help='chrome.exe 路徑')
    parser.add_argument('--profile-dir', help='Chrome user-data-dir（預設 ./chrome-profile）')
    parser.add_argument('--url', default=cdp.DEFAULT_URL, help='要開啟的遊戲網址')
    parser.add_argument('--list-url', help='「救援依頼一覧」URL（不指定就自動找書籤「本」或沿用啟動時那頁）')
    parser.add_argument('--no-launch', action='store_true', help='不准自動開 Chrome')
    parser.add_argument('--launch-timeout', type=float, default=45.0)
    parser.add_argument('--dry', action='store_true', help='只讀畫面印狀態，不送任何輸入')
    parser.add_argument('--check', action='store_true', help='只列出 Chrome 分頁然後離開')
    parser.add_argument('--no-cleanup', action='store_true', help='開場不清未確認バトル')
    parser.add_argument('--keep-chrome', action='store_true',
                        help='結束時保留 debug Chrome（預設只關閉「本次啟動」的那一個）')
    parser.add_argument('--notify', action='store_true',
                        help='安全停止時額外跳 MessageBox 通知（預設只有音效＋console）')
    parser.add_argument('--max-battles', type=int, default=0,
                        help='打到這麼多場就正常結束（0 = 不限；做有界測試用）')
    parser.add_argument('--no-skip-cutin', action='store_true',
                        help='關閉長動畫跳過（預設會偵測到 cut-in 就 reload）')
    parser.add_argument('--assist-preset', type=int, choices=ASSIST_PRESETS, default=1,
                        help='救援設定 1／2／3／4（預設 1：不篩名稱／HP／人數，直接進第一張）')
    parser.add_argument('--config', help='設定檔路徑（預設 ./config.json；不存在就用內建預設值）')
    args = parser.parse_args()

    install_signal_handlers()
    opts = dict(vars(args))
    opts['skip_cutin'] = not opts.pop('no_skip_cutin', False)
    load_config(args.config)

    if args.check:
        info = chrome_targets(port=args.port, profile_dir=args.profile_dir)
        if not info['alive']:
            print(info.get('error') or '沒有偵測到活著的 debug Chrome（這不會順手幫你開一個）')
        for t in info['targets']:
            print('%-8s %s | %s' % (t['type'], t['title'][:40], t['url'][:70]))
        return

    run_session(opts)


if __name__ == '__main__':
    try:
        main()
    except InputBusy as exc:
        print(exc)
        raise SystemExit(1)
