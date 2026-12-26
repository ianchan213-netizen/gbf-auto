"""Dedicated, user-opened Chrome. No attachment to the default browser."""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from raid_vision import Unsafe

from .transport import CDP

ORIGIN = "https://game.granbluefantasy.jp"


def official(url):
    parts = urlsplit(url or "")
    return parts.scheme == "https" and parts.netloc.lower() == "game.granbluefantasy.jp"


def profile_dir():
    if os.name != "nt" or not os.getenv("LOCALAPPDATA"):
        raise Unsafe("专用 Chrome 需要 Windows 桌面")
    return Path(os.environ["LOCALAPPDATA"]) / "GBF-RaidDesk" / "Chrome"


def _json(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        if resp.status != 200:
            raise OSError("Chrome is not ready")
        return json.loads(resp.read(2_000_000))
    finally:
        conn.close()


def endpoint(profile):
    """Check both parts of Chrome's file. A stale port alone is insufficient."""
    try:
        data = (profile / "DevToolsActivePort").read_text(encoding="ascii").splitlines()
        port, path = int(data[0]), data[1]
        if not (
            0 < port <= 65535 and re.fullmatch(r"/devtools/browser/[a-zA-Z0-9-]+", path)
        ):
            return None
        info = _json(port, "/json/version")
        if info.get("webSocketDebuggerUrl") == f"ws://127.0.0.1:{port}{path}":
            return port
    except (OSError, ValueError, IndexError, AttributeError, http.client.HTTPException):
        pass
    return None


def open_browser(stop):
    profile = profile_dir()
    if endpoint(profile):
        return "专用 Chrome 已打开，选择游戏分页后可进行只读检查"
    locations = (
        Path(os.environ[key]) / "Google/Chrome/Application/chrome.exe"
        for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
        if os.getenv(key)
    )
    chrome = next((p for p in locations if p.is_file()), None)
    if not chrome:
        raise Unsafe("找不到 Google Chrome")
    profile.mkdir(parents=True, exist_ok=True)
    if stop.is_set():
        raise Unsafe("已取消打开浏览器")
    subprocess.Popen(
        [
            str(chrome),
            f"--user-data-dir={profile}",
            "--remote-debugging-port=0",
            "--remote-debugging-address=127.0.0.1",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=598,1050",
            ORIGIN + "/",
        ],
        close_fds=True,
    )
    deadline = time.monotonic() + 20
    while not stop.wait(0.25) and time.monotonic() < deadline:
        if endpoint(profile):
            return "专用 Chrome 已打开 · 请手动登录并进入救援列表。不会自动开始。"
    raise Unsafe("未确认专用 Chrome 已就绪")


def game_socket(port, targets):
    pages = [x for x in targets if x.get("type") == "page" and official(x.get("url"))]
    if len(pages) != 1:
        raise Unsafe("专用 Chrome 需要恰好一个 GBF 游戏标签页")
    page = pages[0]
    if not re.fullmatch(r"[a-zA-Z0-9-]+", page.get("id", "")):
        raise Unsafe("无法确认游戏标签页")
    expected = f"ws://127.0.0.1:{port}/devtools/page/{page['id']}"
    if page.get("webSocketDebuggerUrl") != expected:
        raise Unsafe("游戏标签页地址与专用 Chrome 不符")
    return expected


def connect(stop=None):
    """Allow the initial blank tab to finish navigating without choosing a tab."""
    if stop is None:
        stop = threading.Event()
    if stop.is_set():
        raise Unsafe("用户已停止")
    profile = profile_dir()
    port = endpoint(profile)
    if not port:
        raise Unsafe("请先点「打开专用 Chrome」，手动登录并打开游戏")
    try:
        deadline = time.monotonic() + 10
        for attempt in range(41):
            targets = _json(port, "/json/list")
            if stop.is_set():
                raise Unsafe("用户已停止")
            pages = [t for t in targets if t.get("type") == "page"]
            # Only a wholly blank startup may be retried. Validate the exact
            # origin, number of game tabs and socket before making a connection.
            if any(t.get("url") not in ("", "about:blank") for t in pages):
                return CDP(game_socket(port, targets), timeout=5)
            if attempt == 40 or time.monotonic() >= deadline:
                break
            if stop.wait(0.25):
                raise Unsafe("用户已停止")
            if endpoint(profile) != port:
                raise Unsafe("专用 Chrome 已变更，请重新检查窗口")
        raise Unsafe("专用 Chrome 仍是空白页，请打开游戏后重试")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise Unsafe("专用 Chrome 连接失败，请重新检查窗口") from exc
