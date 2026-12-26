"""Live Raid Desk status cards backed by the shared runtime snapshot."""
from desk_theme import Palette as C, FONT_FAMILY
from desk_language import trad
import math
import sqlite3
from tkinter import ttk
import tkinter as tk
import time


def duration(seconds):
    seconds = max(0, int(seconds or 0))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours} 小時 " if hours else "") + (f"{minutes} 分 " if minutes else "") + f"{seconds} 秒"


def candidate(value):
    if not isinstance(value, dict):
        return str(value) if value else "—"
    parts = []
    for key, label in (("i", "#"), ("count", "人數 "), ("hp", "HP "), ("time", "剩 "), ("request", "")):
        if value.get(key) is not None:
            parts.append(label + str(value[key]) + ("%" if key == "hp" else ""))
    return " · ".join(parts) or "—"


def action(value):
    if isinstance(value, dict):
        return " ".join(str(x) for x in (value.get("t") or value.get("time"), value.get("a") or value.get("action") or value.get("text")) if x) or "—"
    return str(value) if value else "—"


def status_values(snapshot):
    s, t, options = (snapshot.get(k) or {} for k in ("session", "stats", "options"))
    now = snapshot.get("now", time.time())
    running = s.get("running")
    phase = s.get("phase_label") or "閒置"
    phase += "（" + duration(now - s["phase_since"]) + "）" if s.get("phase_since") else ""
    run = ("停止中" if s.get("stop_requested") else "已暫停" if s.get("paused") else "執行中") if running else ("異常結束" if s.get("phase") == "error" else "已停止" if s.get("started_at") else "尚未執行")
    preset = options.get("assist_preset")
    preset = f"救援設定 {preset}" if preset in (1, 2, 3, 4) else "—"
    rest = max(0, math.ceil(t["rest_until"] - now)) if t.get("rest_until") else t.get("rest_remaining")
    error = t.get("last_error")
    started = s.get("started_at")
    elapsed = duration((s.get("finished_at") or now) - started) if started else "—"
    return [
        phase, preset, run, f'{t.get("battles_done", 0)} / {t.get("max_battles") or "不限"}',
        str(t.get("turn") or "—"), candidate(t.get("candidate")), f'{t.get("cards_seen", 0)} 張',
        f'{t.get("polls_last", 0)} / {t.get("text_reads_last", 0)} 次',
        f'{t.get("anim_skips_last", 0)} 次', duration(rest) if rest is not None else "—",
        f'{t.get("error_streak", 0)} / {t.get("offpage_streak", 0)}',
        action(t.get("last_action")),
        " ".join(str(error.get(k) or "") for k in ("time", "text")).strip() if isinstance(error, dict) else str(error or "—"),
        elapsed,
        f'{t.get("total_battles", 0)} 場',
        duration(t.get('total_run_seconds', 0)) + (
            ' · ' + t['history_error'] if t.get('history_error') else ''),
    ]


class StatusView:
    def __init__(self, parent, recent_runs):
        self.parent = parent
        self.recent_runs = recent_runs
        parent.columnconfigure(tuple(range(4)), weight=1, uniform="status")
        tk.Label(parent, text="執行狀態", bg=C.BG, fg=C.INK, font=(FONT_FAMILY, 15, "bold")).grid(row=0, column=0, columnspan=4, sticky="w", padx=16, pady=(16, 8))
        labels = ("階段", "救援設定", "執行狀態", "本次場數 / 上限", "目前回合", "目前候選卡", "本場掃描卡片", "上一場輪詢 / innerText", "上一場長動畫跳過", "休息倒數", "連續異常 / 離開 GBF 分頁", "最近動作", "最近錯誤", "本次執行時間", "累計場數（跨次保存）", "累計運行時間（不含暫停與休息）")
        self.values = []
        for i, label in enumerate(labels):
            row, col = (1 + i // 4, i % 4) if i < 11 else (4 + i - 11, 0)
            card = tk.Frame(parent, bg=C.SURFACE, highlightbackground=C.LINE, highlightthickness=1)
            card.grid(row=row, column=col, columnspan=4 if i >= 11 else 1, sticky="nsew", padx=6, pady=5)
            tk.Label(card, text=label, bg=C.SURFACE, fg=C.MUTED, anchor="w").pack(fill="x", padx=10, pady=(7, 2))
            value = tk.StringVar(value="—")
            tk.Label(card, textvariable=value, bg=C.SURFACE, fg=C.INK, anchor="w", justify="left", wraplength=900 if i >= 11 else 200, font=(FONT_FAMILY, 11, "bold")).pack(fill="x", padx=10, pady=(0, 8))
            self.values.append(value)

        ttk.Button(parent, text="最近 20 次執行", command=self.show_history).grid(
            row=0, column=2, columnspan=2, sticky="e", padx=16, pady=(16, 8))

    def show_history(self):
        from tkinter import messagebox

        try:
            rows, active_id = self.recent_runs()
        except (sqlite3.Error, OSError):
            messagebox.showerror("執行紀錄", "讀取失敗，請檢查本機記錄檔。", parent=self.parent)
            return
        if not rows:
            messagebox.showinfo("執行紀錄", "目前沒有執行紀錄。", parent=self.parent)
            return
        window = tk.Toplevel(self.parent)
        window.title("最近 20 次執行")
        window.transient(self.parent.winfo_toplevel())
        columns = ("開始時間", "模式", "場數", "有效運行時間", "結果")
        table = ttk.Treeview(window, columns=columns, show="headings", height=min(12, len(rows)))
        scrollbar = ttk.Scrollbar(window, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        for column, width in zip(columns, (160, 115, 60, 125, 130)):
            table.heading(column, text=column)
            table.column(column, width=width, anchor="center")
        modes = {"cdp": "背景 CDP", "desktop": "前台窗口", "preset": "救援設定",
                 "cdp-cli": "CDP 命令列", "desktop-cli": "前台命令列"}
        outcomes = {"error": "異常停止", "manual": "手動停止", "limit": "達到場數上限",
                    "completed": "流程結束"}
        for run_id, started, mode, battles, seconds, outcome in rows:
            date = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)) if started else "未知"
            pending = "執行中" if run_id == active_id else "未記錄結束" if started else "未知"
            table.insert("", "end", values=(
                date, modes.get(mode, "未知"), battles, duration(seconds),
                outcomes.get(outcome, pending)))
        scrollbar.pack(side="right", fill="y")
        table.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)

    def update(self, snapshot):
        for variable, value in zip(self.values, status_values(snapshot)):
            value = trad(value)
            if variable.get() != value:
                variable.set(value)
