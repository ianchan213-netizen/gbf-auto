# -*- coding: utf-8 -*-
"""GBF 控制台 —— 執行期狀態匯流排（核心與 UI 之間的唯一橋樑）。

刻意**不 import numpy / PIL / cdp**：這樣它可以單獨測試，也可以在還沒連上
Chrome 時就能供桌面版及命令列匯入。

它負責三件事：

1. **日誌匯流**：ring buffer＋ 檔案寫入（單一檔案句柄、
   大小到上限就輪替）。舊版的 `log()` 每寫一行就 open/close 一次檔案，而且
   檔案會無限長大。
2. **執行期狀態**：目前階段、統計數字、停止／暫停旗標。UI 只讀這裡。
3. **可中斷的等待**：`sleep_i()` 與 `check_stop()`。舊版的
   `time.sleep(175~200)`（最大3つ休息）與 90 秒的戰鬥等待完全無法從另一個
   執行緒叫停 —— UI 的「立即停止」就是靠這個才做得到。
"""

import atexit
import math
import os
import threading
import time
import sqlite3
import uuid
from contextlib import contextmanager
from collections import deque
from run_history import RunHistory

# ===================== 常數 =====================

LOG_CAPACITY = 2000            # ring buffer 筆數（記憶體裡保留這麼多）
LOG_MAX_BYTES = 5 * 1024 * 1024   # 日誌檔超過這麼大就輪替
LOG_BACKUPS = 2                # 保留幾個 .1 / .2 備份

LEVELS = ('info', 'warn', 'error')

# 階段代碼 -> 顯示文字。前端拿到未知的 code 也會自己 fallback，不會爆掉。
PHASES = {
    'idle': '閒置',
    'starting': '啟動中',
    'chrome': '開啟／連線 Chrome',
    'cleanup': '開場清理未確認バトル',
    'list': '救援依頼一覧',
    'refresh': '更新列表',
    'pick': '挑選候選卡',
    'party': '編成／サポーター',
    'battle': '戰鬥中',
    'wait_ready': '等戰鬥可出招',
    'result': '結算',
    'unclaimed': '清理未確認バトル',
    'rest': '休息中',
    'one_cycle': '單次／迴圈',
    'paused': '已暫停',
    'needs_login': '需要手動登入',
    'stopping': '停止中',
    'stopped': '已停止',
    'error': '異常結束',
}


class StopRequested(Exception):
    """使用者要求「立即停止」：目前的等待要馬上放棄並往上拋。"""


def _infer_level(text):
    """從舊版 `log()` 的習慣推斷級別：'！！' = error、'！' = warn。

    gbf_cdp.py 的呼叫端一行都不用改，日誌就會自動分級。
    """
    t = text or ''
    if t.startswith('！！') or 'ERR ' in t or 'Traceback' in t:
        return 'error'
    if t.startswith('！') or '！' in t[:2]:
        return 'warn'
    return 'info'


