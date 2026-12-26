# -*- coding: utf-8 -*-
"""GBF auto raid loop (standalone). Double-click desktop bat to run."""
import ctypes, time, sys, os, re, subprocess, random, math
from contextvars import ContextVar
from ctypes import wintypes
import numpy as np
from PIL import ImageGrab, Image

from cdp_engine import policy
from battle_refresh import BattleRefresh

HERE = os.path.dirname(os.path.abspath(__file__))
UIA = os.path.join(HERE, 'uia.ps1')
TMP = os.path.join(HERE, '_text.tmp')
LAYOUT = os.path.join(HERE, '_layout.tmp')
REF = np.asarray(Image.open(os.path.join(HERE, 'ref_turn1.png')).convert('L'), dtype=float).ravel()
REF_NORM = (REF - REF.mean()) / (REF.std() + 1e-6)

# ===================== 可調設定 =====================
CFG = {
    'raid': 'シエテＨＬ',
    'window_title': ('グランブルー', 'Chrome'),
    # (人數上限, 最低 HP%)；人數越少越可以接受低血線
    'hp_thresholds': policy.DEFAULT_TIERS,
    'unknown_screen_limit': 15,      # 連續 unknown screen 幾次就放棄這一輪
    'save_captcha_screenshot': False,  # 只在本機明確啟用
    'captcha_markers': ('access verification', 'enter the verification below',
                        'enter verification here', 'captcha'),
    'full_idle_refresh': 5.0,        # 點擊 FULL 後幾秒沒有轉換畫面就視為發呆／技能停住 -> F5 再試
    'first_full_wait': (3.5, 5.0),   # 入場 boss 動畫 reload 後，第一次點擊 FULL 前等待 UI 載入
    'turn_ready_sim': 0.95,          # TURN1 入場門檻（改版面／縮放要重新校）
    'turn_changed_sim': 0.85,        # 低於這個值就視為不是 TURN 畫面
    'page_top': 110,                 # 視窗頂端到網頁內容的 offset
    'hp_bar_offset': 8,              # UIA countdown text Top - HP bar centre (abs px)
    'list_scroll_max': 8,            # PageDown 掃清單最多幾次
    'list_refresh': (453, 387),      # list reload button centre
    'preset4': (432, 445),         # 救援検索：設定4（シエテＨＬ）
    'ended_ok': (273, 615),          # ended-raid dialog OK
    'candidate_hp_x': 300,           # 候選卡：HP 條中段的 x
    'dialog_limit_ok': (277, 620),   # 選擇卡片後「参戦人数上限」OK
    'party_confirm': (372, 800),     # 編成畫面：OK
    'party_change_ok': (369, 613),   # パーティ編成変更 confirm OK
    'dialog_max3_ok': (272, 615),    # 「最大3つ」OK
    'max3_rest': (175.0, 200.0),     # 看到「最大3つ」上限提示後休息幾秒再做
    'dialog_limit_dismiss': (272, 615),  # 一般「参戦人数上限」彈窗
    'victory_ok': (272, 545),        # バトルに勝利 OK
    'exp_ok': (270, 675),            # 獲得経験値 OK
    'mission_close': (267, 712),     # ミッション達成 閉じる
    'treasure_close': (142, 650),    # トレジャーアビリティ 閉じる
    'full_attack': (103, 505),        # バトル：FULL
}

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

user32 = ctypes.windll.user32 if os.name == 'nt' else None


# The GUI binds one foreground-only adapter to its worker. The console entry
# point keeps its original I/O and has no dependency on Tk or Tesseract.
_desk = ContextVar('siete_desk', default=None)


def run_desk(session):
    token = _desk.set(session)
    try:
        run()
    finally:
        _desk.reset(token)


def wait(seconds):
    desk = _desk.get()
    if desk is None:
        time.sleep(seconds)
    else:
        desk.io.sleep(seconds)


class ManualCheck(Exception):
    """Stop all further input until the user checks the page."""

def log_cards(cards):
    return [{k: card.get(k) for k in ('i', 'hp', 'count', 'ym')} for card in cards]

def is_window(hwnd):
    """hwnd 是否仍是有效視窗；Chrome 關閉／重建後會變 False。"""
    return bool(hwnd) and bool(user32.IsWindow(hwnd))


class WindowLost(Exception):
    """Chrome 視窗失效；由 main 外層 loop 重新尋找視窗。"""


class CaptchaDetected(Exception):
    """Access Verification 出現：一定要立即停止 input，交回人手。"""


