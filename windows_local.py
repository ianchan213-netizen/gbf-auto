"""Foreground-only Windows I/O. No focus stealing, injection, or browser debugging."""

from __future__ import annotations

import ctypes as ct
import json
import os
import subprocess
import time
from contextlib import nullcontext
from ctypes import wintypes as wt
from pathlib import Path

import numpy as np
from PIL import ImageGrab

from cdp_engine.idle import IdleWatch
from raid_session import safe_text
from raid_vision import ROOT, Unsafe, VerificationRequired, check_heading


def uia_args(hwnd):
    if not hwnd:
        raise Unsafe("需要指定浏览器窗口")
    return [
        str(
            Path(os.environ.get("SystemRoot", "C:/Windows"))
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        ),
        "-NoProfile",
        "-NonInteractive",
        "-File",
        str(ROOT / "raid_reader.ps1"),
        "-Hwnd",
        str(int(hwnd)),
    ]


def uia(hwnd, *, siete=False, rows=False):
    try:
        result = subprocess.run(
            uia_args(hwnd) + (["-SieteRows"] if rows else []),
            check=False,
            timeout=8,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise Unsafe("无法读取 Windows UI Automation，已停止") from e
    if result.returncode:
        reason = {
            12: "找不到唯一的 Chrome 文档",
            13: "不能确认官方游戏网址",
            14: "Chrome 没有提供可读文字",
            20: "Windows UI Automation 不可用",
        }
        raise Unsafe(
            reason.get(
                result.returncode, "PowerShell 调用失败，请检查系统策略和 Chrome"
            )
            + f" ({result.returncode})"
        )
    raw = result.stdout.decode("utf-8", errors="strict")
    if rows:
        data = json.loads(raw)
        return safe_text(data["text"], siete=True), data["layout"]
    return safe_text(raw, siete=siete)


def dpi_aware():
    if os.name == "nt":
        try:
            if ct.windll.user32.SetProcessDpiAwarenessContext(ct.c_void_p(-4)):
                return
        except AttributeError:
            pass
        ct.windll.user32.SetProcessDPIAware()


class Desktop:
    def __init__(self, stopped, clock, runtime=None):
        if os.name != "nt":
            raise Unsafe("实时模式需要 Windows 桌面")
        self.stopped = stopped
        self.clock = clock
        self.runtime = runtime
        self.idle_enabled = False
        self.idle_notice = None
        self.idle = IdleWatch(observe=self._observe_idle)
        self._idle_sample = 0.0
        u = self.u = ct.windll.user32
        u.GetForegroundWindow.restype = wt.HWND
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
        u.GetWindowRect.argtypes = [wt.HWND, ct.POINTER(wt.RECT)]
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
        u.IsWindow.argtypes = [wt.HWND]
        u.WindowFromPoint.argtypes = [wt.POINT]
        u.WindowFromPoint.restype = wt.HWND
        u.GetAncestor.argtypes = [wt.HWND, wt.UINT]
        u.GetAncestor.restype = wt.HWND
        u.GetAsyncKeyState.restype = ct.c_short
        self.hwnd = u.GetForegroundWindow()
        self.pid = self.process()
        self.bounds = self.rect()
        self.check()

    def process(self):
        pid = wt.DWORD()
        if not self.hwnd or not self.u.GetWindowThreadProcessId(
            self.hwnd, ct.byref(pid)
        ):
            raise Unsafe("浏览器窗口已丢失")
        return pid.value

    def rect(self):
        r = wt.RECT()
        if not self.u.GetWindowRect(self.hwnd, ct.byref(r)):
            raise Unsafe("无法取得窗口位置")
        return r.left, r.top, r.right, r.bottom

    def check(self):
        self.clock.check()
        u = self.u
        if self.stopped() or u.GetAsyncKeyState(0x77) & 0x8000:
            raise Unsafe("用户已停止")
        if (
            not u.IsWindow(self.hwnd)
            or u.GetForegroundWindow() != self.hwnd
            or self.pid != self.process()
            or self.bounds != self.rect()
        ):
            raise Unsafe("Chrome 失焦、移动或重建，已停止")
        title = ct.create_unicode_buffer(1024)
        cls = ct.create_unicode_buffer(128)
        u.GetWindowTextW(self.hwnd, title, 1024)
        u.GetClassNameW(self.hwnd, cls, 128)
        if (
            cls.value == "Chrome_WidgetWin_1"
            and "access verification" in title.value.casefold()
        ):
            raise VerificationRequired()
        if (
            cls.value != "Chrome_WidgetWin_1"
            or "chrome" not in title.value.casefold()
            or not (
                "granblue fantasy" in title.value.casefold()
                or "グランブルー" in title.value
            )
        ):
            raise Unsafe("请将打开游戏的 Google Chrome 窗口置于前台")

    def _observe_idle(self, value):
        if self.runtime:
            self.runtime.stats(idle_observation=value)

    def _watch_idle(self):
        if not self.idle_enabled:
            return
        self.check()  # includes the scheduled-rest check
        now = time.monotonic()
        if now < self._idle_sample:
            return
        text = self.read()  # UI Automation verifies the official game URL
        self._idle_sample = time.monotonic() + 10
        if not self.idle.due({"text": text}):
            return
        self.frame()  # do not send a key over a verification dialog
        self.check()
        try:
            self.u.keybd_event(0x74, 0, 0, 0)  # F5
        finally:
            self.u.keybd_event(0x74, 0, 2, 0)
        if self.idle_notice:
            self.idle_notice("頁面靜止超過隨機 60–100 秒，自動刷新一次")

    def sleep(self, s):
        with self.runtime.observe_wait(s) if self.runtime else nullcontext():
            return self._sleep(s)

    def _sleep(self, s):
        self._watch_idle()
        deadline = time.monotonic() + s
        while True:
            self.check()
            remain = deadline - time.monotonic()
            if remain <= 0:
                return
            time.sleep(min(0.09, remain))

    def read(self, *, siete=False, rows=False):
        self.check()
        text = uia(self.hwnd, siete=siete, rows=rows)
        self.check()
        return text

    def frame(self):
        self.check()
        im = ImageGrab.grab(bbox=self.bounds, all_screens=True).convert("RGB")
        self.check()
        check_heading(im)
        self.check()
        return im

    def click(self, point, reference):
        self.check()
        x, y = point
        x0, y0, x1, y1 = self.bounds
        px, py = x + x0, y + y0
        if not (x0 + 12 <= px < x1 - 12 and y0 + 60 <= py < y1 - 12):
            raise Unsafe("目标超出可用窗口区域")
        u = self.u
        spot = wt.POINT(px, py)

        def hit():
            child = u.WindowFromPoint(spot)
            return bool(child) and u.GetAncestor(child, 2) == self.hwnd

        if not hit():
            raise Unsafe("目标被遮挡或不在可见屏幕内")
        # Inputs use an immediately rechecked, visible frame only.
        fresh = self.frame()
        for box in [
            (x - 12, y - 12, x + 12, y + 12),
            (max(0, x - 140), max(0, y - 36), x + 12, min(y + 52, fresh.height)),
        ]:
            a = np.asarray(fresh.crop(box), dtype=np.int16)
            b = np.asarray(reference.crop(box), dtype=np.int16)
            if np.abs(a - b).mean() > 4:
                raise Unsafe("点击前画面发生改变")
        self.check()
        if not u.SetCursorPos(px, py):
            raise Unsafe("无法移动鼠标")
        cursor = wt.POINT()
        if (
            not u.GetCursorPos(ct.byref(cursor))
            or (cursor.x, cursor.y) != (px, py)
            or not hit()
        ):
            raise Unsafe("指针或目标窗口发生改变")
        self.check()
        try:
            u.mouse_event(2, 0, 0, 0, 0)
        finally:
            u.mouse_event(4, 0, 0, 0, 0)
        if self.runtime:
            self.runtime.observe_click(0, 0, 0)
