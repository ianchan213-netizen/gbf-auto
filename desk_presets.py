"""Native Raid Desk editor for CDP presets and one-cycle mode."""
from desk_theme import Palette as C, FONT_FAMILY, control_icon
from desk_language import DisplayVar, trad
import json
import os
import tempfile
from pathlib import Path

from gbf_config import CYCLE_METHODS, DEFAULTS, coerce


def path():
    root = os.environ.get("LOCALAPPDATA") or Path.home() / ".config"
    return Path(root) / "GBF-RaidDesk" / "raid-presets.json"


def defaults():
    return {
        "version": 1, "filter_1": False,
        **{f"raid_{n}": DEFAULTS.get(f"raid_{n}", "") for n in range(1, 5)},
        **{f"hp_thresholds_{n}": [list(r) for r in DEFAULTS[f"hp_thresholds_{n}"]]
           for n in range(1, 5)},
        "one_cycle_url": "", "one_cycle_method": "full", "preset": 1, "mode": "presets",
        "fallback_list_url": DEFAULTS["fallback_list_url"],
        "list_scroll_max": DEFAULTS["list_scroll_max"],
    }


def validate(data):
    if not isinstance(data, dict) or set(data) != set(defaults()) or data["version"] != 1:
        raise ValueError("救援设置格式无效")
    if type(data["filter_1"]) is not bool or type(data["preset"]) is not int or not 1 <= data["preset"] <= 4:
        raise ValueError("救援设置编号无效")
    if data["mode"] not in ("presets", "once", "loop") or not isinstance(data["one_cycle_url"], str):
        raise ValueError("执行模式无效")
    if not isinstance(data["one_cycle_method"], str) or data["one_cycle_method"] not in CYCLE_METHODS:
        raise ValueError("戰鬥方式無效")
    for n in range(1, 5):
        if not isinstance(data[f"raid_{n}"], str):
            raise ValueError(f"设置 {n} 的名称无效")
        rows, error = coerce(f"hp_thresholds_{n}", data[f"hp_thresholds_{n}"])
        if error:
            raise ValueError(f"设置 {n} · {error}")
        if any(count < 1 or hp < 0 or hp > 100 for count, hp in rows) or any(
            a[0] >= b[0] for a, b in zip(rows, rows[1:])
        ):
            raise ValueError(f"设置 {n} · 人数上限须递增，HP 须为 0–100")
    if not isinstance(data["fallback_list_url"], str) or type(data["list_scroll_max"]) is not int or not 0 <= data["list_scroll_max"] <= 50:
        raise ValueError("最多捲動次數須為 0–50")
    if data["fallback_list_url"]:
        from cdp_engine.browser import official
        if not official(data["fallback_list_url"]):
            raise ValueError("後備列表網址須為官方 GBF 網址")
    if data["mode"] != "presets":
        from gbf_cdp import normalize_one_cycle_url
        if not normalize_one_cycle_url(data["one_cycle_url"]):
            raise ValueError("请输入有效的 GBF supporter 目标网址")
    return data


def load():
    try:
        saved = json.loads(path().read_text(encoding="utf-8"))
        return validate({**defaults(), **saved})
    except (OSError, ValueError, TypeError):
        return defaults()


def save(data):
    validate(data)
    dest = path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(name, dest)
    finally:
        Path(name).unlink(missing_ok=True)


MODES = {trad(k): v for k, v in {"救援循环": "presets", "执行一轮": "once", "循环执行": "loop"}.items()}
METHOD_HINTS = {
    "full": "開啟 FULL AUTO，進入 TURN 2 後撤退。請自行選擇助戰召喚石。",
    "attack": "每回合按一次 ATTACK 後立即重新整理。結算時確認經驗值與活動獎勵的 OK。不檢查或切換 FULL，也不撤退。",
    "attack_retreat": "只按一次 ATTACK。進入 TURN 2 後撤退，已打完則直接結算。",
}


def configure_styles(style):
    style.configure("RaidCard.TFrame", background=C.SURFACE, bordercolor=C.LINE)
    style.configure("RaidSection.TFrame", background=C.SURFACE, bordercolor=C.LINE,
                    relief="solid", borderwidth=1)
    style.configure("RaidTitle.TLabel", background=C.SURFACE, foreground=C.INK, font=(FONT_FAMILY, 13, "bold"))
    style.configure("RaidLabel.TLabel", background=C.SURFACE, foreground=C.INK, font=(FONT_FAMILY, 11, "bold"))
    style.configure("RaidHint.TLabel", background=C.SURFACE, foreground=C.MUTED, font=(FONT_FAMILY, 10))


