"""Chrome discovery, process management and backwards-compatible CDP imports."""

import json
import os
import random
import re
import socket
import subprocess
import time
import urllib.request

from cdp_engine import transport

# Preserve the console's public imports. Both entry points use these same types.
CDP = transport.CDP
CDPCancelled = transport.CDPCancelled
CDPError = transport.CDPError
WebSocket = transport.WebSocket
WS_GUID = transport.WS_GUID
WS_MAX_FRAME = transport.WS_MAX_FRAME
WS_MAX_MESSAGE = transport.WS_MAX_MESSAGE

DEFAULT_URL = 'https://game.granbluefantasy.jp/'
URL_MARKER = 'granbluefantasy'
TITLE_MARKERS = ('グランブルー', 'Granblue Fantasy', 'Granblue')


# ============================ Chrome discovery / launch ============================

def http_json(port, path, timeout=5.0):
    url = 'http://127.0.0.1:%d%s' % (int(port), path)
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8', 'replace'))


def port_alive(port, timeout=2.0):
    try:
        data = http_json(port, '/json/version', timeout=timeout)
        return bool(data.get('webSocketDebuggerUrl'))
    except Exception:
        return False


def list_targets(port):
    return http_json(port, '/json/list') or []


def find_gbf_target(port, url_marker=URL_MARKER, title_markers=TITLE_MARKERS):
    """選擇 GBF 的分頁。url 對不上就退而用標題對。"""
    pages = [t for t in list_targets(port) if t.get('type') == 'page']
    for t in pages:
        if url_marker and url_marker in (t.get('url') or ''):
            return t
    for t in pages:
        title = t.get('title') or ''
        if any(m in title for m in title_markers):
            return t
    return None


def free_port(low=20000, high=60000, tries=30):
    for _ in range(tries):
        port = random.randint(low, high)
        with socket.socket() as s:
            try:
                s.bind(('127.0.0.1', port))
            except OSError:
                continue
        return port
    raise RuntimeError('找不到可用 port')


def find_chrome():
    candidates = [
        os.path.expandvars(r'%ProgramFiles%\Google\Chrome\Application\chrome.exe'),
        os.path.expandvars(r'%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe'),
        os.path.expandvars(r'%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe'),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def default_profile_dir():
    return os.path.expandvars(r'%LOCALAPPDATA%\Google\Chrome\User Data')


def chrome_running():
    """有沒有 chrome.exe 在執行（用來判斷 debug flag 會不會被單一實例吸收）。"""
    try:
        out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq chrome.exe', '/NH'],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
    except Exception:
        return False
    return b'chrome.exe' in (out.stdout or b'')


# 「這個 script 自己開的」Chrome process。沿用既有 instance 的情況不會記在這裡。
_LAUNCHED = {'proc': None}


def launch_chrome(port, profile_dir=None, url=DEFAULT_URL, chrome=None, extra=(), detach=True):
    """開一個帶 debug port 的 Chrome。

    不會加 --enable-automation／--headless。加了一堆 disable-background-* 旗標，
    是要讓分頁在背景／被遮住時不會被 Chrome 節流（renderer 停了就截不到畫面）。
    回傳 Popen（呼叫者想收拾就先 terminate 它）。

    debug port 明確綁 loopback（--remote-debugging-address=127.0.0.1），
    不依賴 Chrome 的預設值；開出去的 process 會記在 _LAUNCHED，讓呼叫者可以
    用 kill_launched_chrome() 收拾「自己開的那一個」。

    detach=True：讓 Chrome 不會跟著這個 console／父 process 一起死
    （Windows 上要 CREATE_BREAKAWAY_FROM_JOB，否則父 process 結束時 job object
    會連 Chrome 一起殺；實測過：不 detach 的話 Chrome 一完成 command 就消失）。
    """
    chrome = chrome or find_chrome()
    if not chrome:
        raise RuntimeError('找不到 chrome.exe')
    profile_dir = profile_dir or default_profile_dir()
    args = [
        chrome,
        '--remote-debugging-port=%d' % port,
        '--remote-debugging-address=127.0.0.1',
        '--user-data-dir=%s' % profile_dir,
        '--no-first-run',
        '--no-default-browser-check',
        '--disable-background-timer-throttling',
        '--disable-renderer-backgrounding',
        '--disable-backgrounding-occluded-windows',
        '--disable-features=CalculateNativeWinOcclusion',
    ]
    args += list(extra)
    args.append(url)
    flags = 0
    if detach and os.name == 'nt':
        flags = 0x00000008 | 0x01000000          # DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB
    try:
        proc = subprocess.Popen(args, close_fds=True, creationflags=flags)
    except OSError:
        # job object 不准 breakaway：退回做普通 spawn
        proc = subprocess.Popen(args, close_fds=True)
    _LAUNCHED['proc'] = proc
    return proc


def release_launched_chrome():
    """Leave the process with the user. A later run must not close it."""
    _LAUNCHED['proc'] = None


def kill_launched_chrome(timeout=8.0):
    """收拾本次啟動的 Chrome；回傳 True 代表真的殺了一個 process。

    只處理「我們自己 spawn 的」那一個：
    - 如果那個 process 早就結束（例如單一實例機制把命令交棒給既有 Chrome，
      我們 spawn 的 process 會立刻退出），poll() 不是 None -> 什麼都不做，
      絕對不會誤殺你原本開著的 Chrome。
    - Windows 上用 taskkill /T 連子 process 一起收乾淨。
    """
    proc = _LAUNCHED.get('proc')
    _LAUNCHED['proc'] = None
    if proc is None:
        return False
    try:
        if proc.poll() is not None:
            return False
    except Exception:
        return False
    pid = getattr(proc, 'pid', None)
    if pid is None:
        return False
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=timeout)
        else:
            proc.terminate()
    except Exception:
        try:
            proc.kill()
        except Exception:
            return False
    try:
        proc.wait(timeout=timeout)
    except Exception:
        pass
    return True