class Runtime(object):
    """單一實例（模組底的 RT）。所有公開方法都自行上鎖。"""

    def __init__(self, *, history=None, now=None):
        self._lock = threading.RLock()
        self._file_lock = threading.Lock()
        self._stop_now_event = threading.Event()

        # ---- 日誌 ----
        self._log = deque(maxlen=LOG_CAPACITY)
        self._seq = 0
        self._oldest_seq = 0
        self._file = None
        self._file_path = None
        self._file_bytes = 0
        self._file_lines = 0
        self._dropped = 0

        # ---- 狀態 ----
        self.phase = 'idle'
        self.phase_since = time.time()
        self.running = False
        self.paused = False
        self.stop_source = None
        self.stop_mode = None          # None | 'safe' | 'now'
        self.started_at = None
        self.finished_at = None
        self.reason = None
        self.options = {}
        self._stats = self._default_stats()
        self._history = history
        self._now = now or time.monotonic
        self._history_id = None
        self._history_details = None
        self._history_last = self._now()
        self._history_saved = self._history_last
        self._history_battles = 0
        self._history_seconds = 0.0
        self._history_stop = threading.Event()
        self._history_thread = None
        self._history_pending = {}
        self._gold_total = 0
        self._gold_pending = {}
        if history is not None:
            try:
                total, seconds = history.totals()
                self._stats.update(total_battles=total, total_run_seconds=seconds)
                self._gold_total, _ = history.gold_bricks()
            except (OSError, sqlite3.Error):
                self._stats['history_error'] = '累計記錄讀取失敗，請檢查本機記錄檔'
        self.stop_record = None
        self.chrome = {'port': None, 'profile': None, 'connected': False,
                       'url': '', 'title': ''}
        self.config_rev = 0
        self.config_dirty = False
        self.config_path = None
        self.server_started_at = time.time()
        self.version = '1.0'

    # ------------------------------------------------------------------
    # 日誌
    # ------------------------------------------------------------------
    @staticmethod
    def _default_stats():
        return {
            'battles_done': 0,
            'total_battles': 0,
            'total_run_seconds': 0.0,
            'history_error': None,
            'max_battles': 0,
            'turn': None,
            'candidate': None,
            'active_target': None,
            'active_action': None,
            'wait_observation': None,
            'click_observation': None,
            'idle_observation': None,
            'cards_seen': 0,
            'no_candidate_streak': 0,
            'polls_last': 0,
            'text_reads_last': 0,
            'anim_skips_last': 0,
            'rest_remaining': None,
            'rest_total': None,
            'rest_until': None,
            'last_error': None,
            'last_action': None,
            'trail': [],
            'error_streak': 0,
            'offpage_streak': 0,
        }

    def _close_log_locked(self):
        if self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
            self._file = None

    def close_log_file(self):
        with self._lock:
            self._close_log_locked()

    def attach_log_file(self, path, max_bytes=LOG_MAX_BYTES, backups=LOG_BACKUPS):
        """掛上日誌檔（保持單一句柄，超過上限就輪替）。"""
        with self._lock:
            self._close_log_locked()
            self._file_path = path
            self._max_bytes = max_bytes
            self._backups = backups
            try:
                self._rotate_if_needed_locked(force=False)
                self._file = open(path, 'a', encoding='utf-8')
                self._file_bytes = os.path.getsize(path) if os.path.exists(path) else 0
                # 行數只在掛載時算一次（之後每寫一行 +1）；不可以每個 snapshot
                # 都重掃檔案 —— 那會每秒讀好幾 MB。
                self._file_lines = self._count_lines(path)
            except Exception:
                self._file = None

    def _rotate_if_needed_locked(self, force=False):
        path = self._file_path
        if not path:
            return
        try:
            size = os.path.getsize(path)
        except Exception:
            return
        if not force and size < self._max_bytes:
            return
        try:
            oldest = '%s.%d' % (path, self._backups)
            if os.path.exists(oldest):
                os.remove(oldest)
            for i in range(self._backups - 1, 0, -1):
                src, dst = '%s.%d' % (path, i), '%s.%d' % (path, i + 1)
                if os.path.exists(src):
                    os.replace(src, dst)
            if os.path.exists(path):
                os.replace(path, '%s.1' % path)
        except Exception:
            pass

    def _write_file_locked(self, line):
        if self._file is None:
            return
        try:
            self._file.write(line + '\n')
            self._file.flush()
            self._file_bytes += len(line) + 1
            self._file_lines += 1
            if self._file_bytes >= self._max_bytes:
                try:
                    self._file.close()
                except Exception:
                    pass
                self._file = None
                self._rotate_if_needed_locked(force=True)
                self._file = open(self._file_path, 'a', encoding='utf-8')
                self._file_bytes = 0
                self._file_lines = 0
        except Exception:
            self._file = None

    def emit(self, text, level=None, ts=None):
        """寫一筆日誌：ring buffer + 檔案。

        回傳寫入的 entry（含 seq）。
        """
        text = '' if text is None else str(text)
        stamp = ts or time.strftime('%H:%M:%S')
        level = level or _infer_level(text)
        with self._lock:
            self._seq += 1
            entry = {
                'seq': self._seq,
                'ts': stamp,
                'date': time.strftime('%Y-%m-%d'),
                'level': level,
                'text': text,
            }
            if len(self._log) == self._log.maxlen:
                self._dropped += 1
            self._log.append(entry)
            self._oldest_seq = self._log[0]['seq'] if self._log else 0
            self._write_file_locked('%s %s' % (stamp, text))
        return entry

    def log_entries(self, since=0, limit=500, query=None, level=None):
        """取 ring buffer 裡 seq > since 的日誌。"""
        limit = max(1, min(int(limit or 500), 2000))
        with self._lock:
            oldest = self._oldest_seq
            reset = bool(since and oldest and since < oldest - 1)
            base = list(self._log) if reset else \
                [e for e in self._log if e['seq'] > since]
            counts = {'info': 0, 'warn': 0, 'error': 0}
            for e in self._log:
                counts[e['level']] = counts.get(e['level'], 0) + 1
            total = max(0, self._seq - since)
            dropped_by_limit = len(base) > limit
            base = base[-limit:]
            return {
                'entries': base,
                'next': base[-1]['seq'] if base else since,
                'reset': reset,
                'truncated': dropped_by_limit or total > len(base),
                'levels': counts,
                'buffer_size': self._log.maxlen,
            }

    def filter_entries(self, entries, query=None, level=None):
        """在已取出的 entries 上做搜尋／級別過濾。"""
        q = (query or '').strip().casefold()
        want = (level or '').strip()
        out = []
        for e in entries:
            if want and want != 'all':
                if want == 'warn' and e['level'] not in ('warn', 'error'):
                    continue
                if want in ('info', 'error') and e['level'] != want:
                    continue
            if q and q not in (e['text'] or '').casefold():
                continue
            out.append(e)
        return out

    def log_file_info(self):
        with self._lock:
            return {'file': self._file_path, 'file_size': self._file_bytes,
                    'file_lines': self._file_lines}

    @staticmethod
    def _count_lines(path):
        """掛載日誌檔時算一次行數（檔案受輪替上限約束，不會太大）。"""
        if not path or not os.path.exists(path):
            return 0
        try:
            n = 0
            with open(path, 'rb') as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    n += chunk.count(b'\n')
            return n
        except Exception:
            return 0

    # ------------------------------------------------------------------
    # 狀態
    # ------------------------------------------------------------------
    def set_phase(self, phase, label=None):
        with self._lock:
            if phase != self.phase:
                self.phase = phase
                self.phase_since = time.time()
            if label:
                PHASES[phase] = label

    def set_running(self, value, reason=None):
        with self._lock:
            self._checkpoint_history(force=True)
            self.running = bool(value)
            if self.running:
                self.finished_at = None
                self.reason = None
            else:
                self.finished_at = time.time()
                if reason is not None:
                    self.reason = reason

    def session_start(self, options):
        with self._lock:
            self._checkpoint_history(force=True)
            totals = {k: self._stats[k] for k in
                      ('total_battles', 'total_run_seconds', 'history_error')}
            self.started_at = time.time()
            self.finished_at = None
            self.reason = None
            self.stop_source = None
            self.stop_mode = None
            self._stop_now_event.clear()
            self.paused = False
            self.options = dict(options or {})
            self._stats = self._default_stats()
            self._stats.update(totals)
            self._history_id = uuid.uuid4().hex
            self._history_details = (self.started_at, self.options.get('history_mode'), None)
            self._history_battles = 0
            self._history_seconds = 0.0
            self._history_last = self._now()
            self._stats['max_battles'] = int((options or {}).get('max_battles') or 0)
            self.running = True
            self.stop_record = None
            self.set_phase('starting')
            self._checkpoint_history(force=True)
            if self._history is not None and self._history_thread is None:
                self._history_thread = threading.Thread(target=self._history_loop, daemon=True)
                self._history_thread.start()

    def session_finish(self, reason=None, phase='stopped'):
        with self._lock:
            if self.running and self._history_details is not None:
                limit = self._stats['max_battles']
                if phase in ('error', 'needs_login'):
                    outcome = 'error'
                elif self.stop_requested:
                    outcome = 'manual'
                elif limit and self._history_battles >= limit:
                    outcome = 'limit'
                else:
                    outcome = 'completed'
                self._history_details = (*self._history_details[:2], outcome)
                self._checkpoint_history(force=True)
                self._history_id = None
            self.running = False
            self.finished_at = time.time()
            self.reason = reason
            self.stop_source = None
            self.stop_mode = None
            self._stop_now_event.clear()
            self.paused = False
            self.phase = phase
            self.phase_since = time.time()

    def request_stop(self, mode='safe', *, source='manual'):
        mode = 'now' if str(mode).lower() in ('now', 'force', 'immediate') else 'safe'
        with self._lock:
            # 「立即」可以覆蓋「安全」，反過來不行
            if self.stop_mode == 'now' or self.stop_mode == mode:
                return self.stop_mode
            self.stop_source = source
            self.stop_mode = mode
            if mode == 'now':
                self._stop_now_event.set()
        return mode

    def clear_stop(self):
        with self._lock:
            self.stop_source = None
            self.stop_mode = None
            self._stop_now_event.clear()

    @property
    def stop_requested(self):
        return self.stop_mode is not None

    @property
    def stop_event(self):
        """可供阻塞等待使用的立即停止事件。"""
        return self._stop_now_event

    def set_paused(self, value):
        with self._lock:
            self._checkpoint_history(force=True)
            self.paused = bool(value)
            if self.paused and self.running and self.phase not in ('stopping', 'stopped'):
                self.phase = 'paused'
                self.phase_since = time.time()
        return self.paused

    def set_options(self, options):
        with self._lock:
            self._checkpoint_history(force=True)
            self.options = dict(options or {})

    def stats(self, **kw):
        with self._lock:
            count = kw.get('battles_done')
            increased = False
            if (self.running and self._records_history()
                    and type(count) is int and count > self._history_battles):
                self._stats['total_battles'] += count - self._history_battles
                self._history_battles = count
                increased = True
            for key, value in kw.items():
                self._stats[key] = value
            self._checkpoint_history(force=increased)

    def battle_completed(self):
        """Foreground runners report one confirmed encounter at their boundary."""
        with self._lock:
            self.stats(battles_done=self._stats['battles_done'] + 1)

    def _records_history(self):
        return self.options.get('record_history', True) and not self.options.get('dry')

    def record_gold_bricks(self, raid_id, quantity):
        if self._history is None or not isinstance(raid_id, str) or not raid_id.isascii() or (
            not raid_id.isdecimal() or type(quantity) is not int or quantity <= 0
        ):
            return False
        with self._lock:
            saved_quantity, seen = self._gold_pending.get(raid_id, (0, time.time()))
            self._gold_pending[raid_id] = (max(quantity, saved_quantity), seen)
            return self._checkpoint_gold()

    def gold_total(self):
        with self._lock:
            return self._gold_total

    def recent_gold_bricks(self, limit=30):
        with self._lock:
            return self._history.gold_bricks(limit) if self._history else (0, [])

    def _checkpoint_gold(self):
        if not self._gold_pending:
            return True
        try:
            self._gold_total = self._history.record_gold_bricks(
                (raid, quantity, seen) for raid, (quantity, seen) in self._gold_pending.items()
            )
        except (OSError, sqlite3.Error):
            return False
        self._gold_pending.clear()
        return True

    def _checkpoint_history(self, *, force=False):
        now = self._now()
        elapsed = max(0.0, now - self._history_last)
        self._history_last = now
        if (self.running and self._records_history() and not self.paused
                and self._stats.get('rest_remaining') is None):
            self._history_seconds += elapsed
            self._stats['total_run_seconds'] += elapsed
        if self._history is None:
            return
        if force:
            self._checkpoint_gold()
        if self._history_id is not None and self._records_history():
            self._history_pending[self._history_id] = (
                self._history_battles, self._history_seconds, self._history_details)
        if (not self._history_pending
                or (not force and now - self._history_saved < 10)):
            return
        try:
            for run_id, (battles, elapsed, details) in list(self._history_pending.items()):
                total, seconds = self._history.checkpoint(run_id, battles, elapsed, details)
                del self._history_pending[run_id]
            self._stats.update(total_battles=total, total_run_seconds=seconds, history_error=None)
            self._history_saved = now
        except (OSError, sqlite3.Error):
            self._stats['history_error'] = '累計記錄尚未保存，請檢查磁碟或記錄檔權限'

    def _history_loop(self):
        while not self._history_stop.wait(10):
            with self._lock:
                if self.running:
                    self._checkpoint_history(force=True)

    def recent_runs(self):
        with self._lock:
            if self._history is None:
                return [], None
            return self._history.recent(), self._history_id if self.running else None

    def close_history(self):
        self._history_stop.set()
        with self._lock:
            self._checkpoint_history(force=True)

    def stats_get(self, key, default=None):
        with self._lock:
            return self._stats.get(key, default)

    @contextmanager
    def observe_wait(self, seconds):
        """Expose the actual requested wait without changing its duration."""
        if not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0.05:
            yield
            return
        with self._lock:
            if self.running:
                record = {'seconds': float(seconds), 'started': time.monotonic(), 'status': 'waiting'}
                self._stats['wait_observation'] = record
            else:
                record = None
        try:
            yield
        finally:
            if record is not None:
                with self._lock:
                    if self._stats.get('wait_observation') is record:
                        self._stats['wait_observation'] = {
                            **record, 'status': 'ended',
                            'elapsed': max(0.0, time.monotonic() - record['started']),
                        }

    def observe_click(self, dx, dy, radius):
        with self._lock:
            if self.running:
                self._stats['click_observation'] = {
                    'dx': dx, 'dy': dy, 'radius': radius, 'time': time.time(),
                }

    def note_action(self, item):
        with self._lock:
            trail = list(self._stats.get('trail') or [])
            trail.append(item)
            self._stats['trail'] = trail[-20:]
            self._stats['last_action'] = item

    def set_error(self, text):
        with self._lock:
            self._stats['last_error'] = {'time': time.strftime('%H:%M:%S'), 'text': str(text)}

    def begin_rest(self, total, until=None):
        with self._lock:
            self._checkpoint_history(force=True)
            self._stats['rest_total'] = float(total)
            self._stats['rest_until'] = until if until is not None else time.time() + float(total)
            self._stats['rest_remaining'] = float(total)

    def tick_rest(self, remaining):
        with self._lock:
            self._stats['rest_remaining'] = None if remaining is None else float(remaining)

    def end_rest(self):
        with self._lock:
            self._checkpoint_history(force=True)
            for key in ('rest_remaining', 'rest_total', 'rest_until'):
                self._stats[key] = None

    def set_chrome(self, **kw):
        with self._lock:
            for key, value in kw.items():
                if key in self.chrome:
                    self.chrome[key] = value

    def set_stop_record(self, record):
        with self._lock:
            self.stop_record = record

    def config_changed(self, rev, path=None, dirty=False):
        with self._lock:
            self.config_rev = rev
            self.config_path = path
            self.config_dirty = dirty

    # ------------------------------------------------------------------
    # 等待
    # ------------------------------------------------------------------
    def sleep_i(self, seconds, chunk=0.25):
        """可中斷的 sleep。回傳 True = 睡滿，False = 被「立即停止」打斷。

        刻意寫成「固定分段數」而不是「跑到 deadline 為止」：

        - Event.wait 可由停止請求直接喚醒，不必等分段 sleep 結束。
        - 不會因為時鐘被凍結／被測試 mock 掉而無限打轉（分段數是算出來的，
          不是靠時間前進才收斂）。舊版的 `time.sleep(175~200)` 是完全無法
          中斷的。
        """
        try:
            seconds = float(seconds or 0)
        except (TypeError, ValueError):
            return True
        if seconds <= 0:
            return self.stop_mode != 'now'
        chunk = max(float(chunk or 0.25), 0.01)
        steps = max(1, int(math.ceil(seconds / chunk)))
        per = seconds / steps
        for _ in range(steps):
            if self._stop_now_event.is_set():
                return False
            if self._stop_now_event.wait(per):
                return False
        return not self._stop_now_event.is_set()

    def check_stop(self):
        """在等待迴圈裡呼叫：被要求立即停止就拋 StopRequested。"""
        if self._stop_now_event.is_set():
            raise StopRequested('使用者要求立即停止')

    def wait_if_paused(self, timeout=None):
        """暫停時就卡在這裡（每秒看一下有沒有恢復或停止）。回傳 True = 已恢復。"""
        if not self.paused:
            return True
        started = time.monotonic()
        while self.paused:
            if self._stop_now_event.is_set():
                raise StopRequested('使用者要求立即停止')
            if timeout is not None and time.monotonic() - started > timeout:
                return False
            self._stop_now_event.wait(0.05)
        return True

    # ------------------------------------------------------------------
    # 快照
    # ------------------------------------------------------------------
    def snapshot(self):
        now = time.time()
        with self._lock:
            self._checkpoint_history()
            phase = self.phase
            if self.paused and self.running and phase not in ('stopping', 'stopped'):
                phase = 'paused'
            interval = now - self.phase_since
            session = {
                'running': self.running,
                'paused': self.paused,
                'phase': phase,
                'phase_label': PHASES.get(phase, phase),
                'phase_since': self.phase_since,
                'phase_seconds': round(interval, 1),
                'started_at': self.started_at,
                'finished_at': self.finished_at,
                'stop_requested': self.stop_mode is not None,
                'stop_mode': self.stop_mode,
                'reason': self.reason,
            }
            stats = dict(self._stats)
            stats['trail'] = list(stats.get('trail') or [])
            log_info = self.log_file_info()
            snapshot = {
                'ok': True,
                'now': now,
                'server': {
                    'version': self.version,
                    'started_at': self.server_started_at,
                    'uptime': round(now - self.server_started_at, 1),
                },
                'session': session,
                'options': dict(self.options),
                'stats': stats,
                'stop': self.stop_record,
                'chrome': dict(self.chrome),
                'log': {
                    'seq': self._seq,
                    'count': len(self._log),
                    'buffer_size': self._log.maxlen,
                    'file': log_info['file'],
                    'file_size': log_info['file_size'],
                    'file_lines': log_info['file_lines'],
                    'dropped': self._dropped,
                },
                'config': {
                    'rev': self.config_rev,
                    'dirty': self.config_dirty,
                    'path': self.config_path,
                },
            }
        return snapshot


RT = Runtime(history=RunHistory())
atexit.register(RT.close_log_file)
atexit.register(RT.close_history)


# ===================== 給 gbf_cdp.py 用的模組層函式 =====================
# （呼叫端只寫 `sleep_i(...)` / `check_stop()`，不必到處寫 RT.）

def sleep_i(seconds, chunk=0.25):
    with RT.observe_wait(seconds):
        return RT.sleep_i(seconds, chunk)


def check_stop():
    return RT.check_stop()


def stop_requested():
    return RT.stop_requested


def set_phase(phase, label=None):
    return RT.set_phase(phase, label)


def stats(**kw):
    return RT.stats(**kw)


def note_action(item):
    return RT.note_action(item)
