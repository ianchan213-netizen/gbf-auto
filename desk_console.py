"""Local desktop views over the shared bounded runtime."""
from __future__ import annotations

from collections import deque
from functools import lru_cache
import re
import tkinter as tk
from tkinter import font as tkfont, ttk

from desk_theme import Palette as C, FONT_FAMILY, control_icon
from desk_language import DisplayVar, trad

import json
import os
import tempfile
from pathlib import Path

from gbf_runtime import LOG_CAPACITY

BOUNDS = {
    "minutes": (1, 600),
    "maximum": (0, 9999),
    "hp": (0, 100),
    "idle": (1, 60),
    "low": (1, 3600),
    "high": (1, 3600),
    "list_scroll_max": (0, 50),
    "unclaimed_every": (0, 50),
    "unclaimed_max": (1, 200),
}
FLAGS = (
    "fire",
    "repeat",
    "refresh",
    "cleanup",
    "skip_cutin",
    "auto_resume",
    "water_profile",
    "follow_tiers",
    "dual_finder",
    "notify_popup",
)
SHARED = ("list_scroll_max", "unclaimed_every", "unclaimed_max", "notify_popup")
LEVELS = {trad(k): v for k, v in {"全部": "all", "提醒及异常": "warn", "仅异常": "error", "普通": "info"}.items()}


def settings_path():
    root = os.environ.get("LOCALAPPDATA") or Path.home() / ".config"
    return Path(root) / "GBF-RaidDesk" / "desktop.json"


def validate(values):
    if not isinstance(values, dict) or set(values) != set(BOUNDS).union(FLAGS):
        raise ValueError("桌面设置字段不完整或不受支持")
    for key, (lo, hi) in BOUNDS.items():
        if type(values[key]) is not int or not lo <= values[key] <= hi:
            raise ValueError(f"{key} 需要 {lo}–{hi} 之间的整数")
    if values["low"] > values["high"]:
        raise ValueError("三场上限的最短等待不能超过最长等待")
    if any(type(values[k]) is not bool for k in FLAGS):
        raise ValueError("开关设置无效")
    return values


def read_settings(path, existing, *, allow_web=False):
    if path.stat().st_size > 131072:
        raise ValueError("配置文件超过 128 KB")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise TypeError("请使用设置页导出的 JSON 文件")
    if data.get("app") == "RaidDesk":
        if data.get("version") != 1:
            raise ValueError("无法读取此版本的桌面设置")
        values = data.get("values")
        if isinstance(values, dict):
            values.setdefault("dual_finder", False)
        return validate(values), "桌面设置"
    if not allow_web:
        raise ValueError("本地设置格式不匹配")
    # Legacy JSON exports may be flat or wrapped in values.
    source = data.get("values", data)
    if not isinstance(source, dict):
        raise TypeError("旧版 JSON 配置格式不匹配")
    change = {k: source[k] for k in SHARED if k in source}
    count = len(change)
    if "max3_rest" in source:
        pair = source["max3_rest"]
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or any(
                type(v) not in (int, float) or not 1 <= v <= 3600 or int(v) != v
                for v in pair
            )
        ):
            raise ValueError("三场等待需要两个 1–3600 之间的整数秒")
        change.update(low=int(pair[0]), high=int(pair[1]))
        count += 1
    if not count:
        raise ValueError("未找到兼容的 旧版 JSON 选项")
    return validate(existing | change), f"旧版 JSON 的 {count} 项兼容设置"


def write_settings(path, values):
    payload = {"app": "RaidDesk", "version": 1, "values": validate(values)}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="desktop-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def log_line(row):
    return f"{row['ts']}   {row['text']}\n"


# OpenCC already breaks phrases at these separators. Cache the recurring
# Chinese fragments independently of changing timestamps, URLs and counters.
_LOG_BOUNDARIES = re.compile(r"([\s（）：，。]+)")


@lru_cache(maxsize=LOG_CAPACITY)
def display_message(text):
    if text.isascii():
        return text
    return "".join(part if i % 2 or part.isascii() else trad(part)
                   for i, part in enumerate(_LOG_BOUNDARIES.split(text)))


