"""Local GBF helper. Opening the program or inspecting a file never sends input."""

from __future__ import annotations

from desk_theme import Palette as C, FONT_FAMILY
from desk_theme import (apply_theme, set_palette, load_appearance, save_appearance,
                        recolor_widgets, set_titlebar_mode, control_icon, stop_keycap,
                        configure_ui_fonts, load_ui_fonts, decorate_header)
from desk_language import DisplayVar, trad, localize_widgets
import argparse
import ctypes
import math
import os
import queue
from random import choice
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from cdp_engine import (
    browser,
    drops,
    notice,
    water,
)
from cdp_engine import panel as finder_panel
from cdp_engine import session as cdp_session
from cdp_engine.verification import alert_async
from desk_console import ConsoleViews, RecentActions
from gbf_runtime import RT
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


class SimulatedVerification(VerificationRequired):
    def __init__(self):
        Unsafe.__init__(self, "模擬驗證提示 · 已要求立即停止，請確認執行已結束。")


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


APP_VERSION = "5.2.10"
MASCOT_LABELS = {"random": "隨機", "dragon": "防禦龍", "cat": "極其貓", "whale": "哦鯨鯨"}


class Desk(ConsoleViews):
    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk

        self.root = root
        appearance = load_appearance()
        self.theme_mode = "light" if appearance.get("mode") == "light" else "dark"
        set_palette(self.theme_mode)
        root.title(f"GBF / 救援助手 v{APP_VERSION}")
        root.configure(bg=C.BG)
        root.resizable(True, True)
        root.minsize(630, 635)
        width = min(1260, root.winfo_screenwidth() - 40)
        height = min(870, root.winfo_screenheight() - 90)
        root.geometry(f"{max(630, width)}x{max(635, height)}")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.bus = queue.Queue()
        self.runtime = RT
        self.preset_running = False
        self.preset_mode = None
        self.stop = self.runtime.stop_event
        self.running_cdp = False
        self.phase = DisplayVar(value="就绪")
        self.metric = DisplayVar(value="已核实 0 场")
        self.wait_label = DisplayVar(value="等待开始")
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
        self.status = DisplayVar(value="就绪 · 尚未操作游戏")
        self.timing = DisplayVar(value="00:00")
        self.label = DisplayVar(value="本地运行时长")
        self.auto_resume = tk.BooleanVar(value=True)
        self.auto_run = False
        self.cycle_resting = False
        self.follow_tiers = tk.BooleanVar(value=True)
        self.dual_finder = tk.BooleanVar(value=False)
        self.backend = tk.StringVar(value="cdp")
        self.water_profile = tk.BooleanVar(value=water.FILE.is_file())
        self.skip_cutin = tk.BooleanVar(value=True)
        self.cleanup = tk.BooleanVar(value=False)
        self.maximum = tk.IntVar(value=0)
        defaults = SieteOptions()
        self.idle = tk.IntVar(value=defaults.idle_refresh)
        self.low = tk.IntVar(value=defaults.max3_rest[0])
        self.high = tk.IntVar(value=defaults.max3_rest[1])
        self.subtitle = DisplayVar()
        self.alert = False
        self.defaults = self.values()
        font = (FONT_FAMILY, 11)
        configure_ui_fonts(root)
        style = ttk.Style()
        apply_theme(style, font)
        root.after_idle(lambda: set_titlebar_mode(root, self.theme_mode))
        header = tk.Frame(root, bg=C.HEADER, padx=18, pady=5)
        header.pack(fill="x")
        self.redraw_header = decorate_header(header)
        title_group = tk.Frame(header, bg=C.HEADER)
        title_group.grid(row=0, column=0, sticky="w")
        tk.Label(title_group, text="Raid Desk", font=(FONT_FAMILY, 23, "bold"),
                 bg=C.HEADER, fg=C.HEADER_TEXT).pack(side="left")
        tk.Label(title_group, text=f"v{APP_VERSION}", font=(FONT_FAMILY, 10, "bold"),
                 bg=C.HOVER, fg=C.HEADER_TEXT, padx=7, pady=2).pack(side="left", padx=(9, 0))
        self.theme_button = ttk.Button(title_group, text="亮色模式" if self.theme_mode == "dark" else "暗色模式",
                                       style="Quiet.TButton", command=self.toggle_theme)
        self.theme_button.pack(side="left", padx=(12, 0))
        subtitle = tk.Label(
            header,
            textvariable=self.subtitle,
            bg=C.HEADER,
            fg=C.HEADER_MUTED,
        )
        header.columnconfigure(0, weight=1)
        self.phase_badge = tk.Label(
            header,
            textvariable=self.phase,
            bg=C.SUCCESS,
            fg=C.SUCCESS_TEXT,
            padx=10,
            pady=2,
            font=(FONT_FAMILY, 10, "bold"),
        )
        self.phase_badge.grid(row=0, column=1, padx=12)
        metric = tk.Label(header, textvariable=self.metric, bg=C.HEADER, fg=C.HEADER_TEXT,
                          wraplength=300, justify="right")
        timer = tk.Label(
            header,
            textvariable=self.timing,
            bg=C.HEADER,
            fg=C.HEADER_MUTED,
            font=(FONT_FAMILY, 16, "bold"),
        )
        timer_label = tk.Label(header, textvariable=self.label, bg=C.HEADER, fg=C.HEADER_MUTED)
        self.controls = []
        ttk.Separator(root).pack(fill="x", padx=12, pady=(0, 4))
        self.tabs = ttk.Notebook(root)
        control, history, settings, help_view = [
            tk.Frame(self.tabs, bg=C.BG) for _ in range(4)
        ]
        for title, tab in zip(
            ("控制", "日誌", "設定", "說明"),
            (control, history, settings, help_view),
            strict=True,
        ):
            self.tabs.add(tab, text=title)
        from desk_status import StatusView
        self.status_tab = tk.Frame(self.tabs, bg=C.BG)
        self.tabs.add(self.status_tab, text="狀態")
        self.status_view = StatusView(self.status_tab, self.runtime.recent_runs)
        from desk_rules import RulesView
        self.rules_tab = tk.Frame(self.tabs, bg=C.BG)
        self.tabs.add(self.rules_tab, text="運行規則")
        self.rules_view = RulesView(self.rules_tab)
        from desk_presets import PresetEditor
        self.preset_tab = tk.Frame(self.tabs, bg=C.BG)
        self.tabs.add(self.preset_tab, text="救援設置")
        self.preset_editor = PresetEditor(self, self.preset_tab)
        from desk_mascot import MASCOTS, MascotPanel

        control.columnconfigure(0, weight=1)
        control.rowconfigure(0, weight=1)
        viewport = tk.Canvas(control, bg=C.BG, highlightthickness=0)
        viewport.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(control, orient="vertical", command=viewport.yview)
        viewport.configure(yscrollcommand=scrollbar.set)
        body = tk.Frame(viewport, bg=C.BG)
        body_window = viewport.create_window(0, 0, window=body, anchor="nw")
        self.portrait = ttk.Frame(control, style="RaidShell.TFrame", padding=(5, 5))
        self.portrait.grid(row=0, column=2, sticky="ns", padx=(3, 13), pady=(9, 4))
        preference = appearance.get("mascot")
        self.mascot_preference = (
            preference if isinstance(preference, str) and preference in MASCOTS else "random"
        )
        mascot = self.mascot_preference
        if mascot == "random":
            mascot = choice(tuple(MASCOTS))
        self.mascot_motion = tk.BooleanVar(value=appearance.get("motion") is not False)
        self.mascot_panel = MascotPanel(self.portrait, self.theme_mode, mascot=mascot,
                                        animated=self.mascot_motion.get())
        self.mascot_panel.pack(fill="both", expand=True)
        self.mascot_panel.configure(cursor="hand2")
        self.mascot_panel.bind("<Button-1>", self.toggle_mascot_summary)
        self.mascot_summary = ttk.Frame(self.portrait, style="RaidShell.TFrame", padding=(8, 5))
        self.mascot_summary_text = tk.StringVar(value="")
        self.mascot_summary_job = None
        self.mascot_summary_started = 0
        self.mascot_summary_slot = -1
        self.mascot_type_job = None
        bubble = ttk.Label(self.mascot_summary, textvariable=self.mascot_summary_text,
                           style="RaidCardBody.TLabel", justify="center", anchor="center",
                           wraplength=207, font=(FONT_FAMILY, 10), cursor="hand2")
        bubble.pack(fill="both", expand=True)
        self.mascot_bubble_label = bubble
        bubble.bind("<Button-1>", lambda event: self.tabs.select(history))
        picker = ttk.Frame(self.portrait, style="RaidCardBody.TFrame", padding=(7, 5))
        picker.pack(fill="x")
        ttk.Label(picker, text="看板娘", style="RaidCardBody.TLabel").pack(side="left", padx=(0, 8))
        self.motion_toggle = ttk.Checkbutton(
            picker, text="動畫", variable=self.mascot_motion, style="Panel.TCheckbutton",
            command=self.toggle_mascot_motion)
        self.motion_toggle.pack(side="right", padx=(8, 0))
        self.mascot_picker = ttk.Combobox(picker, state="readonly", width=6,
                                         values=tuple(MASCOT_LABELS.values()))
        self.mascot_picker.set(MASCOT_LABELS[self.mascot_preference])
        self.mascot_picker.pack(side="left", fill="x", expand=True)
        self.mascot_picker.bind("<<ComboboxSelected>>", self.select_mascot)

        def sync_viewport():
            width, height = viewport.winfo_width(), viewport.winfo_height()
            if width <= 1 or height <= 1:
                return
            needed = body.winfo_reqheight()
            if needed > height and not scrollbar.winfo_manager():
                scrollbar.grid(row=0, column=1, sticky="ns")
            elif needed <= height and scrollbar.winfo_manager():
                scrollbar.grid_remove()
            viewport.itemconfigure(body_window, width=width, height=max(height, needed))
            viewport.configure(scrollregion=(0, 0, width, max(height, needed)))

        viewport.bind("<Configure>", lambda event: sync_viewport())
        body.bind("<Configure>", lambda event: sync_viewport())

        sections = []

        def card(title, icon, stacked=False):
            frame = ttk.Frame(body, style="RaidShell.TFrame", padding=(8, 5))
            frame.columnconfigure(1, weight=1)
            frame.rowconfigure(1, weight=1)
            badge = ttk.Label(frame, text=title, style="RaidBadge.TLabel", width=12,
                              **control_icon(frame, icon, "Badge"))
            content = ttk.Frame(frame, style="RaidCardBody.TFrame")
            badge.grid(row=0, column=0, padx=(0, 9), sticky="nw")
            content.grid(row=1 if stacked else 0, column=0 if stacked else 1,
                         columnspan=2 if stacked else 1, sticky="nsew")
            if stacked:
                badge.grid_configure(pady=(0, 4))
            else:
                sections.append((badge, content))
            return frame, content

        layout_mode = None

        def fit_control(event):
            nonlocal layout_mode
            portrait = event.width >= 1080
            inline = event.width >= 760
            mode = (portrait, inline)
            if mode == layout_mode:
                return
            layout_mode = mode
            if portrait:
                self.portrait.grid()
                subtitle.grid_remove()
                metric.grid(row=0, column=2, padx=(0, 18))
                timer_label.grid(row=0, column=3, padx=(0, 5))
                timer.grid(row=0, column=4, sticky="e")
            else:
                self.portrait.grid_remove()
                subtitle.grid(row=1, column=0, sticky="w")
                metric.grid(row=1, column=1, padx=6)
                timer_label.grid(row=1, column=4, sticky="e")
                timer.grid(row=0, column=4, sticky="e")
            for badge, content in sections:
                badge.grid_configure(pady=(0, 0) if inline else (0, 4))
                content.grid_configure(row=0 if inline else 1, column=1 if inline else 0,
                                       columnspan=1 if inline else 2)
            self.root.after_idle(sync_viewport)

        control.bind("<Configure>", fit_control, add="+")
        environment, connection = card("系統與環境", "gear")
        environment.pack(fill="x", padx=12, pady=(9, 5))
        for value, label in (("cdp", "后台 CDP"), ("desktop", "前台窗口")):
            radio = ttk.Radiobutton(
                connection, text=label, variable=self.backend, value=value,
                command=self.switch_mode, style="RaidCard.TRadiobutton",
            )
            radio.pack(side="left", padx=(0, 8))
            self.controls.append(radio)
        self.chrome_btn = ttk.Button(
            connection, text="打开专用 Chrome", command=lambda: self.begin("open"),
            style="Quiet.TButton", **control_icon(connection, "globe"),
        )
        self.chrome_btn.pack(side="right")
        self.rest_btn = ttk.Button(
            connection, text="现在休息", command=self.rest, style="Quiet.TButton",
            **control_icon(connection, "cup"),
        )
        self.rest_btn.pack(side="right", padx=4)
        rescue, form = card("救援", "rescue")
        rescue.pack(fill="x", padx=12, pady=(0, 5))
        form.columnconfigure(0, weight=1)
        self.front = tk.Frame(form, bg=C.SURFACE)
        self.current = tk.Frame(form, bg=C.SURFACE)
        for view in (self.front, self.current):
            view.grid(row=0, column=0, sticky="ew", padx=0, pady=0)
            view.columnconfigure(1, weight=1)

        def caption(parent, label, row, col=0, color=C.INK):
            tk.Label(parent, text=label, bg=C.SURFACE, fg=color, anchor="w").grid(
                row=row, column=col, sticky="w", padx=(0, 10), pady=1
            )

        def field(parent, row, label):
            caption(parent, label, row)
            line = tk.Frame(parent, bg=C.SURFACE)
            line.grid(row=row, column=1, sticky="w", pady=1)
            return line

        def spin(parent, var, lower, upper):
            widget = ttk.Spinbox(
                parent, textvariable=var, from_=lower, to=upper, width=5
            )
            widget.pack(side="left")
            self.controls.append(widget)

        def hint(parent, label):
            tk.Label(parent, text=label, fg=C.MUTED, bg=C.SURFACE).pack(
                side="left", padx=8
            )

        source = field(self.current, 0, "选择副本")
        for label, dual in (("跟随 Finder 当前面板", False), ("双 Boss 低血量 · 4 ↔ 3", True)):
            radio = ttk.Radiobutton(source, text=label, variable=self.dual_finder,
                                    value=dual, command=self.switch_mode, style="RaidCard.TRadiobutton")
            radio.pack(side="left", padx=(0, 12))
            self.controls.append(radio)
        method = field(self.current, 1, "选房方式")
        self.standard_methods = method
        self.dual_methods = tk.Label(self.current, text=cdp_session.dual.RULE, fg=C.ACCENT,
                                     bg=C.SURFACE, anchor="w", justify="left", wraplength=432)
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
        self.panel_rule = DisplayVar()
        tk.Label(
            self.current,
            textvariable=self.panel_rule,
            fg=C.ACCENT,
            bg=C.SURFACE,
            anchor="w",
            justify="left",
            wraplength=540,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=1)
        caption(self.current, "战斗方式", 3)
        self.battle_hint = DisplayVar()
        tk.Label(self.current, textvariable=self.battle_hint, bg=C.SURFACE, fg=C.INK,
                 anchor="w", justify="left", wraplength=450).grid(row=3, column=1, sticky="w")
        checks = tk.Frame(self.current, bg=C.SURFACE)
        checks.grid(row=4, column=0, columnspan=2, sticky="w")
        self.current_water = ttk.Checkbutton(
            checks, variable=self.water_profile,
            text="英文水大巴 · READY 或 FULL" if water.FILE.is_file() else "水队尚未登记",
        )
        self.current_water.pack(side="left", padx=(0, 14))
        self.controls.append(self.current_water)
        current_cleanup = ttk.Checkbutton(
            checks, text="检查未确认战斗", variable=self.cleanup,
        )
        current_cleanup.pack(side="left")
        self.controls.append(current_cleanup)

        caption(self.front, "识别列表", 0)
        caption(self.front, "按当前画面识别英文大巴或日文七剑", 0, 1, C.ACCENT)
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

        shared = tk.Frame(settings, bg=C.SURFACE, padx=16, pady=10)
        shared.pack(fill="x", padx=16, pady=(10, 3))
        caption(shared, "计时与等待", 0, color=C.ACCENT)
        line = field(shared, 1, "累计运行")
        spin(line, self.minutes, 1, 600)
        hint(line, "分钟后休息 15–45 分钟")
        self.resume_box = ttk.Checkbutton(
            line, variable=self.auto_resume, text="定时休息后自动继续（后台参战／单次循环）"
        )
        self.controls.append(self.resume_box)
        self.resume_box.pack(side="left")
        line = field(shared, 2, "三场上限")
        spin(line, self.low, 1, 3600)
        hint(line, "至")
        spin(line, self.high, 1, 3600)
        hint(line, "秒后查 Recent，满 3 场每 30 秒复查")
        ttk.Separator(shared).grid(row=3, column=0, columnspan=2, sticky="ew", pady=8)
        caption(shared, "后台 CDP", 4, color=C.ACCENT)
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
        rescue_actions = tk.Frame(form, bg=C.SURFACE)
        rescue_actions.grid(row=1, column=0, sticky="ew", pady=(3, 0))
        rescue_actions.columnconfigure(0, weight=1)
        self.cdp_form = tk.Frame(rescue_actions, bg=C.SURFACE)
        self.cdp_form.grid(row=0, column=0, sticky="w")
        line = field(self.cdp_form, 0, "场数上限")
        spin(line, self.maximum, 0, 9999)
        hint(line, "场　0 不限")
        self.cutin_choice = ttk.Checkbutton(
            line, text="帕西瓦尔三技能动画刷新", variable=self.skip_cutin
        )
        self.cutin_choice.pack(side="left", padx=(8, 0))
        self.controls.append(self.cutin_choice)
        cycle_card, cycle = card("單次／迴圈", "loop")
        cycle_card.pack(fill="x", padx=12, pady=(0, 5))
        self.preset_editor.build_actions(cycle)
        quick_card, quick = card("快捷操作", "bolt")
        quick_card.pack(fill="x", padx=12, pady=(0, 5))
        actions = tk.Frame(root, bg=C.BG)
        actions.columnconfigure(0, weight=1)

        for index in range(4):
            quick.columnconfigure(index, weight=1, uniform="cols")

        def button(parent, label, command, column, role="Quiet", icon=None, **kwargs):
            if icon:
                kwargs.update(control_icon(parent, icon, role))
            btn = ttk.Button(parent, text=label, command=command,
                             style=role + ".TButton", cursor="hand2", **kwargs)
            btn.grid(row=0, column=column, sticky="ew", padx=3, pady=2)
            return btn

        self.start_buttons = [
            button(quick, "打开截图检查", self.select_file, 0, icon="camera"),
            button(quick, "只读检查窗口", lambda: self.begin("preview"), 1, icon="window"),
            button(quick, "只计时", lambda: self.begin("timer"), 2, icon="timer"),
            ttk.Button(rescue_actions, text="开始参战", command=self.confirm,
                       style="Primary.TButton", cursor="hand2",
                       **control_icon(rescue_actions, "play", "Primary")),
            button(quick, "只监测验证", lambda: self.begin("watch"), 3, icon="shield"),
        ]
        self.start_buttons[3].grid(row=0, column=1, sticky="e")
        check_button = ttk.Button(connection, text="檢查環境", style="Quiet.TButton",
                                  command=lambda: self.begin("diagnose"),
                                  **control_icon(connection, "monitor"))
        check_button.pack(side="right")
        self.controls.append(check_button)
        self.simulate_btn = button(actions, "模擬驗證碼並停止", self.simulate_verification,
                                   1, state="disabled")
        self.pause_btn = button(actions, "暂停", self.toggle_pause, 2, "Secondary", "pause")
        self.safe_btn = button(actions, "安全停止", self.safe_stop, 3, "Warning", "shield")
        self.stop_keycap = stop_keycap(root)
        button(actions, "■  立即停止", self.stop_now, 4, "Danger",
               image=self.stop_keycap, compound="right")
        def show_simulation_button(event=None):
            if self.tabs.select() == str(control):
                self.simulate_btn.grid()
            else:
                self.simulate_btn.grid_remove()

        self.tabs.bind("<<NotebookTabChanged>>", show_simulation_button, add="+")
        self.pause_btn.configure(state="disabled")
        self.safe_btn.configure(state="disabled")
        self.banner = tk.Label(
            root,
            textvariable=self.status,
            bg=C.BG,
            fg=C.INK,
            wraplength=555,
            font=(FONT_FAMILY, 10, "bold"),
            anchor="w",
            justify="left",
        )

        summary, recent = card("最近動作", "list", stacked=True)
        summary.pack(fill="both", expand=True, padx=12, pady=(0, 4))
        summary.columnconfigure(1, weight=0)
        summary.columnconfigure(2, weight=1)
        recent.grid_configure(columnspan=3)
        self.gold_drop_label = tk.StringVar(
            value=f"掉落紀錄 · Gold Brick ×{self.runtime.gold_total():,}"
        )
        self.gold_observer = None
        self.gold_seen = {}
        ttk.Button(
            summary, textvariable=self.gold_drop_label, style="Quiet.TButton",
            command=self.show_gold_drops,
        ).grid(row=0, column=1, sticky="w", padx=(0, 6), pady=(0, 4))
        ttk.Label(summary, textvariable=self.wait_label, style="RaidCardBody.TLabel",
                  font=(FONT_FAMILY, 10), wraplength=230).grid(row=0, column=2, sticky="e", padx=5)
        self.recent_actions = RecentActions(recent)
        self.recent_actions.pack(fill="both", expand=True)
        self.switch_mode()
        self.append("出现验证时会停止并响铃。F8 或手动休息可取消自动继续。", "info")
        self.settings_action("load")
        tk.Label(
            root,
            text="外部自动操作可能导致账号受限。计时仅统计本工具，不代表服务器在线时间。",
            fg=C.MUTED,
            bg=C.BG,
            font=(FONT_FAMILY, 10),
            wraplength=565,
        ).pack(side="bottom", pady=(1, 7))
        self.banner.pack(side="bottom", fill="x", padx=19, pady=(2, 1))
        actions.pack(side="bottom", fill="x", padx=16, pady=(3, 0))
        # Pack the flexible notebook last so the global stop button stays visible.
        self.tabs.pack(fill="both", expand=True, padx=4, pady=(5, 0))
        localize_widgets(root)
        root.after(100, self.tick)
        root.after(3500, self.observe_gold_drops)

    def toggle_theme(self):
        from tkinter import ttk
        from desk_presets import configure_styles
        from desk_theme import LIGHT

        old = {name: getattr(C, name) for name in LIGHT}
        self.theme_mode = "light" if self.theme_mode == "dark" else "dark"
        set_palette(self.theme_mode)
        apply_theme(ttk.Style(self.root), (FONT_FAMILY, 11))
        configure_styles(ttk.Style(self.root))
        recolor_widgets(self.root, old)
        self.theme_button.configure(text="亮色模式" if self.theme_mode == "dark" else "暗色模式")
        for tag, color in (("warn", C.WARNING_TEXT), ("error", C.DANGER_TEXT), ("mark", C.ACCENT_DARK)):
            self.history.tag_configure(tag, foreground=color)
        self.mascot_panel.set_mode(self.theme_mode)
        self.redraw_header()
        self.recent_actions.refresh()
        set_titlebar_mode(self.root, self.theme_mode)
        try:
            save_appearance(mode=self.theme_mode)
        except OSError as exc:
            self.status.set(f"外觀設定無法儲存 · {exc}")

    def select_mascot(self, event=None):
        from desk_mascot import MASCOTS

        selected = self.mascot_picker.current()
        if selected < 0:
            return
        preference = tuple(MASCOT_LABELS)[selected]
        mascot = choice(tuple(MASCOTS)) if preference == "random" else preference
        self.mascot_panel.set_mascot(mascot)
        self.mascot_preference = preference
        try:
            save_appearance(mascot=preference)
        except OSError as exc:
            self.status.set(f"外觀設定無法儲存 · {exc}")

    def toggle_mascot_motion(self):
        enabled = self.mascot_motion.get()
        self.mascot_panel.set_animated(enabled)
        try:
            save_appearance(motion=enabled)
        except OSError as exc:
            self.status.set(f"外觀設定無法儲存 · {exc}")

    def toggle_mascot_summary(self, event=None):
        self.mascot_panel.blink_on_click()
        if self.mascot_summary.winfo_manager():
            self.mascot_summary.place_forget()
            if self.mascot_summary_job is not None:
                self.root.after_cancel(self.mascot_summary_job)
                self.mascot_summary_job = None
            if self.mascot_type_job is not None:
                self.root.after_cancel(self.mascot_type_job)
                self.mascot_type_job = None
            return
        self.mascot_summary_started = time.monotonic()
        self.mascot_summary_slot = -1
        self.mascot_summary.place(in_=self.mascot_panel, relx=.5, rely=1, y=-14,
                                  anchor="s", relwidth=.82, height=46)
        self.mascot_summary.lift()
        self.refresh_mascot_summary(self.mascot_summary_started)
        self.mascot_summary_job = self.root.after(500, self.poll_mascot_summary)

    def poll_mascot_summary(self):
        if self.mascot_summary.winfo_ismapped():
            self.refresh_mascot_summary(time.monotonic())
        self.mascot_summary_job = self.root.after(500, self.poll_mascot_summary)

    def type_mascot_message(self, index=1):
        self.mascot_type_job = None
        if not self.mascot_summary.winfo_manager():
            return
        text = self.mascot_summary_message
        self.mascot_summary_text.set(text[:index])
        shift = (index % 3) - 1 if index < len(text) else 0
        self.mascot_bubble_label.pack_configure(padx=(1 + shift, 1 - shift))
        if index < len(text):
            self.mascot_type_job = self.root.after(45, self.type_mascot_message, index + 1)

    def refresh_mascot_summary(self, now):
        from itertools import islice
        from gbf_runtime import PHASES

        runtime = self.runtime
        limit = runtime.stats_get("max_battles", 0)
        count = runtime.stats_get("battles_done", 0)
        total = f"{count} / {limit}" if limit else str(count)
        phase = self.phase.get()
        waiting = runtime.stats_get("wait_until")
        if self.clock.left() > 0:
            detail = f"定時休息 · 剩 {mmss(math.ceil(self.clock.left()))}"
        elif waiting and self.thread:
            detail = self.wait_label.get()
        elif self.alert or not self.thread:
            detail = runtime.reason or self.status.get()
        else:
            detail = PHASES.get(runtime.phase, self.status.get())
        lines = [f"本次 {total} 場 · {phase}"]
        if detail:
            lines.append(" ".join(str(detail).split())[:28])
        for row in islice(self.recent_actions.rows, 3):
            message = " ".join(str(row.get("text", "")).split())
            if message:
                lines.append(f'{row["ts"]}  {message[:22]}{"…" if len(message) > 22 else ""}')
        slot = int((now - self.mascot_summary_started) / 3.5)
        text = trad(lines[slot % len(lines)])
        self.mascot_summary_message = text
        if slot != self.mascot_summary_slot:
            self.mascot_summary_slot = slot
            if self.mascot_type_job is not None:
                self.root.after_cancel(self.mascot_type_job)
            self.type_mascot_message()
        elif self.mascot_type_job is None and text != self.mascot_summary_text.get():
            self.mascot_summary_text.set(text)

    def panel_hint(self):
        rotating = self.dual_finder.get() and self.backend.get() == "cdp"
        if rotating:
            self.standard_methods.grid_remove()
            self.dual_methods.grid(row=1, column=1, sticky="w", pady=1)
        else:
            self.dual_methods.grid_remove()
            self.standard_methods.grid()
        self.battle_hint.set("有 Salute 或「応援する」就点，完成或到 TURN 2 返回"
                             if rotating else "沿用当前队伍，直接点参战 OK，开启 FULL")
        self.panel_rule.set(
            "未满即选 · 4 号开 FULL，3 号入场刷新一次，无应援就开 FULL"
            if rotating else "优先 1 人 HP ≥ 90%  ·  1–2 人 ≥ 50%    3–4 人 ≥ 70%    5 人起 ≥ 90%"
            if self.follow_tiers.get()
            else "取刷新后首个可确认的未满房间，不设置 HP 门槛"
        )
        self.current_water.configure(state="normal" if not rotating and water.FILE.is_file() else "disabled")
        self.cutin_choice.configure(state="disabled" if rotating else "normal")
        if self.backend.get() == "cdp":
            self.subtitle.set("双 Boss 低血量   /   后台 CDP" if rotating else "跟随 Finder 当前面板   /   后台 CDP")
            self.start_buttons[3].configure(text=trad("开始双 Boss" if rotating else "开始当前面板"))

    def switch_mode(self):
        cdp = self.backend.get() == "cdp"
        if cdp:
            self.front.grid_remove()
            self.current.grid()
            self.cdp_form.grid()
        else:
            self.current.grid_remove()
            self.cdp_form.grid_remove()
            self.front.grid()
            self.subtitle.set("自动识别列表   /   前台窗口")
            self.start_buttons[3].configure(text=trad("开始参战"))
        self.panel_hint()
        self.chrome_btn.configure(state="normal" if cdp else "disabled")
        if not self.alert:
            self.status.set(
                "请先在游戏内把 Finder 第 4 栏设为 Zero，第 3 栏设为 Hexa"
                if cdp and self.dual_finder.get() else "在游戏内选好副本，先用「只读检查窗口」确认名称"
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
        self.recent_actions.append(row)
        if self.tabs.index("current") == 1 and not self.repaint_pending:
            self.repaint_pending = True
            self.root.after_idle(self.redraw_logs)

    def redraw_logs(self):
        self.repaint_pending = False
        self.refresh_history()

    def toggle_pause(self):
        if not self.running_cdp or self.preset_running or self.runtime.stop_requested or self.alert:
            return
        paused = self.runtime.set_paused(not self.runtime.paused)
        self.pause_btn.configure(text=trad("继续" if paused else "暂停"),
                                 **control_icon(self.pause_btn, "play" if paused else "pause",
                                                "Secondary"))
        self.report(
            "已请求暂停，选下一间房前生效" if paused else "已请求继续，复查后选房"
        )

    def safe_stop(self, *, source="manual"):
        if self.clock.until is not None:
            self.stop_now()
            return
        if self.running_cdp and not self.stop.is_set():
            self.runtime.request_stop("safe", source=source)
            self.pause_btn.configure(state="disabled")
            self.safe_btn.configure(state="disabled")
            self.report("已请求安全停止，处理完当前房间后停止")

    def stop_now(self):
        if self.clock.until is not None:
            self.auto_run = False
            self.clock.pause()
            self.clock.until = None
            self.clock.accumulated = 0
            self.finished = True
            self.request_animated_stop()
            self.lock(bool(self.thread))
            self.report("已取消休息 · 已要求停止" if self.thread else "已取消休息 · 可重新開始")
            return
        if self.thread and not self.stop.is_set():
            self.request_animated_stop()

    def request_animated_stop(self):
        self.runtime.request_stop("now")
        self.mascot_panel.play_stop_effect()

    def simulate_verification(self):
        if not self.thread or not self.runtime.running or self.runtime.stop_requested:
            return
        # Use the same alert presentation as a real verification stop.
        self.bus.put(SimulatedVerification())
        self.request_animated_stop()

    def show_simulated_challenge(self):
        import tkinter as tk
        from tkinter import ttk

        window = tk.Toplevel(self.root)
        window.title("本機驗證模擬")
        window.transient(self.root)
        ttk.Label(window, text="模擬驗證碼 · 僅供停止測試").pack(padx=24, pady=(18, 6))
        ttk.Label(window, text="DEMO 1234", font=(FONT_FAMILY, 18, "bold")).pack(pady=8)
        ttk.Label(window, text="請查看控制台狀態，確認流程已停止。").pack(padx=24, pady=6)
        ttk.Button(window, text="關閉", command=window.destroy).pack(pady=(6, 18))

    def update_summary(self):
        rt = self.runtime
        limit = rt.stats_get("max_battles", 0)
        self.metric.set(
            "本次 "
            + str(rt.stats_get("battles_done", 0))
            + (f" / {limit}" if limit else "")
            + " 场"
            + f" · 累計 {rt.stats_get('total_battles', 0)} 場"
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
        portrait_status = "stopped" if self.alert or rt.stop_requested else (
            "running" if self.thread else "stopped" if rt.finished_at else "idle"
        )
        self.mascot_panel.set_status(portrait_status)
        colors = (C.DANGER_DARK, C.WHITE) if self.alert else (C.SUCCESS, C.SUCCESS_TEXT)
        if colors != getattr(self, "_badge_colors", None):
            self.phase_badge.configure(bg=colors[0], fg=colors[1])
            self._badge_colors = colors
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
            rotating = self.dual_finder.get()
            lines = [
                "将轮换 Finder 第 4 与第 3 栏。\n" + cdp_session.dual.RULE
                if rotating else "将操作专用 Chrome 当前 Finder 面板，不主动换本。",
                self.panel_rule.get(),
                "直接确认参战 OK，不核对队伍。请先选好队伍。参战可能消耗 EP。",
                "有应援就点 Salute／応援する 并返回列表。三场上限后等待并检查 Recent。",
                "Joined 满 3 场时每 30 秒复查，少于 3 场才回 Finder。",
            ]
            if not rotating and self.water_profile.get() and water.FILE.is_file():
                lines.append("仅英文大巴检查 READY 或 FULL，召唤后复查 FA。")
            if not rotating and self.skip_cutin.get():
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
                dual=self.dual_finder.get(),
                tiered=self.follow_tiers.get(),
                water=not self.dual_finder.get() and self.water_profile.get() and water.FILE.is_file(),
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
            opts = path if kind == "preset" else (
                self.options() if kind in ("join", "file", "preview", "diagnose") else None
            )
            if kind == "preset":
                from desk_presets import validate
                validate(opts)
                opts = dict(opts, _skip_cutin=self.skip_cutin.get(), _maximum=self.maximum.get(),
                            _auto_resume=opts["mode"] == "loop" and self.auto_resume.get())
            if self.backend.get() == "cdp" and kind in ("join", "preview", "watch", "diagnose"):
                opts = cdp_session.Config(
                    opts,
                    full=kind == "join",
                    auto_resume=kind == "join" and self.auto_resume.get(),
                    skip_cutin=self.skip_cutin.get() and not self.dual_finder.get(),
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
        self.banner.configure(bg=C.BG, fg=C.INK)
        self.auto_run = (opts["_auto_resume"] if kind == "preset"
                         else isinstance(opts, cdp_session.Config) and opts.auto_resume)
        self.clock.limit = mins * 60
        self.finished = False
        self.preset_running = kind == "preset"
        self.preset_mode = opts["mode"] if self.preset_running else None
        self.running_cdp = self.preset_running or (kind == "join" and isinstance(opts, cdp_session.Config))
        from desk_rules import protection_rules, run_rules
        rules = run_rules(kind, opts, minutes=mins, backend=self.backend.get(),
                          preset=opts if kind == "preset" else None)
        protections = protection_rules(kind, opts, minutes=mins, backend=self.backend.get(),
                                       preset=opts if kind == "preset" else None)
        self.runtime.session_start({
            "record_history": kind in ("join", "preset"),
            "history_mode": "preset" if kind == "preset" else self.backend.get(),
            "max_battles": opts.get("_maximum", 0) if kind == "preset" else (opts.maximum if isinstance(opts, cdp_session.Config) else 0),
            "assist_preset": opts.get("preset") if kind == "preset" else None,
            "rules": rules,
            "protections": protections,
        })
        self.pause_btn.configure(text=trad("暂停"),
                                 **control_icon(self.pause_btn, "pause", "Secondary"))
        self.thread = threading.Thread(
            target=self.worker, args=(kind, opts, path), daemon=True
        )
        self.lock(True)
        self.thread.start()

    def worker(self, kind, options, path):
        from run_lock import InputLease, InputBusy
        emit = self.bus.put
        lease = None
        failed = False
        try:
            if kind == "diagnose":
                from check_local import report_checks
                emit("環境檢查 · 詳細結果請查看日誌")
                report_checks(emit)
                emit("目標辨識 · 開始唯讀檢查")
                kind = "preview"
            if kind == "join":
                lease = InputLease()
                lease.__enter__()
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
            if kind == "preset":
                import gbf_cdp
                from desk_presets import validate
                validate({k: v for k, v in options.items() if not k.startswith("_")})
                values = {k: v for k, v in options.items()
                          if k == "filter_1" or k.startswith(("raid_", "hp_thresholds_")) or k in ("fallback_list_url", "list_scroll_max")}
                _, errors, _ = gbf_cdp.apply_config(values, save=False)
                if errors:
                    raise ValueError(str(errors))
                from desk_rules import protection_rules
                display = self.runtime.snapshot()["options"]
                display["protections"] = protection_rules(
                    kind, options, backend="cdp", minutes=self.clock.limit // 60,
                    preset=options, cfg=gbf_cdp.CFG)
                self.runtime.set_options(display)
                self.clock.start()
                emit("桌面 CDP · 开始所选流程")
                reason = gbf_cdp.run_session({
                    "profile_dir": str(browser.profile_dir()),
                    "keep_chrome": True,
                    "assist_preset": options["preset"],
                    "one_cycle": options["mode"] != "presets",
                    "one_cycle_loop": options["mode"] == "loop",
                    "one_cycle_url": options["one_cycle_url"],
                    "one_cycle_method": options["one_cycle_method"],
                    "auto_resume": options["_auto_resume"],
                    "skip_cutin": options["_skip_cutin"],
                    "max_battles": options["_maximum"],
                }, initialized=True, cycle_clock=self.clock)
                emit(self.runtime.reason or reason)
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
            io = Desktop(self.stop.is_set, self.clock, runtime=getattr(self, "runtime", None))
            io.idle_enabled = kind == "join"
            io.idle_notice = emit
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
            def completed():
                self.runtime.battle_completed()
                return False
            run_session(io, options, emit, after_join=completed)
        except InputBusy as e:
            failed = True
            emit(str(e))
        except VerificationRequired:
            failed = True
            self.stop.set()
            emit(VerificationRequired())
        except Unsafe as e:
            failed = not self.stop.is_set()
            emit("已停止 · " + str(e))
        except (ConnectionError, TimeoutError):
            failed = True
            emit("已停止 · 专用 Chrome 无响应或断开，无法确认页面，请手动检查")
        except Exception as e:  # noqa: BLE001 - stop the worker and keep private page data out of the UI
            failed = True
            emit(f"已停止 · {type(e).__name__}，未重试")
        finally:
            if lease is not None:
                lease.__exit__(None, None, None)
            if kind in ("join", "timer", "preset"):
                self.clock.pause()
            if kind in ("join", "preset") and failed and self.runtime.running:
                self.runtime.session_finish(phase="error")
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
                if (button is self.safe_btn and self.clock.left() > 0)
                or (on and self.running_cdp and (button is self.safe_btn or not self.preset_running)
                    and not self.stop.is_set())
                else "disabled"
            )
        for c in self.controls + self.start_buttons:
            c.configure(state="disabled" if on else "normal")
        self.chrome_btn.configure(
            state="disabled" if on or self.backend.get() != "cdp" else "normal"
        )
        if not on:
            self.panel_hint()
        self.rest_btn.config(
            state="disabled"
            if self.clock.until is not None and self.clock.left() > 0
            else "normal"
        )

    def check_preset_limit(self):
        # The retreat loop handles its own clock between completed rounds.
        if (self.preset_running and self.preset_mode != "loop" and self.thread and self.runtime.running
                and not self.stop.is_set() and not self.runtime.stop_requested
                and self.clock.due()):
            self.safe_stop(source="time_limit")
            self.append("已達運行時間上限，等待本輪結束後休息")

    def observe_gold_drops(self):
        if not self.thread and not self.runtime.running and (
            self.gold_observer is None or not self.gold_observer.is_alive()
        ):
            self.gold_observer = threading.Thread(
                target=drops.observe_open_result, args=(self.runtime, self.gold_seen), daemon=True
            )
            self.gold_observer.start()
        self.root.after(3500, self.observe_gold_drops)

    def show_gold_drops(self):
        from tkinter import messagebox

        try:
            total, drops = self.runtime.recent_gold_bricks()
        except (OSError, sqlite3.Error):
            messagebox.showerror("掉落紀錄", "暫時無法讀取本機掉落紀錄。", parent=self.root)
            return
        lines = [f"Gold Brick（ヒヒイロカネ）累計 {total:,} 個"]
        if drops:
            lines.extend(("", "最近 30 筆"))
            lines.extend(
                f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(when))}  ×{quantity}"
                for when, quantity in drops
            )
        messagebox.showinfo("掉落紀錄", "\n".join(lines), parent=self.root)

    def tick(self):
        if (
            os.name == "nt"
            and (self.thread or self.clock.until is not None)
            and ctypes.windll.user32.GetAsyncKeyState(0x77) & 0x8001
        ):
            self.stop_now()
        self.check_preset_limit()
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
                if (self.preset_running and not self.stop.is_set() and not self.alert
                        and self.clock.elapsed() >= self.clock.limit and self.clock.until is None):
                    self.clock.rest()
                    self.finished = False
                self.preset_running = False
                self.preset_mode = None
                if self.runtime.running:
                    self.runtime.session_finish()
                self.pause_btn.configure(text=trad("暂停"),
                                 **control_icon(self.pause_btn, "pause", "Secondary"))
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
                self.banner.configure(bg=C.DANGER_DARK, fg=C.WHITE)
                self.status.set(str(msg))
                self.append(str(msg))
                self.root.bell()
                alert_async()
                if isinstance(msg, SimulatedVerification):
                    self.show_simulated_challenge()
                continue
            if self.alert:
                continue
            self.status.set(msg if len(msg) <= 70 else msg[:62] + "… 详见日志")
            if "秒后检查" not in msg:
                self.append(msg)
        cycle_resting = self.preset_mode == "loop" and self.auto_run and self.clock.until is not None
        if self.cycle_resting != cycle_resting:
            self.cycle_resting = cycle_resting
            self.refresh_history()
            if not cycle_resting and self.thread and not self.runtime.stop_requested:
                self.rest_btn.config(state="normal")
                self.status.set("定时休息结束 · 继续原关卡循环")
        if self.clock.until is not None:
            self.label.set("剩余休息时间")
            self.timing.set(mmss(math.ceil(self.clock.left())))
            if self.clock.left() > 0:
                if not self.alert:
                    resume = self.auto_run and not self.stop.is_set() and not self.runtime.stop_requested
                    how = "结束后手动继续"
                    if resume:
                        how = ("结束后复查结算并继续原关卡 · F8 取消" if self.preset_mode == "loop"
                               else "结束后复查原面板并继续 · F8 取消")
                    self.status.set(
                        f"休息中 · 本次 {self.clock.last_minutes} 分钟 · {how}"
                    )
                self.rest_btn.config(state="disabled")
                if self.safe_btn.instate(["disabled"]):
                    self.safe_btn.state(["!disabled"])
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
        if self.tabs.select() == str(self.status_tab):
            self.status_view.update(self.runtime.snapshot())
        if self.tabs.select() == str(self.rules_tab):
            self.rules_view.update(self.runtime.snapshot())
        can_simulate = bool(self.thread and self.runtime.running and not self.runtime.stop_requested)
        if self.simulate_btn.instate(["disabled"]) == can_simulate:
            self.simulate_btn.state(["!disabled" if can_simulate else "disabled"])
        self.update_summary()
        gold_label = f"掉落紀錄 · Gold Brick ×{self.runtime.gold_total():,}"
        if self.gold_drop_label.get() != gold_label:
            self.gold_drop_label.set(gold_label)
        self.root.after(100, self.tick)

    def close(self):
        self.stop.set()
        self.root.destroy()


def main():
    ap = argparse.ArgumentParser(description="GBF 救援助手。命令行仅支持离线检查。")
    ap.add_argument("--check-report", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--inspect", nargs="+", type=Path)
    ap.add_argument("--raid", default="pbhl")
    ns = ap.parse_args()
    if ns.check_report:
        import traceback
        from check_local import main as check

        with ns.check_report.open("w", encoding="utf-8") as report:
            try:
                check(lambda line: print(line, file=report, flush=True))
            except Exception:
                traceback.print_exc(file=report)
                return 1
            print("PASS", file=report)
        return 0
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

    load_ui_fonts()
    root = tk.Tk()
    Desk(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