class PresetEditor:
    def __init__(self, desk, parent):
        import tkinter as tk
        from tkinter import ttk
        self.desk = desk
        self.data = load()
        self.number = self.data["preset"]
        self.selected = tk.StringVar(value=str(self.number))
        self.names = {n: tk.StringVar(value=self.data[f"raid_{n}"]) for n in range(1, 5)}
        self.filter_first = tk.BooleanVar(value=self.data["filter_1"])
        self.mode = tk.StringVar(value=next(k for k, v in MODES.items() if v == self.data["mode"]))
        self.url = tk.StringVar(value=self.data["one_cycle_url"])
        self.method = tk.StringVar(value=self.data["one_cycle_method"])
        self.fallback = tk.StringVar(value=self.data["fallback_list_url"])
        self.scroll_max = tk.StringVar(value=str(self.data["list_scroll_max"]))
        self.note = DisplayVar(value=METHOD_HINTS[self.method.get()])
        style = ttk.Style(parent)
        configure_styles(style)
        outer = ttk.Frame(parent)
        outer.pack(fill="both", expand=True)
        canvas = tk.Canvas(outer, bg=C.BG, highlightthickness=0)
        scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        body = ttk.Frame(canvas, padding=12)
        item = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(item, width=e.width))
        target = ttk.Frame(body, style="RaidSection.TFrame", padding=16)
        target.pack(fill="x", pady=(0, 12))
        ttk.Label(target, text="目標", style="RaidTitle.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Separator(target).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 12))
        for col, n in enumerate((2, 3, 4)):
            target.columnconfigure(col, weight=1, uniform="targets")
            box = ttk.Frame(target, style="RaidCard.TFrame")
            box.grid(row=2, column=col, sticky="nsew", padx=(0, 10 if col < 2 else 0))
            ttk.Label(box, text=f"救援設定 {n} Raid 名稱", style="RaidLabel.TLabel").pack(anchor="w")
            ttk.Entry(box, textvariable=self.names[n]).pack(fill="x", pady=5)
            ttk.Label(box, text="卡片名稱包含此文字即可。", style="RaidHint.TLabel", wraplength=220).pack(anchor="w")
        extra = ttk.Frame(target, style="RaidCard.TFrame")
        extra.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(14, 0))
        ttk.Checkbutton(extra, text="設定 1 啟用名稱及門檻篩選", variable=self.filter_first).pack(anchor="w")
        ttk.Entry(extra, textvariable=self.names[1]).pack(fill="x", pady=4)
        ttk.Label(extra, text="設定 1 未啟用篩選時直接選第一張。", style="RaidHint.TLabel").pack(anchor="w")
        ttk.Label(extra, text="後備列表網址", style="RaidLabel.TLabel").pack(anchor="w", pady=(10, 0))
        ttk.Entry(extra, textvariable=self.fallback).pack(fill="x", pady=4)
        ttk.Label(extra, text="找不到書籤「本」時使用的官方列表網址。", style="RaidHint.TLabel").pack(anchor="w")
        rules = ttk.Frame(body, style="RaidSection.TFrame", padding=16)
        rules.pack(fill="x", pady=(0, 12))
        rules.columnconfigure(0, weight=2)
        rules.columnconfigure(1, weight=1)
        ttk.Label(rules, text="救援一覽", style="RaidTitle.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Separator(rules).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 12))
        left = ttk.Frame(rules, style="RaidCard.TFrame")
        left.grid(row=2, column=0, sticky="new", padx=(0, 16))
        ttk.Label(left, text="門檻適用設定", style="RaidLabel.TLabel").pack(anchor="w")
        select = ttk.Combobox(left, textvariable=self.selected, state="readonly", values=("1", "2", "3", "4"), width=8)
        select.pack(anchor="w", pady=5)
        select.bind("<<ComboboxSelected>>", self.switch)
        ttk.Label(left, text="HP 門檻（人數上限 / 最低 HP%）", style="RaidLabel.TLabel").pack(anchor="w", pady=(8, 4))
        self.rows_frame = ttk.Frame(left, style="RaidCard.TFrame")
        self.rows_frame.pack(fill="x")
        self.row_vars = []
        ttk.Button(left, text="新增一列", command=lambda: self.add_row()).pack(fill="x", pady=5)
        ttk.Label(left, text="以六人為基準，其他容量按比例換算。各設定可分別編輯。", style="RaidHint.TLabel", wraplength=350).pack(anchor="w")
        right = ttk.Frame(rules, style="RaidCard.TFrame")
        right.grid(row=2, column=1, sticky="new")
        ttk.Label(right, text="最多捲動次數", style="RaidLabel.TLabel").pack(anchor="w")
        ttk.Entry(right, textvariable=self.scroll_max, width=12).pack(anchor="w", pady=5)
        ttk.Label(right, text="設定 2、3、4 找不到候選時，列表最多往下捲幾次。", style="RaidHint.TLabel", wraplength=220).pack(anchor="w")
        mode_frame = ttk.Frame(body, style="RaidSection.TFrame", padding=16)
        mode_frame.pack(fill="x")
        ttk.Label(mode_frame, text="執行方式", style="RaidTitle.TLabel").pack(anchor="w")
        ttk.Combobox(mode_frame, textvariable=self.mode, state="readonly", values=tuple(MODES)).pack(anchor="w", pady=6)
        ttk.Label(mode_frame, text="執行中可查看及編輯，儲存後於下次啟動時使用。", style="RaidHint.TLabel").pack(anchor="w")
        self.show()

    def add_row(self, a="", b=""):
        import tkinter as tk
        from tkinter import ttk
        row = ttk.Frame(self.rows_frame, style="RaidCard.TFrame")
        row.pack(fill="x", pady=2)
        av, bv = tk.StringVar(value=str(a)), tk.StringVar(value=str(b))
        pair = (av, bv, row)
        self.row_vars.append(pair)
        ttk.Entry(row, textvariable=av, width=8).pack(side="left")
        ttk.Label(row, text=" / ", style="RaidHint.TLabel").pack(side="left")
        ttk.Entry(row, textvariable=bv, width=8).pack(side="left")
        def remove():
            self.row_vars.remove(pair)
            row.destroy()
        ttk.Button(row, text="刪除", command=remove, width=5).pack(side="left", padx=5)

    def build_actions(self, frame):
        from tkinter import ttk
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text="循環目標網址", style="RaidCardBody.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8))
        entry = ttk.Entry(frame, textvariable=self.url)
        entry.grid(row=0, column=1, sticky="ew")
        ttk.Label(frame, text="戰鬥方式", style="RaidCardBody.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 8))
        methods = ttk.Frame(frame, style="RaidCardBody.TFrame")
        methods.grid(row=1, column=1, sticky="ew", pady=(4, 0))
        for key, label in CYCLE_METHODS.items():
            option = ttk.Radiobutton(methods, text=label, value=key, variable=self.method,
                                     style="RaidCard.TRadiobutton",
                                     command=lambda: self.note.set(METHOD_HINTS[self.method.get()]))
            option.pack(side="left", padx=(0, 10))
            self.desk.controls.append(option)
        buttons = ttk.Frame(frame, style="RaidCardBody.TFrame")
        buttons.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 1))
        self.desk.controls.append(entry)
        for column, (label, command, icon) in enumerate((
            ("保存设置", self.save, "save"),
            ("执行所选模式", self.start, "play"),
            ("执行一轮", lambda: self.start_cycle("执行一轮"), "loop"),
            ("循环执行", lambda: self.start_cycle("循环执行"), "loop"),
        )):
            buttons.columnconfigure(column, weight=1)
            role = "Primary" if column == 3 else "Quiet"
            button = ttk.Button(buttons, text=label, command=command, style=role + ".TButton",
                                **control_icon(buttons, icon, role))
            button.grid(row=0, column=column, sticky="ew", padx=(0, 4))
            if column > 0:
                self.desk.controls.append(button)
        ttk.Label(frame, textvariable=self.note, style="RaidCardBody.TLabel", wraplength=480).grid(
            row=3, column=0, columnspan=2, sticky="w")

    def show(self):
        for _, _, row in self.row_vars:
            row.destroy()
        self.row_vars.clear()
        for a, b in self.data[f"hp_thresholds_{self.number}"]:
            self.add_row(a, b)

    def capture(self):
        try:
            rows = [[int(a.get()), int(b.get())] for a, b, _ in self.row_vars]
            scroll = int(self.scroll_max.get())
        except ValueError as exc:
            raise ValueError("人數、HP 和捲動次數須為整數") from exc
        for n in range(1, 5):
            self.data[f"raid_{n}"] = self.names[n].get().strip()
        self.data[f"hp_thresholds_{self.number}"] = rows
        self.data.update(filter_1=self.filter_first.get(), one_cycle_url=self.url.get().strip(),
                         one_cycle_method=self.method.get(),
                         fallback_list_url=self.fallback.get().strip(), list_scroll_max=scroll,
                         preset=self.number, mode=MODES[self.mode.get()])

    def switch(self, event=None):
        try:
            self.capture()
        except ValueError as exc:
            self.selected.set(str(self.number))
            self.note.set(str(exc))
            return
        self.number = int(self.selected.get())
        self.show()

    def save(self):
        try:
            self.capture()
            save(self.data)
            self.note.set("已保存四组设置")
            return True
        except (ValueError, OSError) as exc:
            self.note.set(str(exc))
            return False

    def start_cycle(self, mode):
        self.mode.set(trad(mode))
        self.start()

    def start(self):
        if self.save():
            self.note.set("正在启动 · 进度及停止原因见「日志」")
            self.desk.begin("preset", dict(self.data))