def window_title(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def is_gbf_window(hwnd):
    """仍是 GBF 的 Chrome 標籤頁（換了 tab 標題會變，不可以只靠 hwnd）。"""
    return is_window(hwnd) and all(s in window_title(hwnd) for s in CFG['window_title'])


def is_list_screen(txt):
    """真・救援一覧：要有兩個搜尋 tab；『救援依頼一覧へ』按鈕不算。"""
    return all(s in txt for s in ('救援依頼一覧', '新着マルチ', '救援検索'))


def captcha_present(txt):
    t = (txt or '').lower()
    return any(m in t for m in CFG['captcha_markers'])


def handle_captcha_stop(hwnd):
    """CAPTCHA 出現：立即停止所有輸入，預設不存圖。"""
    log('！！！ CAPTCHA / Access Verification 出現 -> 立即停止，不會再送任何輸入。請人手完成驗證，之後自行重新啟動。')
    if not CFG['save_captcha_screenshot'] or not is_gbf_window(hwnd) or user32.GetForegroundWindow() != hwnd:
        return
    try:
        grab(hwnd).save(os.path.join(HERE, 'captcha_stop.png'))
        log('captcha screenshot saved: captcha_stop.png')
    except Exception as e:
        log('captcha screenshot failed', repr(e))


def log(*a):
    desk = _desk.get()
    if desk is not None:
        return desk.log(*a)
    line = time.strftime('%H:%M:%S') + ' ' + ' '.join(str(x) for x in a)
    print(line, flush=True)
    try:
        with open(os.path.join(HERE, 'gbf_auto.log'), 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


# ===================== 模擬真人隨機性 =====================
def rnd(a, b):
    return random.uniform(a, b)


def pause(base, var=0.25, lo=0.02):
    """暫停 base 秒，前後 ±var 比例隨機，避免固定節奏。"""
    time.sleep(max(lo, base * random.uniform(1 - var, 1 + var)))


class POINT(ctypes.Structure):
    _fields_ = [('x', wintypes.LONG), ('y', wintypes.LONG)]


def cursor_pos():
    p = POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def bounds_from_rect(r):
    """網頁內容區（避開 Chrome 分頁列／網址列／書籤列同窗口邊緣）。"""
    return r.left + 2, r.top + CFG['page_top'], r.right - 3, r.bottom - 3


def page_bounds(hwnd):
    return bounds_from_rect(get_rect(hwnd))


def human_move(tx, ty, hwnd=None, bounds=None):
    """用 mouse_event 相對移動，沿微微彎曲的路徑逐格移動到目標（非瞬移）；
    如果有 hwnd，全程夾在網頁內容區內，不會飄出 Chrome 視窗外。"""
    if hwnd:
        bx0, by0, bx1, by1 = bounds if bounds is not None else page_bounds(hwnd)
        tx = min(max(tx, bx0), bx1); ty = min(max(ty, by0), by1)
    sx, sy = cursor_pos()
    if hwnd and not (bx0 <= sx <= bx1 and by0 <= sy <= by1):
        # cursor 原本在網頁外面 → 直接搬入範圍（不會 click）
        user32.SetCursorPos(min(max(sx, bx0), bx1), min(max(sy, by0), by1))
        sx, sy = cursor_pos()
        time.sleep(rnd(0.02, 0.05))
    dx, dy = tx - sx, ty - sy
    dist = math.hypot(dx, dy)
    if dist < 4:
        user32.mouse_event(0x0001, 1, 0, 0, 0)
        time.sleep(rnd(0.02, 0.06))
        user32.mouse_event(0x0001, -1, 0, 0, 0)
        return
    off = rnd(-0.10, 0.10) * dist           # 隨機弧度
    cx = sx + dx * rnd(0.35, 0.65) - dy / dist * off
    cy = sy + dy * rnd(0.35, 0.65) + dx / dist * off
    steps = max(4, min(12, int(dist / 70) + random.randint(1, 3)))
    for i in range(1, steps + 1):
        t = i / steps
        x = int(round((1 - t) ** 2 * sx + 2 * (1 - t) * t * cx + t * t * tx))
        y = int(round((1 - t) ** 2 * sy + 2 * (1 - t) * t * cy + t * t * ty))
        if hwnd:
            x = min(max(x, bx0), bx1); y = min(max(y, by0), by1)
        qx, qy = cursor_pos()
        user32.mouse_event(0x0001, x - qx, y - qy, 0, 0)
        time.sleep(rnd(0.004, 0.012))
    qx, qy = cursor_pos()
    if (qx, qy) != (tx, ty):
        # mouse_event 是相對位移，會受 Windows 滑鼠加速影響，最後一步可能差幾十 px；
        # 用 SetCursorPos 絕對定位，確保 input_allowed 的 cursor 檢查穩定通過。
        user32.SetCursorPos(tx, ty)
    time.sleep(rnd(0.02, 0.06))
    if random.random() < 0.5 and (not hwnd or (bx0 < tx < bx1 and by0 < ty < by1)):
        user32.mouse_event(0x0001, random.choice([-1, 0, 1]), random.choice([-1, 0, 1]), 0, 0)
        time.sleep(rnd(0.01, 0.03))

class RECT(ctypes.Structure):
    _fields_ = [('left', wintypes.LONG), ('top', wintypes.LONG), ('right', wintypes.LONG), ('bottom', wintypes.LONG)]

def find_hwnd():
    hs = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, l):
        n = user32.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(h, buf, n + 1)
        if all(s in buf.value for s in CFG['window_title']):
            hs.append(h)
        return True
    user32.EnumWindows(cb, 0)
    return hs[0] if hs else None

def get_rect(hwnd):
    if not is_window(hwnd):
        raise WindowLost('get_rect: hwnd %r 已失效' % (hwnd,))
    r = RECT()
    res = ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r))
    if res == 0 and r.right > r.left:
        return r
    r2 = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r2))
    return r2

