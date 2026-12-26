"""Foreground-only Raid Desk adapter for the existing Japanese Siete loop."""

from __future__ import annotations

from dataclasses import dataclass
import subprocess

import gbf_auto as g
from raid_vision import Unsafe
from windows_local import uia_args

WINDOW = (598, 1004)


@dataclass(frozen=True)
class SieteOptions:
    idle_refresh: int = int(g.CFG["full_idle_refresh"])
    max3_rest: tuple[int, int] = tuple(map(int, g.CFG["max3_rest"]))

    def __post_init__(self):
        lo, hi = self.max3_rest
        if not 1 <= self.idle_refresh <= 60 or not 1 <= lo <= hi <= 3600:
            raise ValueError(
                "FULL 等待需为 1–60 秒，上限等待需为 1–3600 秒且下限不大于上限"
            )


class SieteSession:
    def __init__(self, io, options, emit):
        self.io = io
        self.options = options
        self.emit = emit

    def check(self, hwnd):
        self.io.check()
        if hwnd != self.io.hwnd:
            raise Unsafe("游戏窗口已变更")
        return True

    def rect(self):
        self.io.check()
        r = g.get_rect(self.io.hwnd)
        size = r.right - r.left, r.bottom - r.top
        if size != WINDOW:
            raise Unsafe(f"七剑窗口为 {size[0]} × {size[1]}，需要 598 × 1004 像素")
        return r

    def capture(self, rect):
        x0, y0, _, _ = self.io.bounds
        return self.io.frame().crop(
            (rect.left - x0, rect.top - y0, rect.right - x0, rect.bottom - y0)
        )

    def read(self, hwnd):
        self.check(hwnd)
        # safe_text normalizes full-width Latin letters to ASCII.
        return self.io.read(siete=True).replace("シエテHL", g.CFG["raid"])

    def locate(self, hwnd, action, name=""):
        self.check(hwnd)
        cmd = [
            uia_args(hwnd)[0],
            "-NoProfile",
            "-NonInteractive",
            "-File",
            g.UIA,
            "-Hwnd",
            str(hwnd),
            "-Action",
            action,
            "-LocateOnly",
        ]
        if name:
            cmd.extend(["-OutFile", name])
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unsafe("七剑读屏超时或不可用") from exc
        self.check(hwnd)
        if proc.returncode:
            raise Unsafe("无法定位日文页面元素，请检查书签「本」和窗口布局")
        return proc.stdout.decode("utf-8-sig")

    def view(self):
        text, raw = self.io.read(siete=True, rows=True)
        text = text.replace("シエテHL", g.CFG["raid"])
        if (
            not g.is_list_screen(text)
            or g.CFG["raid"] not in text
            or g.is_max3_dialog(text)
            or "終了しているマルチバトル" in text
        ):
            raise Unsafe("七剑列表出现弹窗或已切换")
        r = self.rect()
        layout = g.parse_layout(raw)
        if not layout:
            raise Unsafe("未检测到倒计时位置，请检查日文列表")
        return g.build_view(text, self.capture(r), layout, r.top), layout

    def recheck(self, previous):
        """A scrolled-back row may now belong to a different raid."""
        rows, _ = self.view()
        for row in rows:
            if (
                g.ok_cand(row)
                and abs(row["ym"] - previous["ym"]) <= 4
                and all(row[k] == previous[k] for k in ("i", "count", "name"))
            ):
                return row
        raise Unsafe("七剑列表已变化，未点击旧位置")

    def before_input(self, hwnd, target=None):
        text = self.read(hwnd)
        # These two dialogs share the same OK button position.
        if target == g.CFG["dialog_max3_ok"] and not (
            g.is_max3_dialog(text) or ("参戦人数" in text and "上限" in text)
        ):
            raise Unsafe("上限提示已消失")
        if target == g.CFG["party_confirm"] and "サポーター" not in text:
            raise Unsafe("参战页已变化")
        if target == g.CFG["party_change_ok"] and "パーティ編成変更" not in text:
            raise Unsafe("编成确认页已变化")
        if (
            target
            and (
                target[0] == g.CFG["candidate_hp_x"]
                or target in (g.CFG["list_refresh"], g.CFG["preset4"])
            )
            and not g.is_list_screen(text)
        ):
            raise Unsafe("已离开救援列表，未点击")
        if g.is_max3_dialog(text) and target != g.CFG["dialog_max3_ok"]:
            raise Unsafe("出现三场上限，已取消上一个操作")
        if "終了しているマルチバトル" in text and target != g.CFG["ended_ok"]:
            raise Unsafe("该救援已结束")
        return self.rect()

    def click(self, hwnd, x, y):
        r = self.before_input(hwnd, (x, y))
        px, py = r.left + x - self.io.bounds[0], r.top + y - self.io.bounds[1]
        frame = self.io.frame()
        if (x, y) == g.CFG["full_attack"]:
            left, top = r.left - self.io.bounds[0], r.top - self.io.bounds[1]
            game = frame.crop((left, top, left + WINDOW[0], top + WINDOW[1]))
            if g.turn_sim(game) < g.CFG["turn_ready_sim"]:
                raise Unsafe("回合画面已改变，取消 FULL")
        self.io.click((px, py), frame)
        return True

    def button(self, hwnd, action, name=""):
        x, y = map(int, self.locate(hwnd, action, name).strip().split())
        r = self.rect()
        on_bookmark_bar = r.top + 60 <= y < r.top + g.CFG["page_top"]
        if (action == "bookmark") != on_bookmark_bar:
            raise Unsafe("书签或返回按钮位置不正确")
        return self.click(hwnd, x - r.left, y - r.top)

    def keys(self, hwnd, *keys):
        self.before_input(hwnd)
        self.io.frame()  # check for the access dialog before a keyboard event
        held = []
        try:
            for key in keys:
                self.io.check()
                self.io.u.keybd_event(key, 0, 0, 0)
                held.append(key)
        finally:
            for key in reversed(held):
                self.io.u.keybd_event(key, 0, 2, 0)
        return True

    def log(self, *args):
        # Only the legacy loop's redacted summaries, never the page or host name.
        if args[0] == "CANDIDATE":
            row = args[1][0]
            self.emit(
                f"七剑 · 选择第 {row['i'] + 1} 行　{row['count']}/6　HP {row['hp']:.1f}%"
            )
        elif not str(args[0]).startswith(("window", "view", "cycle", "hesitate")):
            self.emit("七剑 · " + " ".join(map(str, args)))

    def battle_completed(self):
        if self.io.runtime is not None:
            self.io.runtime.battle_completed()

    def start(self, preview=False):
        hwnd = self.io.hwnd
        text = self.read(hwnd)
        self.rect()
        if g.is_max3_dialog(text):
            if preview:
                self.emit("已达同时救援三场上限 · 只读检查，不会确认或等待")
                return
        elif not g.is_list_screen(text) or g.CFG["raid"] not in text:
            raise Unsafe("请先打开日文「救援検索」設定4 的シエテＨＬ列表")
        if preview:
            if "終了しているマルチバトル" in text:
                raise Unsafe("该救援已结束，未点击")
            rows, _ = self.view()
            for row in rows:
                priority = g.is_priority_candidate(row)
                mark = "优先" if priority else "可选" if g.ok_cand(row) else "跳过"
                self.emit(
                    f"第 {row['i'] + 1} 行　{row['count']}/6　HP {row['hp']:.1f}%　{mark}"
                )
            self.emit(f"七剑 · 当前可见 {len(rows)} 行 · 未翻页或点击")
            return
        self.locate(hwnd, "bookmark")
        self.emit("七剑 · 开始循环，按 F8 停止")
        try:
            g.run_desk(self)
        except (g.ManualCheck, g.WindowLost) as exc:
            raise Unsafe("请检查七剑页面和窗口状态") from exc