def wait_debug_port(port, timeout=45.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if port_alive(port):
            return True
        time.sleep(0.4)
    return False


def read_active_port(profile_dir):
    """Chrome 會在 user-data-dir 寫下 `DevToolsActivePort`（第一行 = debug port）。

    用來處理「同一個 profile 已經有 Chrome 開著」的情況：這樣再開新 instance
    只會交給現有那個，新 port 永遠不會 listen，但舊那個其實已經可以使用。
    """
    path = os.path.join(profile_dir or default_profile_dir(), 'DevToolsActivePort')
    try:
        with open(path, 'r', encoding='utf-8', errors='ignore') as f:
            return int((f.readline() or '').strip())
    except Exception:
        return None


def find_debug_port_for_profile(profile_dir):
    """在執行中的 chrome.exe 命令行找有沒有哪個正在使用這個 profile 又帶 debug port。

    實測場景：關了 console 之後 Chrome 還生存著，下次再開 bat 時新 instance 只會
    交給舊那個（新 port 永遠不 listen）—— 所以一定要能找到舊 port。
    """
    if os.name != 'nt':
        return None
    try:
        out = subprocess.run(
            ['powershell', '-NoProfile', '-Command',
             "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
             "Select-Object -ExpandProperty CommandLine"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=25)
    except Exception:
        return None
    text = (out.stdout or b'').decode('utf-8', 'replace')
    target = os.path.abspath(profile_dir).replace('/', '\\').lower()
    for line in text.splitlines():
        low = line.replace('/', '\\').lower()
        if '--remote-debugging-port=' not in low or target not in low:
            continue
        match = re.search(r'--remote-debugging-port=(\d+)', line)
        if match:
            return int(match.group(1))
    return None


def find_bookmark_url(name, profile_dir=None):
    """在 Chrome 書籤檔找同名書籤的 URL（gbf-auto 用 UIA 點擊「本」，CDP 版無法點擊瀏覽器 UI）。"""
    root = profile_dir or default_profile_dir()
    if not os.path.isdir(root):
        return None
    paths = []
    for entry in sorted(os.listdir(root)):
        candidate = os.path.join(root, entry, 'Bookmarks')
        if os.path.isfile(candidate):
            paths.append(candidate)
    paths.append(os.path.join(root, 'Bookmarks'))
    for path in paths:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, 'r', encoding='utf-8', errors='ignore') as f:
                data = json.load(f)
        except Exception:
            continue
        found = _walk_bookmarks(data.get('roots') or {}, name)
        if found:
            return found
    return None


def _walk_bookmarks(node, name):
    if isinstance(node, dict):
        if node.get('type') == 'url' and (node.get('name') or '').strip() == name:
            return node.get('url')
        for child in (node.get('children') or []):
            found = _walk_bookmarks(child, name)
            if found:
                return found
        for key in ('bookmark_bar', 'other', 'synced'):
            if key in node:
                found = _walk_bookmarks(node[key], name)
                if found:
                    return found
    elif isinstance(node, list):
        for child in node:
            found = _walk_bookmarks(child, name)
            if found:
                return found
    return None