def grab_rect(r):
    desk = _desk.get()
    if desk is not None:
        return desk.capture(r)
    # all_screens=True：跨螢幕／負座標時 bbox 使用同一個虛擬桌面座標系
    return ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True)


def grab(hwnd):
    return grab_rect(get_rect(hwnd))

def on_screen(x, y):
    """點是否在虛擬桌面（所有螢幕）範圍內；負座標的副螢幕也計算。"""
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    return vx <= x < vx + vw and vy <= y < vy + vh

def input_allowed(hwnd, target=None):
    """送 input 前最後一關：GBF tab、有 foreground、cursor 沒有被搶走。

    這裡不再 spawn PowerShell 讀字：CAPTCHA 頁的 Chrome 標題會變（不再是 GBF），
    所以 is_gbf_window() 已經會擋住 input；而主流程每次 read_text() 仍會 raise
    CaptchaDetected。這樣每次 click 可以少一個 PowerShell 啟動。
    """
    desk = _desk.get()
    if desk is not None:
        return desk.check(hwnd)
    if not is_gbf_window(hwnd):
        return False
    if user32.GetForegroundWindow() != hwnd:
        return False
    if target is not None:
        cx, cy = cursor_pos()
        if abs(cx - target[0]) > 4 or abs(cy - target[1]) > 4:
            return False
        if not on_screen(cx, cy):
            return False
    return True

def click(hwnd, x, y, jit=4):
    desk = _desk.get()
    if desk is not None:
        return desk.click(hwnd, x, y)
    if not is_window(hwnd):
        raise WindowLost('click: hwnd %r 已失效' % (hwnd,))
    if not ensure_fg(hwnd):
        log('！foreground 不是 GBF -> 不點擊，等一等')
        return False
    if not is_gbf_window(hwnd):
        log('！現在不是 GBF 標籤頁 -> 不點擊')
        return False
    r = get_rect(hwnd)
    bounds = bounds_from_rect(r)
    bx0, by0, bx1, by1 = bounds
    tx = min(max(r.left + x + random.randint(-jit, jit), bx0), bx1)   # 落點隨機偏移，但不會超出網頁
    ty = min(max(r.top + y + random.randint(-jit, jit), by0), by1)
    if not on_screen(tx, ty):
        log('！點擊目標超出螢幕範圍 -> 不點擊')
        return False
    human_move(tx, ty, hwnd, bounds)
    time.sleep(rnd(0.05, 0.20))                  # 到達後暫停一下
    if not input_allowed(hwnd, (tx, ty)):         # focus／tab／cursor 中途變了 → 不要點擊
        cx, cy = cursor_pos()
        log('！input guard 擋住', 'target', (tx, ty), 'cursor', (cx, cy),
            'fg', user32.GetForegroundWindow(), 'hwnd', hwnd, 'gbf_title', is_gbf_window(hwnd))
        return False
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    try:
        time.sleep(rnd(0.03, 0.08))
    finally:
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(rnd(0.02, 0.06))
    return True

def press_f5(hwnd):
    desk = _desk.get()
    if desk is not None:
        return desk.keys(hwnd, 0x74)
    if not is_window(hwnd):
        raise WindowLost('press_f5: hwnd %r 已失效' % (hwnd,))
    if not ensure_fg(hwnd):
        log('！foreground 不是 GBF -> 不送 F5')
        return False
    time.sleep(rnd(0.02, 0.15))
    if not input_allowed(hwnd):
        log('！foreground／GBF 標籤頁中途變了 -> 不送 F5')
        return False
    if random.random() < 0.15:                   # 15% 改用 Ctrl+R 重整
        user32.keybd_event(0x11, 0, 0, 0)
        user32.keybd_event(0x52, 0, 0, 0)
        time.sleep(rnd(0.03, 0.08))
        user32.keybd_event(0x52, 0, 2, 0)
        user32.keybd_event(0x11, 0, 2, 0)
    else:
        user32.keybd_event(0x74, 0, 0, 0)
        time.sleep(rnd(0.03, 0.08))
        user32.keybd_event(0x74, 0, 2, 0)
    time.sleep(rnd(0.01, 0.04))
    return True

def ctrl_home(hwnd):
    desk = _desk.get()
    if desk is not None:
        return desk.keys(hwnd, 0x11, 0x24)
    if not is_window(hwnd):
        raise WindowLost('ctrl_home: hwnd %r 已失效' % (hwnd,))
    if not ensure_fg(hwnd):
        log('！foreground 不是 GBF -> 不送 Ctrl+Home')
        return False
    if not input_allowed(hwnd):
        return False
    user32.keybd_event(0x11, 0, 0, 0)
    user32.keybd_event(0x24, 0, 0, 0)
    user32.keybd_event(0x24, 0, 2, 0)
    user32.keybd_event(0x11, 0, 2, 0)
    return True

def ensure_fg(hwnd):
    desk = _desk.get()
    if desk is not None:
        return desk.check(hwnd)
    if not is_window(hwnd) or not is_gbf_window(hwnd):
        return False
    if user32.GetForegroundWindow() == hwnd:
        return True
    # 先試溫和的 SetForegroundWindow；不行才用最小化／還原 fallback，減少多餘視窗動作
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.25)
    if user32.GetForegroundWindow() == hwnd:
        return True
    user32.ShowWindow(hwnd, 6)
    time.sleep(0.25)
    user32.ShowWindow(hwnd, 9)
    time.sleep(0.35)
    if user32.GetForegroundWindow() != hwnd:
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.25)
    return user32.GetForegroundWindow() == hwnd