class RecentActions(ttk.Frame):
    """Read-only, scrollable snapshot of the latest activity."""

    ROWS = 20

    def __init__(self, parent):
        super().__init__(parent, style="RaidActivity.TFrame", padding=(4, 3))
        self.rows = deque(maxlen=self.ROWS)
        self.font = tkfont.Font(root=self, family=FONT_FAMILY, size=11)
        self.line_height = self.font.metrics("linespace") + 5
        self.time_end = self.font.measure("00:00:00") + 20
        self.icon_end = self.time_end + 32
        self.canvas = tk.Canvas(self, background=C.SURFACE, highlightthickness=0,
                                borderwidth=0, width=260, height=self.line_height * 4)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical",
                                      style="RaidActivity.Vertical.TScrollbar",
                                      command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set,
                              yscrollincrement=self.line_height)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self._refresh_job = None
        self._follow_latest = False
        self._fitted = {}
        self.canvas.bind("<Configure>", self.request_refresh)
        self.canvas.bind("<Map>", self.request_refresh)
        self.canvas.bind("<MouseWheel>", self.scroll_wheel)
        self.icons = {
            level: control_icon(self, name, role)["image"][0]
            for level, name, role in (
                ("info", "info", "LogInfo"), ("ok", "ok", "LogSuccess"),
                ("warn", "alert", "LogWarn"), ("error", "alert", "LogError"),
                ("mark", "gear", "LogInfo"),
            )
        }

    def scroll_wheel(self, event):
        self.canvas.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def append(self, row):
        self.rows.appendleft(row)
        self._follow_latest = True
        self.request_refresh()

    def request_refresh(self, event=None):
        if self._refresh_job is None and self.canvas.winfo_viewable():
            self._refresh_job = self.after_idle(self.refresh)

    def fit_message(self, text, available):
        message = " ".join(display_message(text).splitlines())
        if self.font.measure(message) <= available:
            return message
        lo, hi = 0, len(message)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.font.measure(message[:mid] + "…") <= available:
                lo = mid
            else:
                hi = mid - 1
        return message[:lo] + "…"

    def refresh(self):
        if self._refresh_job is not None:
            self.after_cancel(self._refresh_job)
            self._refresh_job = None
        canvas = self.canvas
        width = canvas.winfo_width()
        if not canvas.winfo_viewable() or width <= self.icon_end + 24:
            return
        height = self.line_height * len(self.rows)
        canvas.configure(background=C.SURFACE, scrollregion=(0, 0, width, height))
        canvas.delete("all")
        for boundary in (self.time_end, self.icon_end):
            canvas.create_line(boundary, 0, boundary, height, fill=C.LINE)
        body_start = self.icon_end + 8
        available = width - body_start - 8
        fitted = {}
        for i, row in enumerate(self.rows):
            top = i * self.line_height
            middle = top + self.line_height // 2
            canvas.create_line(2, top + self.line_height, width - 2, top + self.line_height, fill=C.LINE)
            canvas.create_text(self.time_end / 2, middle, text=row["ts"], fill=C.INK, font=self.font)
            level = row["level"]
            if level == "info" and ("已連線" in row["text"] or "已连接" in row["text"]):
                level = "ok"
            canvas.create_image((self.time_end + self.icon_end) / 2, middle,
                                image=self.icons.get(level, self.icons["info"]))
            key = row["text"], available
            message = self._fitted.get(key)
            if message is None:
                message = self.fit_message(*key)
            fitted[key] = message
            canvas.create_text(body_start, middle, text=message, anchor="w", fill=C.INK, font=self.font)
        self._fitted = fitted
        if self._follow_latest:
            canvas.yview_moveto(0)
            self._follow_latest = False


