"""Local GBF helper. Opening the program or inspecting a file never sends input."""

from __future__ import annotations

import argparse
import ctypes
import math
import os
import queue
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from cdp_engine import (
    browser,
    notice,
    water,
)
from cdp_engine import panel as finder_panel
from cdp_engine import session as cdp_session
from cdp_engine.verification import alert_async
from desk_console import ConsoleViews, log_line
from gbf_runtime import Runtime
from raid_session import BreakClock, Options, is_finder, run_session, safe_text
from raid_vision import (
    TEAM_FILE,
    Unsafe,
    VerificationRequired,
    check_heading,
    choose,
    load_profiles,
    normalize,
    party_check,
    scan,
)
from siete_session import WINDOW, SieteOptions, SieteSession
from windows_local import Desktop, dpi_aware


@dataclass(frozen=True)
class Foreground:
    english: Options
    japanese: SieteOptions

    def resolve(self, text):
        text = safe_text(text, siete=True)
        jp = "救援検索" in text and "救援依頼一覧" in text and "シエテHL" in text
        en = is_finder(text) and self.english.profile["title"] in text
        if jp == en:
            raise Unsafe("前台仅支持英文大巴或日文七剑，请检查已选列表")
        return self.japanese if jp else self.english


def inspect_image(im, options, text=""):
    check_heading(im)
    match = notice.match(im)
    if match:
        return [
            ("英文" if match[0] == "en" else "日文") + " · 已达同时救援三场上限",
            "只读检查 · 未点击",
        ]
    if isinstance(options, SieteOptions):
        if normalize(im, "party"):
            party_check(im, False)
            return ["七剑 · 参战页编成框、Cancel 和 OK 核对通过", "只读检查 · 未点击"]
        if im.size != WINDOW:
            raise Unsafe(
                "未找到编成框。参战页可用「只读检查窗口」，TURN 截图需 598 × 1004"
            )
        from gbf_auto import turn_sim

        return [
            f"七剑 · TURN 1 模板相似度 {turn_sim(im):.3f}",
            "截图无法读取日文列表位置，请选「只读检查窗口」查看选房结果",
        ]
    if water.FILE.is_file():
        ready = water.ready(im)
        if ready:
            return [
                "水大巴 · READY 已显示 Enabled"
                if ready.enabled
                else "水大巴 · READY 下方为空，FA 尚未开启",
                "只读检查 · 未点击",
            ]
        if water.summon(im).matched:
            return [
                "水大巴 · 左侧紫色召唤图标和灰色 Quick Summon 同时可见",
                "只读检查 · 未刷新",
            ]
    if normalize(im, "party"):
        if water.FILE.is_file() and not water.party(im)[1]:
            return [
                "水大巴 · 已核对大巴 / Set A / 水属性",
                "六个角色、主召和主手均通过图像核对",
                "只读检查 · 未点击",
            ]
        if not TEAM_FILE.is_file():
            party_check(im, False)
            return ["识别到参战页 · OK 和 Cancel 可见", "未登记本地队伍 · 没有点击"]
        _, mismatch = party_check(im, True)
        if mismatch:
            return [
                "识别到参战页",
                "与示例不同 · " + "、".join(mismatch),
                "未点击任何按钮",
            ]
        return [
            "识别到参战页 · OK 和 Cancel 可见",
            "吻合 · 已登记的本地队伍",
            "六个角色、主召和主手均通过图像核对",
        ]
    if isinstance(options, finder_panel.Current):
        return ["截图无法核对当前面板，请用「只读检查窗口」读取 Finder 的副本和人数"]
    cards, mode, _ = scan(im, options.profile, text)
    hit = choose(cards, tiered=options.profile.get("tiered", False))
    return (
        [f"{mode} · {len(cards)} 行"]
        + [c.summary() for c in cards]
        + [f"预选第 {hit.index} 行 · 未点击" if hit else "没有符合条件的目标 · 未点击"]
    )


def inspect_file(path, options):
    with Image.open(path) as src:
        if src.width * src.height > 20_000_000:
            raise Unsafe("请使用小于 2000 万像素的截图")
        return inspect_image(src.convert("RGB"), options)


def mmss(seconds):
    mins, secs = divmod(max(0, int(seconds)), 60)
    return f"{mins:02d}:{secs:02d}"