def read_text(hwnd=None):
    desk = _desk.get()
    if desk is not None:
        return desk.read(hwnd)
    if hwnd and not is_window(hwnd):
        raise WindowLost('read_text: hwnd %r 已失效' % (hwnd,))
    # 先刪除舊 TMP：PowerShell 失敗時不可以讀取上一次殘留的文字
    try:
        os.remove(TMP)
    except FileNotFoundError:
        pass
    args = ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', UIA,
            '-Action', 'text']
    if hwnd: args += ['-Hwnd', str(hwnd)]
    r = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if r.returncode != 0:
        log('read_text failed rc', r.returncode)
        return ''
    txt = (r.stdout or b'').decode('utf-8-sig')
    if captcha_present(txt):
        raise CaptchaDetected('Access Verification')
    return txt


def checked_text(hwnd):
    try:
        txt = read_text(hwnd)
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise ManualCheck('讀取頁面失敗') from exc
    if not txt.strip() or re.search(
            r'captcha|verification|authentication|security check|認証|画像の文字|不正な|验证码|驗證碼',
            txt, re.I):
        raise ManualCheck('頁面空白或需要驗證')
    return txt


def read_layout(hwnd):
    """取每個倒數時間的 UIA screen-y；HP 條是 countdown Top - CFG['hp_bar_offset'] 上方。"""
    try:
        os.remove(LAYOUT)
    except FileNotFoundError:
        pass
    args = ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', UIA,
            '-Action', 'layout', '-OutFile', LAYOUT]
    if hwnd: args += ['-Hwnd', str(hwnd)]
    try:
        r = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
    except Exception as e:
        log('read_layout ERR', repr(e)); return []
    if r.returncode != 0:
        err = (r.stderr or b'').decode('utf-8', 'replace').strip()
        log('read_layout failed rc', r.returncode, err[-200:]); return []
    try:
        with open(LAYOUT, 'r', encoding='utf-8', errors='ignore') as f:
            raw = f.read()
    except FileNotFoundError:
        return []
    return parse_layout(raw)


def parse_layout(raw):
    rows = []
    for line in raw.splitlines():
        parts = line.split('\t')
        if len(parts) != 2: continue
        try:
            rows.append((int(parts[0]), parts[1].strip()))
        except ValueError:
            pass
    rows.sort()
    return rows

def parse_cards(txt):
    # 每個 シエテＨＬ 出現位置 = 榜上第 i 張卡；解析失敗也要保留格子，否則之後的卡會配錯血條
    out = []
    for p in txt.split(CFG['raid'])[1:]:
        m = re.search(r'(\d)/6[\s\S]*?(\d{2}:\d{2}:\d{2})[\s\S]*?([^\n\r]+?)からの救援依頼', p)
        if m:
            name = m.group(3).replace('\ufffc', '').strip()
            out.append({'count': int(m.group(1)), 'time': m.group(2), 'name': name})
        else:
            out.append(None)
    return out