class ConsoleViews:
    """All widget access stays on the Tk thread."""

    def values(self):
        return validate({k: getattr(self, k).get() for k in (*BOUNDS, *FLAGS)})

    def settings_action(self, action):
        import tkinter as tk
        from tkinter import filedialog

        if self.thread:
            return
        try:
            path = settings_path()
            if action == "defaults":
                values, label = self.defaults, "默认设置"
            elif action in ("open", "load"):
                if action == "open":
                    src = filedialog.askopenfilename(
                        title=trad("导入桌面或 旧版 JSON 设置"), filetypes=[("JSON", "*.json")]
                    )
                    if not src:
                        return
                    path = Path(src)
                elif not path.is_file():
                    return
                values, label = read_settings(
                    path, self.values(), allow_web=action == "open"
                )
            elif action in ("export", "save"):
                values = self.values()
                if action == "export":
                    target = filedialog.asksaveasfilename(
                        title=trad("导出桌面设置"),
                        initialfile="RaidDesk.json",
                        defaultextension=".json",
                        filetypes=[("JSON", "*.json")],
                    )
                    if not target:
                        return
                    path = Path(target)
                write_settings(path, values)
                self.report(
                    "已导出桌面设置"
                    if action == "export"
                    else "已保存设置，下次打开时自动载入"
                )
                return
            else:
                raise ValueError("不支持的设置操作")
            for name, value in values.items():
                getattr(self, name).set(value)
            self.panel_hint()
            self.report(
                f"已载入{label}" + ("，点击保存后下次沿用" if action != "load" else "")
            )
        except (
            ValueError,
            TypeError,
            tk.TclError,
            OverflowError,
            RecursionError,
        ) as exc:
            self.report(
                "设置未更改 · "
                + (str(exc) if isinstance(exc, ValueError) else "请检查设置和文件格式")
            )
        except OSError:
            self.report("无法读写设置文件，请检查文件权限")

    def report(self, message):
        if not self.alert:
            self.status.set(message)
        self.append(message)

    def build_settings_buttons(self, parent):
        import tkinter as tk
        from tkinter import ttk

        bar = tk.Frame(parent, bg=C.BG)
        bar.pack(fill="x", padx=16, pady=8)
        for i, (label, action) in enumerate(
            (
                ("保存设置", "save"),
                ("导入 JSON", "open"),
                ("导出 JSON", "export"),
                ("恢复默认", "defaults"),
            )
        ):
            bar.columnconfigure(i, weight=1, uniform="button")
            btn = ttk.Button(
                bar, text=label, command=lambda a=action: self.settings_action(a)
            )
            btn.grid(row=0, column=i, sticky="ew", padx=3)
            self.controls.append(btn)
        for line in (
            "保存后自动载入。导入和恢复默认只改当前设置，点击保存才会写入本机。",
            "可从旧版 JSON 导入三场等待、列表滚动、结算间隔、结算上限和停止提醒。",
        ):
            tk.Label(
                parent,
                text=line,
                bg=C.BG,
                fg=C.MUTED,
                anchor="w",
                wraplength=565,
                justify="left",
            ).pack(fill="x", padx=20, pady=3)

    def build_history(self, parent):
        import tkinter as tk
        from tkinter import ttk

        row = tk.Frame(parent, bg=C.BG)
        row.pack(fill="x", padx=16, pady=10)
        self.search = tk.StringVar()
        self.level = tk.StringVar(value="全部")
        self.follow = tk.BooleanVar(value=True)
        self.history_info = DisplayVar()
        tk.Label(row, text="搜索", bg=C.BG, fg=C.INK).pack(side="left")
        ttk.Entry(row, textvariable=self.search, width=16).pack(
            side="left", fill="x", expand=True, padx=8
        )
        ttk.Combobox(
            row,
            values=tuple(LEVELS),
            textvariable=self.level,
            state="readonly",
            width=10,
        ).pack(side="left")
        ttk.Checkbutton(
            row,
            text="自动滚动",
            variable=self.follow,
            style="Panel.TCheckbutton",
            command=self.refresh_history,
        ).pack(side="left", padx=8)
        box = tk.Frame(parent, bg=C.SURFACE)
        box.pack(fill="both", expand=True, padx=16)
        self.history = tk.Text(
            box,
            width=54,
            height=9,
            padx=10,
            pady=9,
            bd=0,
            wrap="word",
            state="disabled",
            bg=C.SURFACE,
            fg=C.INK,
            insertbackground=C.INK,
            selectbackground=C.ACCENT_SOFT,
            selectforeground=C.INK,
        )
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.history.yview)
        scroll.pack(side="right", fill="y")
        self.history.configure(yscrollcommand=scroll.set)
        self.history.pack(fill="both", expand=True)
        for tag, color in (
            ("warn", C.WARNING_TEXT),
            ("error", C.DANGER_TEXT),
            ("mark", C.ACCENT),
        ):
            self.history.tag_configure(tag, foreground=color)
        footer = tk.Frame(parent, bg=C.BG)
        footer.pack(fill="x", padx=16, pady=9)
        tk.Label(
            footer, textvariable=self.history_info, bg=C.BG, fg=C.MUTED
        ).pack(side="left")
        for label, cmd in [
            ("导出", self.export_history),
            ("复制", self.copy_history),
            ("清屏", self.clear_history),
            ("标记", lambda: self.append("◆ 手动标记", "mark")),
        ]:
            ttk.Button(footer, text=label, width=6, command=cmd).pack(
                side="right", padx=2
            )
        self.cleared_until = 0
        self._history_key = None
        self._displayed = deque()
        self.search.trace_add("write", self.refresh_history)
        self.level.trace_add("write", self.refresh_history)
        self.tabs.bind("<<NotebookTabChanged>>", self.refresh_history)

    def history_rows(self):
        rows = self.runtime.log_entries(limit=LOG_CAPACITY)["entries"]
        rows = [r for r in rows if r["seq"] > self.cleared_until]
        rows = self.runtime.filter_entries(rows, None, LEVELS[trad(self.level.get())])
        query = trad(self.search.get().strip()).casefold()
        return [r for r in rows if not query or query in display_message(r["text"] or "").casefold()]

    def refresh_history(self, *_):
        if self.tabs.index("current") != 1:
            return
        rows = self.history_rows()
        key = (self.runtime, self.cleared_until, self.search.get(), self.level.get())
        rebuild = self._history_key != key
        dropped = 0
        if rebuild:
            self._displayed.clear()
        else:
            # With a fixed filter the runtime can only evict old rows from
            # the head and append to the tail. One message may span lines.
            while self._displayed and (not rows or self._displayed[0][0] < rows[0]["seq"]):
                dropped += self._displayed.popleft()[1]
        new_rows = rows[len(self._displayed):]
        if rebuild or dropped or new_rows:
            y = self.history.yview()[0] if rebuild else None
            self.history.configure(state="normal")
            try:
                if rebuild:
                    self.history.delete("1.0", "end")
                elif dropped:
                    self.history.delete("1.0", f"{dropped + 1}.0")
                parts = []
                for row in new_rows:
                    line = f"{row['ts']}   {display_message(row['text'])}\n"
                    parts.extend((line, row["level"]))
                    self._displayed.append((row["seq"], line.count("\n")))
                if parts:
                    self.history.insert("end", *parts)
                self._history_key = key
            finally:
                self.history.configure(state="disabled")
            if not self.follow.get() and y is not None:
                self.history.yview_moveto(y)
        if self.follow.get():
            self.history.see("end")
        self.history_info.set(f"匹配 {len(rows)} 条  ·  缓存 {LOG_CAPACITY} 条")

    def copy_history(self):
        if rows := self.history_rows():
            self.root.clipboard_clear()
            self.root.clipboard_append("".join(map(log_line, rows)))
            self.history_info.set(f"已复制 {len(rows)} 条")

    def clear_history(self):
        items = self.runtime.log_entries(limit=1)["entries"]
        if items:
            self.cleared_until = items[-1]["seq"]
        self.refresh_history()

    def export_history(self):
        from tkinter import filedialog

        path = filedialog.asksaveasfilename(
            title=trad("导出筛选后的日志"),
            initialfile="RaidDesk.log",
            defaultextension=".log",
            filetypes=[(trad("日志"), "*.log")],
        )
        if path:
            try:
                rows = self.history_rows()
                Path(path).write_text(
                    "".join(map(log_line, rows)), encoding="utf-8-sig"
                )
                self.history_info.set(f"已导出 {len(rows)} 条")
            except OSError:
                self.history_info.set("写入日志失败")

    def build_help(self, parent):
        import tkinter as tk

        for title, desc in (
            (
                "开始前",
                "打开专用 Chrome 并登录。选好 Finder 面板，再点「只读检查窗口」核对副本和选房规则。",
            ),
            (
                "双 Boss 低血量",
                "后台 CDP 的「救援」选择双 Boss。Finder 第 4 栏放 Dark Rapture Zero，第 3 栏放 Hexachromatic Hierarch。应援后或到 TURN 2 返回列表。",
            ),
            (
                "暂停与停止",
                "后台暂停和安全停止在选下一间房前生效。暂停时本地运行计时也暂停。立即停止或 F8 可取消等待，游戏内 FULL 可能继续。",
            ),
            (
                "满员与三场上限",
                "单房已满只确认一次 OK。三场上限先等待，再到 Recent 查 Joined。未满三场会回到顶部，切回 Finder 核对原副本。",
            ),
            (
                "排查问题",
                "搜索「满员」或「已停止」定位问题。仅复制、导出筛选结果。遇到访问验证时，请手动完成后再启动。",
            ),
        ):
            box = tk.Frame(parent, bg=C.SURFACE, padx=14, pady=6)
            box.pack(fill="x", padx=16, pady=(8, 0))
            tk.Label(
                box,
                text=title,
                bg=C.SURFACE,
                fg=C.ACCENT,
                font=(FONT_FAMILY, 10, "bold"),
            ).pack(anchor="w")
            tk.Label(
                box, text=desc, wraplength=560, justify="left", fg=C.INK, bg=C.SURFACE
            ).pack(anchor="w")
        tk.Label(parent, text="介面字型  MiSans TC © 小米",
                 bg=C.BG, fg=C.MUTED, font=(FONT_FAMILY, 10)).pack(
                     anchor="w", padx=16, pady=(10, 4))