class Desk(ConsoleViews):
    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk

        self.root = root
        root.title("GBF   /   救援助手   ·   当前面板版 5")
        root.configure(bg="#f1f4f8")
        root.resizable(True, True)
        root.minsize(630, 635)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.bus = queue.Queue()
        self.runtime = Runtime()
        self.stop = self.runtime.stop_event
        self.running_cdp = False
        self.phase = tk.StringVar(value="就绪")
        self.metric = tk.StringVar(value="已核实 0 场")
        self.wait_label = tk.StringVar(value="等待开始")
        self.notify_popup = tk.BooleanVar(value=False)
        self.list_scroll_max = tk.IntVar(value=8)
        self.unclaimed_every = tk.IntVar(value=2)
        self.unclaimed_max = tk.IntVar(value=20)
        self.thread = None
        self.clock = BreakClock()
        self.finished = False
        self.profiles = load_profiles()
        self.hp = tk.IntVar(value=self.profiles["pbhl"]["min_hp"])
        self.minutes = tk.IntVar(value=45)
        self.fire = tk.BooleanVar(value=False)
        self.repeat = tk.BooleanVar(value=False)
        self.refresh = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value="就绪 · 尚未操作游戏")
        self.timing = tk.StringVar(value="00:00")
        self.label = tk.StringVar(value="本地运行时长")
        self.auto_resume = tk.BooleanVar(value=True)
        self.auto_run = False
        self.follow_tiers = tk.BooleanVar(value=True)
        self.backend = tk.StringVar(value="cdp")
        self.water_profile = tk.BooleanVar(value=water.FILE.is_file())
        self.skip_cutin = tk.BooleanVar(value=True)
        self.cleanup = tk.BooleanVar(value=False)
        self.maximum = tk.IntVar(value=0)
        defaults = SieteOptions()
        self.idle = tk.IntVar(value=defaults.idle_refresh)
        self.low = tk.IntVar(value=defaults.max3_rest[0])
        self.high = tk.IntVar(value=defaults.max3_rest[1])
        self.subtitle = tk.StringVar()
        self.alert = False
        self.defaults = self.values()
        font = ("Microsoft YaHei UI", 10)
        root.option_add("*Font", font)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground="#ffffff", padding=6)
        style.configure("TSpinbox", padding=4, fieldbackground="#ffffff")
        style.configure("TCheckbutton", background="#ffffff", font=font)
        style.map("TCheckbutton", background=[("active", "#edf6fb")])
        style.configure("Panel.TCheckbutton", background="#f1f4f8")
        style.configure("TRadiobutton", background="white", font=font)
        style.configure("TButton", font=font, padding=(6, 5), foreground="#203f60")
        style.configure(
            "TNotebook", background="#f1f4f8", borderwidth=0, tabmargins=(0, 0, 0, 0)
        )
        style.configure(
            "TNotebook.Tab",
            padding=(19, 6),
            background="#e2eaf3",
            foreground="#48637d",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", "#ffffff")],
            padding=[("selected", (19, 6))],
            foreground=[("selected", "#08786c")],
        )
        header = tk.Frame(root, bg="#122745", padx=22, pady=10)
        header.pack(fill="x")
        tk.Label(
            header,
            text="GBF    救援助手",
            font=("Microsoft YaHei UI", 16, "bold"),
            bg="#122745",
            fg="#f5fbff",
        ).grid(row=0, column=0, sticky="w")
        tk.Label(
            header,
            textvariable=self.subtitle,
            bg="#122745",
            fg="#abcede",
        ).grid(row=1, column=0, sticky="w")
        header.columnconfigure(0, weight=1)
        self.phase_badge = tk.Label(
            header,
            textvariable=self.phase,
            bg="#1d4562",
            fg="#96f2de",
            padx=10,
            pady=2,
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.phase_badge.grid(row=0, column=1, padx=12)
        tk.Label(header, textvariable=self.metric, bg="#122745", fg="#deecf7").grid(
            row=1, column=1, padx=12
        )
        tk.Label(
            header,
            textvariable=self.timing,
            bg="#122745",
            fg="#76dbc7",
            font=("Consolas", 18, "bold"),
        ).grid(row=0, column=2, sticky="e")
        tk.Label(header, textvariable=self.label, bg="#122745", fg="#abcede").grid(
            row=1, column=2, sticky="e"
        )
        self.controls = []
        self.tabs = ttk.Notebook(root)
        control, history, settings, help_view = [
            tk.Frame(self.tabs, bg="#f1f4f8") for _ in range(4)
        ]
        for title, tab in zip(
            ("控制", "日志", "设置", "说明"),
            (control, history, settings, help_view),
            strict=True,
        ):
            self.tabs.add(tab, text=title)
        connection = tk.Frame(control, bg="#f1f4f8")
        connection.pack(fill="x", padx=17, pady=(10, 0))
        for value, label in (("cdp", "后台 CDP"), ("desktop", "前台窗口")):
            radio = tk.Radiobutton(
                connection,
                text=label,
                variable=self.backend,
                value=value,
                command=self.switch_mode,
                bg="#f1f4f8",
                fg="#1c4364",
                activebackground="#f1f4f8",
                selectcolor="white",
            )
            radio.pack(side="left", padx=(0, 14))
            self.controls.append(radio)
        self.chrome_btn = tk.Button(
            connection,
            text="打开专用 Chrome",
            command=lambda: self.begin("open"),
            bg="#234567",
            fg="white",
            bd=0,
            padx=14,
            pady=4,
            cursor="hand2",
        )
        self.chrome_btn.pack(side="right")
        self.rest_btn = tk.Button(
            connection,
            text="现在休息",
            command=self.rest,
            bg="#dce8f2",
            fg="#1c4364",
            bd=0,
            padx=11,
            pady=4,
            cursor="hand2",
        )
        self.rest_btn.pack(side="right", padx=8)
        form = tk.Frame(control, bg="white", padx=16, pady=7)
        form.pack(fill="x", padx=16, pady=(8, 8))
        form.columnconfigure(0, weight=1)
        self.front = tk.Frame(form, bg="white")
        self.current = tk.Frame(form, bg="white")
        for view in (self.front, self.current):
            view.grid(row=0, column=0, sticky="ew")
            view.columnconfigure(1, weight=1)

        def caption(parent, label, row, col=0, color="#374a61"):
            tk.Label(parent, text=label, bg="white", fg=color, anchor="w").grid(
                row=row, column=col, sticky="w", padx=(0, 12), pady=3
            )

        def field(parent, row, label):
            caption(parent, label, row)
            line = tk.Frame(parent, bg="white")
            line.grid(row=row, column=1, sticky="w", pady=3)
            return line

        def spin(parent, var, lower, upper):
            widget = ttk.Spinbox(
                parent, textvariable=var, from_=lower, to=upper, width=5
            )
            widget.pack(side="left")
            self.controls.append(widget)

        def hint(parent, label):
            tk.Label(parent, text=label, fg="#4c6175", bg="white").pack(
                side="left", padx=8
            )

        caption(self.current, "选择副本", 0)
        caption(
            self.current,
            "游戏内选好 Finder / 救援検索，助手不切换面板",
            0,
            1,
            "#08786c",
        )
        method = field(self.current, 1, "选房方式")
        for label, enabled in (
            ("按人数和 HP 跨页筛选", True),
            ("刷新后按顺序选房", False),
        ):
            rb = ttk.Radiobutton(
                method,
                text=label,
                variable=self.follow_tiers,
                value=enabled,
                command=self.panel_hint,
            )
            rb.pack(side="left", padx=(0, 12))
            self.controls.append(rb)
        self.panel_rule = tk.StringVar()
        tk.Label(
            self.current,
            textvariable=self.panel_rule,
            fg="#08786c",
            bg="white",
            anchor="w",
            justify="left",
            wraplength=540,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=3)
        self.panel_hint()
        caption(self.current, "战斗方式", 3)
        caption(self.current, "沿用当前队伍，开启 FULL 后返回列表", 3, 1)
        self.current_water = ttk.Checkbutton(
            self.current,
            variable=self.water_profile,
            text="仅英文大巴使用水队 Set A，确认 READY 和召唤后复查 FA"
            if water.FILE.is_file()
            else "未登记水队截图，全部副本沿用当前队伍",
        )
        self.current_water.grid(row=4, column=0, columnspan=2, sticky="w", pady=2)
        self.controls.append(self.current_water)
        current_cleanup = ttk.Checkbutton(
            self.current,
            text="开始前检查未确认战斗，按设置的间隔打开结算",
            variable=self.cleanup,
        )
        current_cleanup.grid(row=6, column=0, columnspan=2, sticky="w", pady=2)
        self.controls.append(current_cleanup)

        caption(self.front, "识别列表", 0)
        caption(self.front, "按当前画面识别英文大巴或日文七剑", 0, 1, "#08786c")
        line = field(self.front, 1, "最低 HP")
        spin(line, self.hp, 0, 100)
        hint(line, "%　仅英文列表使用")
        for i, (label, var) in enumerate(
            (
                ("核对火队截图（英文列表，不切队）", self.fire),
                ("全部满员或低血量时刷新英文列表", self.refresh),
                ("手动回到 Finder 后继续选房", self.repeat),
            )
        ):
            cb = ttk.Checkbutton(self.front, text=label, variable=var)
            cb.grid(row=i + 2, column=0, columnspan=2, sticky="w", pady=1)
            self.controls.append(cb)
        line = field(self.front, 5, "FULL 等待")
        spin(line, self.idle, 1, 60)
        hint(line, "秒　仅日文七剑使用，需設定 4 和书签「本」")

        shared = tk.Frame(settings, bg="white", padx=16, pady=10)
        shared.pack(fill="x", padx=16, pady=(10, 3))
        caption(shared, "计时与等待", 0, color="#08786c")
        line = field(shared, 1, "累计运行")
        spin(line, self.minutes, 1, 600)
        hint(line, "分钟后休息 15–45 分钟")
        self.resume_box = ttk.Checkbutton(
            line, variable=self.auto_resume, text="定时休息后自动继续"
        )
        self.controls.append(self.resume_box)
        self.manual_text = tk.Label(
            line, text="休息后手动继续", fg="#4c6175", bg="white"
        )
        line = field(shared, 2, "三场上限")
        spin(line, self.low, 1, 3600)
        hint(line, "至")
        spin(line, self.high, 1, 3600)
        hint(line, "秒后查 Recent，满 3 场每 30 秒复查")
        ttk.Separator(shared).grid(row=3, column=0, columnspan=2, sticky="ew", pady=8)
        caption(shared, "后台 CDP", 4, color="#08786c")
        line = field(shared, 5, "列表滚动")
        spin(line, self.list_scroll_max, 0, 50)
        hint(line, "次上限，0 只看首屏")
        line = field(shared, 6, "结算间隔")
        spin(line, self.unclaimed_every, 0, 50)
        hint(line, "场，0 仅启动时检查，需在控制页勾选")
        line = field(shared, 7, "结算上限")
        spin(line, self.unclaimed_max, 1, 200)
        hint(line, "件 / 次")
        notify = ttk.Checkbutton(
            shared, text="安全停止后弹窗提醒", variable=self.notify_popup
        )
        notify.grid(row=8, column=0, columnspan=2, sticky="w", pady=4)
        self.controls.append(notify)
        self.build_settings_buttons(settings)
        self.repaint_pending = False
        self.build_history(history)
        self.build_help(help_view)
        self.cdp_form = tk.Frame(form, bg="white")
        self.cdp_form.grid(row=1, column=0, sticky="ew")
        line = field(self.cdp_form, 0, "场数上限")
        spin(line, self.maximum, 0, 9999)
        hint(line, "场　0 不限")
        self.cutin_choice = ttk.Checkbutton(
            line, text="帕西瓦尔三技能动画刷新", variable=self.skip_cutin
        )
        self.cutin_choice.pack(side="left", padx=(8, 0))
        self.controls.append(self.cutin_choice)
        quick = tk.Frame(control, bg="#f1f4f8")
        quick.pack(fill="x", padx=12)
        actions = tk.Frame(root, bg="#f1f4f8")

        for index in range(4):
            actions.columnconfigure(index, weight=1, uniform="cols")
            quick.columnconfigure(index, weight=1, uniform="cols")

        def button(label, cmd, row, col, color, fg):
            btn = tk.Button(
                quick if row == 0 else actions,
                text=label,
                command=cmd,
                pady=6,
                bd=0,
                bg=color,
                fg=fg,
                activebackground="#bfdce7",
                cursor="hand2",
                font=("Microsoft YaHei UI", 10, "bold"),
            )
            btn.grid(row=0, column=col, sticky="ew", padx=3, pady=2)
            return btn

        self.start_buttons = [
            button("打开截图检查", self.select_file, 0, 0, "#dce8f2", "#1c4364"),
            button(
                "只读检查窗口",
                lambda: self.begin("preview"),
                0,
                1,
                "#dce8f2",
                "#1c4364",
            ),
            button("只计时", lambda: self.begin("timer"), 0, 2, "#dce8f2", "#1c4364"),
            button("开始参战", self.confirm, 1, 0, "#0a7168", "white"),
            button(
                "只监测验证", lambda: self.begin("watch"), 0, 3, "#dce8f2", "#1c4364"
            ),
        ]
        self.pause_btn = button("暂停", self.toggle_pause, 1, 1, "#234567", "white")
        self.safe_btn = button("安全停止", self.safe_stop, 1, 2, "#ffe8bc", "#74440b")
        button("立即停止  F8", self.stop_now, 1, 3, "#9c394b", "white")
        self.pause_btn.configure(state="disabled")
        self.safe_btn.configure(state="disabled")
        self.banner = tk.Label(
            root,
            textvariable=self.status,
            bg="#f1f4f8",
            fg="#162f4a",
            wraplength=555,
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
            justify="left",
        )

        summary = tk.Frame(control, bg="#f1f4f8")
        summary.pack(fill="x", padx=16, pady=(7, 4))
        tk.Label(
            summary,
            text="最近动作",
            bg="#f1f4f8",
            fg="#234567",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")
        tk.Label(
            summary, textvariable=self.wait_label, bg="#f1f4f8", fg="#08786c"
        ).pack(side="right")
        self.log = tk.Text(
            control,
            wrap="word",
            width=62,
            height=4,
            bg="white",
            fg="#344c64",
            padx=11,
            pady=7,
            bd=0,
            font=font,
        )
        self.log.pack(fill="both", expand=True, padx=17, pady=(0, 4))
        self.switch_mode()
        self.append("出现验证时会停止并响铃。F8 或手动休息可取消自动继续。", "info")
        self.settings_action("load")
        tk.Label(
            root,
            text="外部自动操作可能导致账号受限。计时仅统计本工具，不代表服务器在线时间。",
            fg="#53687f",
            bg="#f1f4f8",
            font=("Microsoft YaHei UI", 9),
            wraplength=565,
        ).pack(side="bottom", pady=(1, 7))
        self.banner.pack(side="bottom", fill="x", padx=19, pady=(6, 3))
        actions.pack(side="bottom", fill="x", padx=16, pady=(3, 0))
        # Pack the flexible notebook last so the global stop button stays visible.
        self.tabs.pack(fill="both", expand=True, padx=4, pady=(5, 0))
        root.after(100, self.tick)

    def panel_hint(self):
        self.panel_rule.set(
            "优先 1 人 HP ≥ 90%  ·  1–2 人 ≥ 50%    3–4 人 ≥ 70%    5 人起 ≥ 90%"
            if self.follow_tiers.get()
            else "取刷新后首个可确认的未满房间，不设置 HP 门槛"
        )

    def switch_mode(self):
        cdp = self.backend.get() == "cdp"
        if cdp:
            self.front.grid_remove()
            self.current.grid()
            self.cdp_form.grid()
            self.manual_text.pack_forget()
            self.resume_box.pack(side="left")
        else:
            self.current.grid_remove()
            self.cdp_form.grid_remove()
            self.front.grid()
            self.resume_box.pack_forget()
            self.manual_text.pack(side="left")
        self.subtitle.set(
            "跟随 Finder 当前面板   /   后台 CDP"
            if cdp
            else "自动识别列表   /   前台窗口"
        )
        self.start_buttons[3].configure(text="开始当前面板" if cdp else "开始参战")
        self.chrome_btn.configure(state="normal" if cdp else "disabled")
        self.current_water.configure(
            state="normal" if water.FILE.is_file() else "disabled"
        )
        if not self.alert:
            self.status.set(
                "在游戏内选好副本，先用「只读检查窗口」确认名称"
                if cdp
                else "前台仅识别英文大巴或日文七剑，切换窗口会停止"
            )

    def append(self, msg, level=None):
        if not level:
            if msg.startswith("已停止") or "需要手动验证" in msg:
                level = "error"
            elif any(
                k in msg
                for k in (
                    "满员",
                    "房间已满",
                    "三场上限",
                    "未读清",
                    "取消",
                    "超时",
                    "未更改",
                )
            ):
                level = "warn"
        row = self.runtime.emit(msg, level)
        self.runtime.note_action(row)
        self.log.config(state="normal")
        self.log.insert("end", log_line(row))
        if int(self.log.index("end-1c").split(".")[0]) > 20:
            self.log.delete("1.0", "2.0")
        self.log.see("end")
        self.log.config(state="disabled")
        if self.tabs.index("current") == 1 and not self.repaint_pending:
            self.repaint_pending = True
            self.root.after_idle(self.redraw_logs)

    def redraw_logs(self):
        self.repaint_pending = False
        self.refresh_history()

    def toggle_pause(self):
        if not self.running_cdp or self.runtime.stop_requested or self.alert:
            return
        paused = self.runtime.set_paused(not self.runtime.paused)
        self.pause_btn.configure(text="继续" if paused else "暂停")
        self.report(
            "已请求暂停，选下一间房前生效" if paused else "已请求继续，复查后选房"
        )

    def safe_stop(self):
        if self.running_cdp and not self.stop.is_set():
            self.runtime.request_stop("safe")
            self.pause_btn.configure(state="disabled")
            self.safe_btn.configure(state="disabled")
            self.report("已请求安全停止，处理完当前房间后停止")

    def stop_now(self):
        if self.thread:
            self.runtime.request_stop("now")

    def update_summary(self):
        rt = self.runtime
        limit = rt.stats_get("max_battles", 0)
        self.metric.set(
            "已核实 "
            + str(rt.stats_get("battles_done", 0))
            + (f" / {limit}" if limit else "")
            + " 场"
        )
        waiting = rt.stats_get("wait_until")
        if self.alert:
            phase = "需验证"
        elif self.thread and rt.stop_requested:
            phase = "停止中"
        elif self.clock.left() > 0:
            phase = "休息中"
        elif rt.stats_get("pause_ack") and self.thread:
            phase = "已暂停"
        elif self.thread and rt.paused:
            phase = "待暂停"
        elif self.thread:
            phase = "等待中" if waiting else "运行中"
        else:
            phase = "已停止" if rt.finished_at else "就绪"
        self.phase.set(phase)
        self.phase_badge.configure(bg="#8b3646" if self.alert else "#1d4562")
        if waiting and self.thread:
            self.wait_label.set(
                "下次检查  " + mmss(max(0, math.ceil(waiting - time.monotonic())))
            )
        else:
            self.wait_label.set(
                f"每 {self.clock.limit // 60} 分钟休息"
                if self.thread
                else "详细记录见「日志」"
            )

    def select_file(self):
        from tkinter import filedialog

        path = filedialog.askopenfilename(
            title="本地截图", filetypes=[("截图", "*.webp *.png *.jpg *.jpeg *.bmp")]
        )
        if path:
            self.begin("file", path)

    def confirm(self):
        from tkinter import messagebox

        if self.backend.get() == "cdp":
            lines = [
                "将操作专用 Chrome 当前 Finder 面板，不主动换本。",
                self.panel_rule.get(),
                "沿用当前队伍并开启 FULL。三场上限后等待并检查 Recent。",
                "Joined 满 3 场时每 30 秒复查，少于 3 场才回 Finder。",
            ]
            if self.water_profile.get() and water.FILE.is_file():
                lines.append("仅英文大巴核对水队 Set A，并检查 READY 与召唤。")
            if self.skip_cutin.get():
                lines.append("普通 FULL 识别到帕西瓦尔三技动画后刷新一次。")
            if self.cleanup.get():
                lines.append("会打开未确认战斗的结算页。")
            if self.auto_resume.get():
                lines.append(
                    "到时在列表休息，结束后自动核对原副本并继续。F8 和手动休息会取消自动继续。"
                )
            else:
                lines.append("定时休息后需手动继续。")
        else:
            lines = [
                "5 秒后识别前台游戏窗口，切换窗口会停止。",
                "英文大巴按当前设置参战，日文七剑沿用前台 FULL 循环。",
            ]
        lines.append("可能消耗 EP 并导致账号受限。F8 停止工具，不会关闭游戏内 FULL。")
        message = "\n".join(lines)
        if messagebox.askokcancel("确认开启自动参战", message, default="cancel"):
            self.begin("join")

    def options(self):
        bounds = self.low.get(), self.high.get()
        if self.backend.get() == "cdp":
            return finder_panel.Current(
                tiered=self.follow_tiers.get(),
                water=self.water_profile.get() and water.FILE.is_file(),
                max3_rest=bounds,
                list_scroll_max=self.list_scroll_max.get(),
            )
        hp = self.hp.get()
        if not 0 <= hp <= 100:
            raise ValueError("血量请输入 0 至 100")
        return Foreground(
            Options(
                dict(self.profiles["pbhl"], min_hp=hp),
                self.fire.get(),
                self.repeat.get(),
                self.refresh.get(),
            ),
            SieteOptions(self.idle.get(), bounds),
        )

    def begin(self, kind, path=None):
        from tkinter import TclError

        if self.thread or self.clock.left() > 0:
            return
        try:
            mins = self.minutes.get()
            if not 1 <= mins <= 600:
                raise ValueError("运行分钟请输入 1 至 600")
            opts = self.options() if kind in ("join", "file", "preview") else None
            if self.backend.get() == "cdp" and kind in ("join", "preview", "watch"):
                opts = cdp_session.Config(
                    opts,
                    full=kind == "join",
                    auto_resume=kind == "join" and self.auto_resume.get(),
                    skip_cutin=self.skip_cutin.get(),
                    cleanup=self.cleanup.get(),
                    unclaimed_every=self.unclaimed_every.get(),
                    unclaimed_max=self.unclaimed_max.get(),
                    runtime=self.runtime if kind == "join" else None,
                    maximum=self.maximum.get() if kind == "join" else 0,
                )
        except (TclError, OverflowError):
            self.status.set("请检查数字设置，输入范围内的整数")
            return
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.alert = False
        self.banner.configure(bg="#f1f4f8", fg="#162f4a")
        self.auto_run = isinstance(opts, cdp_session.Config) and opts.auto_resume
        self.clock.limit = mins * 60
        self.finished = False
        self.running_cdp = kind == "join" and isinstance(opts, cdp_session.Config)
        self.runtime.session_start(
            {"max_battles": opts.maximum if self.running_cdp else 0}
        )
        self.pause_btn.configure(text="暂停")
        self.thread = threading.Thread(
            target=self.worker, args=(kind, opts, path), daemon=True
        )
        self.lock(True)
        self.thread.start()

    def worker(self, kind, options, path):
        emit = self.bus.put
        try:
            if kind == "open":
                emit("正在打开独立的游戏窗口…")
                emit(browser.open_browser(self.stop))
                return
            if kind == "file":
                if isinstance(options, Foreground):
                    options = options.english
                for line in inspect_file(path, options):
                    emit(line)
                return
            if kind in ("join", "timer"):
                self.clock.start()
            if kind == "timer":
                emit("仅本地计时 · 不读取浏览器或发送输入")
                while not self.stop.wait(0.1):
                    self.clock.check()
                return
            if isinstance(options, cdp_session.Config):
                emit("正在连接专用 Chrome · 按 F8 停止")
                cdp_session.work(
                    kind, options, emit, self.stop, self.clock, inspect_image
                )
                return
            for t in range(5, 0, -1):
                emit(f"{t} 秒后检查 · 请切到游戏所在的 Chrome 窗口")
                if self.stop.wait(1):
                    raise Unsafe("已停止")
            io = Desktop(self.stop.is_set, self.clock)
            if kind == "watch":
                emit("正在监测验证提示 · 仅读取当前游戏窗口 · 按 F8 停止")
                while not self.stop.is_set():
                    io.read(siete=True)
                    io.frame()
                    io.sleep(3)
                return
            if isinstance(options, Foreground):
                options = options.resolve(io.read(siete=True))
            if isinstance(options, SieteOptions):
                SieteSession(io, options, emit).start(preview=kind == "preview")
                return
            if kind == "preview":
                text = io.read()
                for line in inspect_image(io.frame(), options, text):
                    emit(line)
                return
            run_session(io, options, emit)
        except VerificationRequired:
            self.stop.set()
            emit(VerificationRequired())
        except Unsafe as e:
            emit("已停止 · " + str(e))
        except (ConnectionError, TimeoutError):
            emit("已停止 · 专用 Chrome 无响应或断开，无法确认页面，请手动检查")
        except Exception as e:  # noqa: BLE001 - stop the worker and keep private page data out of the UI
            emit(f"已停止 · {type(e).__name__}，未重试")
        finally:
            if kind in ("join", "timer"):
                self.clock.pause()
            emit(None)

    def rest(self):
        self.stop.set()
        self.clock.rest()
        self.finished = False
        self.lock(True)
        self.append(f"本次休息 {self.clock.last_minutes} 分钟。保留浏览器。")

    def lock(self, on):
        for button in (self.pause_btn, self.safe_btn):
            button.configure(
                state="normal"
                if on and self.running_cdp and not self.stop.is_set()
                else "disabled"
            )
        for c in self.controls + self.start_buttons:
            c.configure(state="disabled" if on else "normal")
        self.chrome_btn.configure(
            state="disabled" if on or self.backend.get() != "cdp" else "normal"
        )
        if not on:
            self.current_water.configure(
                state="normal" if water.FILE.is_file() else "disabled"
            )
        self.rest_btn.config(
            state="disabled"
            if self.clock.until is not None and self.clock.left() > 0
            else "normal"
        )

    def tick(self):
        if (
            os.name == "nt"
            and self.thread
            and ctypes.windll.user32.GetAsyncKeyState(0x77) & 0x8001
        ):
            self.stop_now()
        while not self.bus.empty():
            msg = self.bus.get_nowait()
            if msg is None:
                self.thread = None
                self.auto_run = False
                safe = (
                    self.runtime.stop_mode == "safe"
                    and not self.stop.is_set()
                    and not self.alert
                )
                if self.stop.is_set() and not self.alert:
                    self.status.set("已停止")
                self.running_cdp = False
                self.runtime.session_finish()
                self.pause_btn.configure(text="暂停")
                self.lock(self.clock.left() > 0)
                if safe and self.notify_popup.get():
                    from tkinter import messagebox

                    messagebox.showinfo("救援助手", self.status.get(), parent=self.root)
                continue
            if isinstance(msg, VerificationRequired):
                self.stop.set()
                if self.alert:
                    continue
                self.alert = True
                self.banner.configure(bg="#941e35", fg="white")
                self.status.set(str(msg))
                self.append(str(msg))
                self.root.bell()
                alert_async()
                continue
            if self.alert:
                continue
            self.status.set(msg if len(msg) <= 70 else msg[:62] + "… 详见日志")
            if "秒后检查" not in msg:
                self.append(msg)
        if self.clock.until is not None:
            self.label.set("剩余休息时间")
            self.timing.set(mmss(math.ceil(self.clock.left())))
            if self.clock.left() > 0:
                if not self.alert:
                    resume = self.auto_run and not self.stop.is_set()
                    how = (
                        "结束后复查原面板并继续 · F8 取消"
                        if resume
                        else "结束后手动继续"
                    )
                    self.status.set(
                        f"休息中 · 本次 {self.clock.last_minutes} 分钟 · {how}"
                    )
                self.rest_btn.config(state="disabled")
            elif not self.finished and not self.thread:
                self.finished = True
                self.clock.until = None
                self.clock.accumulated = 0
                self.lock(False)
                if not self.alert:
                    self.status.set("休息结束 · 请手动选择是否继续")
                    self.root.bell()
        else:
            self.label.set("累计运行时长")
            self.timing.set(mmss(self.clock.elapsed()))
        self.update_summary()
        self.root.after(100, self.tick)

    def close(self):
        self.stop.set()
        self.root.destroy()


def main():
    ap = argparse.ArgumentParser(description="GBF 救援助手。命令行仅支持离线检查。")
    ap.add_argument("--inspect", nargs="+", type=Path)
    ap.add_argument("--raid", default="pbhl")
    ns = ap.parse_args()
    if ns.inspect:
        options = Options(load_profiles()[ns.raid])
        for path in ns.inspect:
            try:
                print("\n".join(inspect_file(path, options)))
            except Unsafe as e:
                print(str(e))
                return 1
        return 0
    dpi_aware()
    import tkinter as tk

    root = tk.Tk()
    Desk(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