def hp_bands(img):
    """回傳所有類似 HP 條的 (center_y, hp%)，不做 slot 對位；由 layout 提供每一行位置。"""
    arr = np.asarray(img.convert('RGB'))
    xa = arr[:, 232:352, :].astype(np.int32)
    r, g, b = xa[:, :, 0], xa[:, :, 1], xa[:, :, 2]
    R = (r > 110) & ((r - g) > 30)
    D = (r + g + b) < 260
    rc = R.sum(1); dc = D.sum(1)
    ok = (rc + dc > 60) & (rc > 1) & (rc < 129) & (dc > 5)
    ys = np.where(ok)[0]
    ys = ys[(ys >= 80) & (ys < arr.shape[0])]
    bands = []; cur = []
    for y in ys:
        if cur and y - cur[-1] > 3:
            bands.append(cur); cur = []
        cur.append(int(y))
    if cur: bands.append(cur)
    bands = [bb for bb in bands if len(bb) >= 3]
    out = []
    for bb in bands:
        # 只信真正 HP bar 那幾行：去除 120+120 的底色行（永遠 50%）與邊框雜訊
        pcts = sorted([round(rc[y] / (rc[y] + dc[y]) * 100, 1) for y in bb
                       if rc[y] >= 5 and rc[y] + dc[y] <= 135])
        if not pcts:
            pcts = sorted([round(rc[y] / (rc[y] + dc[y]) * 100, 1) for y in bb])
        out.append(((bb[0] + bb[-1]) // 2, float(pcts[len(pcts) // 2])))
    return out


def turn_sim(img):
    c = np.asarray(img.crop((150, 118, 235, 150)).convert('L'), dtype=float).ravel()
    a = (c - c.mean()) / (c.std() + 1e-6)
    return float((a * REF_NORM).mean())

def ok_cand(v):
    return v.get('ym') is not None and policy.eligible(
        v.get('count'), v.get('hp'), 6, CFG['hp_thresholds'], proportional=False)


def do_bookmark(hwnd=None):
    desk = _desk.get()
    if desk is not None:
        return desk.button(hwnd, "bookmark")
    args = ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', UIA,
            '-Action', 'bookmark']
    if hwnd: args += ['-Hwnd', str(hwnd)]
    try:
        r = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    except Exception as e:
        log('do_bookmark ERR', repr(e))
        return False
    if r.returncode == 0 and b'BOOKMARK_INVOKED' in (r.stdout or b'').replace(b'\x00', b''):
        return True
    err = (r.stderr or b'').decode('utf-8', 'replace').strip().replace('\r', ' ').replace('\n', ' ')
    log('do_bookmark failed rc', r.returncode, err[-200:])
    return False

def return_to_list(hwnd, tries=3):
    """點擊『本』書籤返回列表，poll 到頁面特有 tab 出現才視為成功。"""
    for attempt in range(tries):
        if not input_allowed(hwnd):
            return False
        if do_bookmark(hwnd):
            deadline = time.time() + 4.0
            while time.time() < deadline:
                wait(rnd(0.2, 0.35))
                txt = checked_text(hwnd)
                if is_list_screen(txt):
                    log('bookmark returned to list (attempt %d)' % (attempt + 1))
                    return True
            log('bookmark invoked but list screen not confirmed')
        else:
            log('bookmark failed (attempt %d)' % (attempt + 1))
        wait(rnd(0.3, 0.6))
    log('！書籤返回列表失敗')
    return False

def click_name(hwnd, name):
    """用 UIA 尋找同名 Button 直接 Invoke（不靠座標，版面變了也正確）。"""
    desk = _desk.get()
    if desk is not None:
        return desk.button(hwnd, "clickname", name)
    try:
        r = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File', UIA,
                            '-Action', 'clickname', '-OutFile', name, '-Hwnd', str(hwnd)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        if r.returncode == 0 and b'CLICKED' in (r.stdout or b'').replace(b'\x00', b''):
            return True
        err = (r.stderr or b'').decode('utf-8', 'replace').strip()
        log('click_name failed', name, r.returncode, err[-200:])
        return False
    except Exception as e:
        log('click_name ERR', repr(e))
        return False


def dismiss_ended_dialog(hwnd, txt):
    """列表資料過時：點擊到已完結 raid 會彈確認框，點擊 OK 再返回外層更新。"""
    if '終了しているマルチバトル' not in txt:
        return False
    log('ended-raid dialog -> OK, 返回更新列表')
    click(hwnd, *CFG['ended_ok'])
    wait(rnd(0.4, 0.9))
    return True


def is_max3_dialog(txt):
    """「救援できるマルチバトルは最大3つまでです。」＝同時受注 3 件的上限提示。"""
    t = txt or ''
    return ('最大3つ' in t) or ('最大３つ' in t)


def dismiss_max3_dialog(hwnd, txt):
    """受注上限：點擊 OK、休息一輪，再用書籤返回列表。回 True 代表已處理，呼叫者要 continue。

    這個彈窗會遮住救援一覧，令列表文字不會再更新；一定要在讀到的第一時間處理，
    不可以等流程進行到選擇卡片之後才辨識。
    """
    if not is_max3_dialog(txt):
        return False
    desk = _desk.get()
    rest = rnd(*(desk.options.max3_rest if desk else CFG['max3_rest']))
    log('max3 dialog -> OK, rest %.0fs, bookmark 本' % rest)
    if click(hwnd, *CFG['dialog_max3_ok']) is False:
        raise ManualCheck('無法確認上限提示，停止操作')
    wait(rest)
    return_to_list(hwnd)
    return True

def build_view(txt, img, layout, win_top):
    """用 UIA 的 countdown y 對應 HP 條，不再靠固定 4 個 slot 或 enumerate 次序。"""
    cards = parse_cards(txt)
    bands = hp_bands(img)
    used = set()
    view = []
    for i, c in enumerate(cards):
        if c is None:
            continue
        match = None
        for j, (top, time_label) in enumerate(layout):
            if j not in used and time_label == c['time']:
                match = (j, top)
                break
        if match is None:
            continue
        used.add(match[0])
        expected = match[1] - CFG['hp_bar_offset'] - win_top
        best = min(bands, key=lambda b: abs(b[0] - expected), default=None)
        if best is not None and abs(best[0] - expected) <= 14:
            view.append({'i': i, 'count': c['count'], 'time': c['time'], 'name': c['name'],
                         'hp': best[1], 'ym': best[0]})
    return view

def press_page_down(hwnd):
    desk = _desk.get()
    if desk is not None:
        return desk.keys(hwnd, 0x22)
    if not is_window(hwnd):
        raise WindowLost('page_down: hwnd %r 已失效' % (hwnd,))
    if not ensure_fg(hwnd) or not input_allowed(hwnd):
        return False
    user32.keybd_event(0x22, 0, 0, 0)
    time.sleep(rnd(0.03, 0.08))
    user32.keybd_event(0x22, 0, 2, 0)
    time.sleep(rnd(0.01, 0.04))
    return True

is_priority_candidate = policy.is_priority_candidate


def find_candidate_on_list(hwnd, txt, max_scrolls=None):
    """由頂掃到底：先選擇任何 1/6 HP90+；沒有就返回第一個符合原規則的候選。"""
    if max_scrolls is None:
        max_scrolls = CFG['list_scroll_max']
    # 呼叫者已經 Ctrl+Home；刷新列表不會改 scroll，不要再重複送一次
    last_tops = None
    first_normal = None
    first_normal_step = None
    scanned_step = 0
    for step in range(max_scrolls + 1):
        scanned_step = step
        desk = _desk.get()
        if desk:
            view, layout = desk.view()
        else:
            r = get_rect(hwnd)
            img = grab_rect(r)
            win_top = r.top
            layout = read_layout(hwnd)
            if not layout:
                checked_text(hwnd)   # 如果是 CAPTCHA／非列表頁，這裡會 raise 或 log
                log('layout empty -> stop list scan')
                return None
            view = build_view(txt, img, layout, win_top)
        log('view' if step == 0 else 'view(scroll%d)' % step, log_cards(view))
        eligible = [v for v in view if ok_cand(v)]
        priority = next((v for v in eligible if is_priority_candidate(v)), None)
        if priority:
            return priority
        if first_normal is None and eligible:
            first_normal = eligible[0]
            first_normal_step = step
        tops = [top for top, _ in layout]
        if last_tops == tops:
            break
        last_tops = tops
        if step >= max_scrolls:
            break
        if not press_page_down(hwnd):
            break
        wait(rnd(0.45, 0.7))
    if first_normal is None:
        return None
    if first_normal_step != scanned_step:
        # 先前看到合格的普通候選：現在掃到底部，Ctrl+Home 再 PageDown 返回那一格
        if not ctrl_home(hwnd):
            return None
        wait(rnd(0.2, 0.35))
        for _ in range(first_normal_step):
            if not press_page_down(hwnd):
                return None
            wait(rnd(0.45, 0.7))
    return first_normal


def record_battle():
    desk = _desk.get()
    if desk is not None:
        desk.battle_completed()
    else:
        from gbf_runtime import RT
        RT.battle_completed()


def main():
    if user32 is None:
        print('Live mode requires Windows.')
        return
    from run_lock import InputLease
    try:
        with InputLease():
            from gbf_runtime import RT
            RT.session_start({'dry': '--dry' in sys.argv, 'history_mode': 'desktop-cli'})
            try:
                run()
            except KeyboardInterrupt:
                RT.request_stop("now")
                raise
            except Exception:
                RT.session_finish(phase="error")
                raise
            finally:
                if RT.running:
                    RT.session_finish()
    except ManualCheck as e:
        log('停止輸入，請人手檢查', str(e))


def run():
    desk = _desk.get()
    dry = desk is None and '--dry' in sys.argv
    hwnd = desk.io.hwnd if desk else find_hwnd()
    idle_refresh = desk.options.idle_refresh if desk else CFG['full_idle_refresh']
    if not hwnd:
        print('Chrome GBF window not found'); return
    log('window', hwnd)
    if dry:
        try:
            txt = checked_text(hwnd); img = grab(hwnd)
            win_top = get_rect(hwnd).top
            layout = read_layout(hwnd)
            log('textlen', len(txt)); log('view', log_cards(build_view(txt, img, layout, win_top)))
            log('turn_sim', round(turn_sim(img), 3))   # TURN1 畫面上應該接近 1.0
        except CaptchaDetected:
            handle_captcha_stop(hwnd)
        return
    fg_fails = 0
    non_list_streak = 0
    while True:
        try:
            if desk:
                desk.check(hwnd)
            elif not is_window(hwnd):
                new = find_hwnd()
                if not new:
                    log('！GBF 視窗不見了 -> 等 Chrome 重開')
                    wait(1.0); continue
                log('window re-bound', hwnd, '->', new)
                hwnd = new; fg_fails = 0
            if not desk and not is_gbf_window(hwnd):
                # Do not read unrelated tabs after a user switches away.
                if 'granblue fantasy' in window_title(hwnd).lower():
                    checked_text(hwnd)
                log('！現在 Chrome 是其他標籤頁 -> 暫停，等切回 GBF')
                wait(rnd(0.5, 1.5)); continue
            if not ensure_fg(hwnd):
                fg_fails += 1
                log('！GBF 不是 foreground -> 不送任何輸入，等一等', fg_fails)
                if fg_fails >= 3:                 # 連續搶不到焦點：試著重新尋找視窗
                    new = find_hwnd()
                    if new and new != hwnd:
                        log('window re-bound', hwnd, '->', new)
                        hwnd = new
                    fg_fails = 0
                wait(rnd(0.5, 2.0)); continue
            fg_fails = 0
            # 先檢查對話框，避免在被遮擋的列表上送出 Ctrl+Home。
            txt = checked_text(hwnd)
            if dismiss_max3_dialog(hwnd, txt) or dismiss_ended_dialog(hwnd, txt):
                non_list_streak = 0
                continue
            if not is_list_screen(txt):
                if not any(mark in txt for mark in ('マイページ', 'My Page', 'QUEST RESULT', '救援依頼一覧へ')):
                    raise ManualCheck('無法確認救援列表')
                non_list_streak += 1
                log('not list screen; wait', non_list_streak)
                if non_list_streak >= 3:
                    return_to_list(hwnd)
                    non_list_streak = 0
                wait(rnd(0.5, 2.0)); continue
            non_list_streak = 0
            if not ctrl_home(hwnd):
                wait(rnd(0.3, 1.0)); continue
            wait(rnd(0.1, 0.5))
            txt = checked_text(hwnd)
            if dismiss_max3_dialog(hwnd, txt) or dismiss_ended_dialog(hwnd, txt):
                continue
            if not is_list_screen(txt):
                continue
            if CFG['raid'] not in txt:
                # 更新ボタンだけ押しても設定3（ダーク等）のまま。設定4（シエテＨＬ）に切替える
                log('list is not on 設定4 -> click 設定4')
                if not click(hwnd, *CFG['preset4']):
                    wait(rnd(0.3, 0.8)); continue
                wait(rnd(1.0, 2.0))
                txt = checked_text(hwnd)
                if dismiss_max3_dialog(hwnd, txt) or dismiss_ended_dialog(hwnd, txt):
                    continue
                if not is_list_screen(txt) or CFG['raid'] not in txt:
                    log('still not シエテＨＬ list -> retry')
                    wait(rnd(0.3, 0.8)); continue
            old_txt = txt
            click(hwnd, *CFG['list_refresh'])
            # 固定 sleep 不足：列表 DOM 未更新就會取用舊卡去點擊（實測會彈「終了している」）
            refreshed = False
            dismissed = False
            deadline = time.time() + 6.0
            while time.time() < deadline:
                wait(rnd(0.3, 0.55))
                txt = checked_text(hwnd)
                if dismiss_ended_dialog(hwnd, txt):
                    dismissed = True
                    break
                if is_max3_dialog(txt):          # 彈窗遮住列表：不會再刷新，立即處理
                    dismiss_max3_dialog(hwnd, txt)
                    dismissed = True
                    break
                if not is_list_screen(txt) or CFG['raid'] not in txt:
                    break
                if txt != old_txt:
                    refreshed = True
                    break
            if dismissed:
                continue
            if not refreshed:
                log('list not refreshed within 6s -> retry')
                wait(rnd(0.3, 0.8)); continue
            wait(rnd(0.35, 0.65))
            cand = find_candidate_on_list(hwnd, txt)
            if not cand:
                continue
            if desk:
                cand = desk.recheck(cand)
            log('CANDIDATE', log_cards([cand]))
            if not click(hwnd, CFG['candidate_hp_x'], cand['ym']):
                wait(rnd(0.3, 0.8)); continue
            wait(rnd(1.0, 2.0))
            txt = checked_text(hwnd)
            if dismiss_ended_dialog(hwnd, txt):
                continue
            if dismiss_max3_dialog(hwnd, txt):
                continue
            if 'サポーター' not in txt:
                if '参戦人数' in txt and '上限' in txt:
                    log('limit dialog (after candidate) -> OK')
                    click(hwnd, *CFG['dialog_limit_ok']); wait(rnd(0.5, 1.5)); continue
                wait(rnd(0.5, 1.5)); txt = checked_text(hwnd)
                if dismiss_ended_dialog(hwnd, txt):
                    continue
                if dismiss_max3_dialog(hwnd, txt):
                    continue
                if 'サポーター' not in txt:
                    log('party screen not reached -> retry'); continue
            # サポーター画面 OK →（有時候）「パーティ編成変更」確認 → 戰鬥
            # 實測 loading 中太早點擊會被吃掉：還看到サポーター畫面就再點擊
            for _ in range(5):
                if 'パーティ編成変更' in txt:
                    if desk:
                        raise ManualCheck('遊戲要求變更編成，請手動確認')
                    log('party change confirm -> OK')
                    click(hwnd, *CFG['party_change_ok'])
                elif 'サポーター' in txt:
                    click(hwnd, *CFG['party_confirm'])
                else:
                    break
                wait(rnd(1.0, 2.0))
                txt = checked_text(hwnd)
                if dismiss_ended_dialog(hwnd, txt):
                    break
                if is_max3_dialog(txt):
                    break
            if '終了しているマルチバトル' in txt or dismiss_max3_dialog(hwnd, txt):
                continue
            if ('サポーター' in txt) or ('パーティ編成変更' in txt):
                log('party flow stuck -> bookmark 本返回列表')
                return_to_list(hwnd); continue
            if '参戦人数' in txt and '上限' in txt:
                log('limit dialog -> dismiss'); click(hwnd, *CFG['dialog_limit_dismiss']); wait(rnd(0.3, 1.2)); continue
            reached = False
            for j in range(40):
                wait(rnd(0.4, 1.0))
                img = grab(hwnd)
                if turn_sim(img) >= CFG['turn_ready_sim']:
                    reached = True; break
            if not reached:
                log('battle screen not reached in 40s -> continue'); continue
            log('TURN1 screen reached after', j + 1, 's')
            refresh_rule = BattleRefresh()
            if refresh_rule.entered():
                log('全局規則 · 入場 30% 機率刷新一次')
                press_f5(hwnd)
            done = False
            counted = False
            unknown_streak = 0
            for k in range(200):
                # 等 reload 完成：sim >= 0.85（1.0=TURN1, 0.915=TURN2），最多約 6 秒
                sim = -1.0
                for _ in range(20):
                    wait(rnd(0.2, 0.4))
                    img = grab(hwnd)
                    sim = turn_sim(img)
                    if sim >= CFG['turn_changed_sim']:
                        break
                log('cycle', k, 'sim', round(sim, 3))
                if sim < CFG['turn_changed_sim']:
                    # 不是 TURN 畫面：可能是勝利結算彈窗，或者正在重載
                    txt = checked_text(hwnd)
                    if dismiss_ended_dialog(hwnd, txt):
                        unknown_streak = 0; continue
                    if dismiss_max3_dialog(hwnd, txt):
                        done = True; break
                    if 'バトルに勝利' in txt:
                        if not counted:
                            record_battle()
                            counted = True
                        log('victory dialog -> OK'); click(hwnd, *CFG['victory_ok']); wait(rnd(2.0, 3.0)); unknown_streak = 0; continue
                    if '獲得経験値' in txt:
                        log('exp dialog -> OK'); click(hwnd, *CFG['exp_ok']); wait(rnd(2.0, 3.0)); unknown_streak = 0; continue
                    if 'ミッション達成' in txt:
                        log('mission dialog -> 閉じる'); click(hwnd, *CFG['mission_close']); wait(rnd(2.0, 3.0)); unknown_streak = 0; continue
                    if ('救援依頼一覧へ' in txt) or ('QUEST RESULT' in txt):
                        if not counted:
                            record_battle()
                            counted = True
                        log('quest result -> 救援依頼一覧へ (UIA click)')
                        if not input_allowed(hwnd):
                            return
                        click_name(hwnd, '救援依頼一覧へ')
                        wait(rnd(2.0, 3.0)); unknown_streak = 0; continue
                    if 'トレジャーアビリティ' in txt:
                        log('treasure dialog -> 閉じる'); click(hwnd, *CFG['treasure_close']); wait(rnd(2.0, 3.0)); unknown_streak = 0; continue
                    if is_list_screen(txt):
                        log('back on list screen -> restart loop')
                        done = True; break
                    unknown_streak += 1
                    log('unknown screen', unknown_streak)
                    if unknown_streak >= CFG['unknown_screen_limit']:
                        log('！連續', unknown_streak, '次 unknown screen -> 停止，不再送輸入，請人手處理')
                        return
                    wait(rnd(0.5, 1.5))
                    continue
                unknown_streak = 0
                if refresh_rule.due():
                    log('全局規則 · TURN 1 FULL 後 10–15 秒刷新一次')
                    press_f5(hwnd)
                    continue
                if refresh_rule.pending:
                    continue
                if sim < CFG['turn_ready_sim']:
                    if not counted:
                        record_battle()
                        counted = True
                    log('TURN changed -> bookmark 本')
                    return_to_list(hwnd)
                    done = True; break
                if k == 0:
                    # 入場 boss 動畫後第一次 reload：FULL 按鈕還未載入好，之前太早點擊會點不到
                    wait(rnd(*CFG['first_full_wait']))
                else:
                    wait(rnd(0.7, 1.8))            # reload 後等 UI 穩定再點擊 FULL
                if random.random() < 0.04:                # 偶然猶豫
                    d = rnd(0.3, 1.5); log('hesitate %.1fs' % d); wait(d)
                full_clicked = click(hwnd, *CFG['full_attack'])
                if not full_clicked:
                    log('FULL 點不到 -> 等 %.1fs 後 F5 再試' % idle_refresh)
                else:
                    delay = refresh_rule.full_started(1)
                    if delay is not None:
                        log('全局規則 · FULL 後 %.1f 秒刷新一次' % delay)
                if refresh_rule.pending:
                    continue
                # 每個技能／進場後都可能停住：等 5 秒仍然沒有轉回合，就 F5 一次，
                # 下一輪會自動再點擊 FULL（包括入場 boss 動畫後第一次 FULL 點擊失敗的情況）。
                wait_until = time.time() + idle_refresh
                changed = False
                while time.time() < wait_until:
                    wait(rnd(0.4, 0.7))
                    img = grab(hwnd)
                    if turn_sim(img) < CFG['turn_ready_sim']:
                        changed = True
                        break
                if not changed:
                    log('FULL 後 %.1fs 沒有動靜 -> F5 刷新再試' % idle_refresh)
                    press_f5(hwnd)
            if not done:
                log('turn change not detected -> restart outer loop')
        except ManualCheck:
            raise
        except KeyboardInterrupt:
            print('STOP'); break
        except CaptchaDetected:
            handle_captcha_stop(hwnd)
            return
        except WindowLost as e:
            if desk:
                raise
            log('！Chrome 視窗 handle 失效 -> 重新尋找視窗', repr(e))
            wait(rnd(0.3, 1.0))
            hwnd = find_hwnd()
        except Exception as e:
            if desk:
                raise
            log('ERR', repr(e)); wait(rnd(0.5, 2.0))

if __name__ == '__main__':
    try:
        main()
    except RuntimeError as exc:
        from run_lock import InputBusy
        if not isinstance(exc, InputBusy):
            raise
        print(exc)
        raise SystemExit(1)
