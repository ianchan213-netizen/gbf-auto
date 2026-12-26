"""Read-only descriptions of the settings captured for a desktop run."""

from desk_language import trad
from desk_theme import Palette as C


def run_rules(kind, options, *, minutes, backend, preset=None):
    rows = [("執行模式", {
        "join": "自動參戰", "preview": "唯讀檢查", "watch": "驗證監測",
        "preset": "救援設定流程", "timer": "本機計時", "open": "開啟瀏覽器",
        "file": "截圖檢查",
    }.get(kind, kind)), ("介面", "背景 CDP" if backend == "cdp" else "前台窗口")]
    if kind in ("join", "preset", "timer"):
        rows.append(("運行時間上限", f"{minutes} 分鐘"))
    if preset is not None:
        if preset["mode"] == "presets":
            n = preset["preset"]
            rows.append(("救援目標", preset.get(f"raid_{n}") or f"設定 {n}"))
            rows.append(("人數／HP 門檻", " · ".join(
                f"{count} 人基準 → {hp}%" for count, hp in preset[f"hp_thresholds_{n}"])))
        else:
            rows.append(("流程", "單次撤退" if preset["mode"] == "once" else "循環撤退"))
        rows.append(("捲動上限", str(preset["list_scroll_max"])))
    game = getattr(options, "game", options)
    if kind in ("join", "preview") and hasattr(game, "tiered"):
        rows.extend([("選房規則", "依人數分檔檢查 HP" if game.tiered else "首個可確認的未滿房間"),
                     ("水隊檢查", "開啟" if game.water else "關閉"),
                     ("三場上限等待", f"{game.max3_rest[0]}–{game.max3_rest[1]} 秒"),
                     ("列表捲動上限", str(game.list_scroll_max))])
        if game.tiered:
            rows.append(("人數／HP 門檻", "1–2 人 ≥ 50% · 3–4 人 ≥ 70% · 5 人起 ≥ 90%，優先 1 人且 HP ≥ 90%"))
    elif kind in ("join", "preview") and hasattr(game, "english"):
        rows.extend([("英文目標", game.english.profile.get("title", "—")),
                     ("最低 HP", f'{game.english.profile.get("min_hp", 0)}%'),
                     ("火隊核對", "開啟" if game.english.fire else "關閉"),
                     ("列表刷新", "開啟" if game.english.refresh else "關閉")])
    if hasattr(options, "maximum") and kind == "join":
        rows.extend([("場數上限", str(options.maximum or "不限")),
                     ("未確認戰鬥結算", "開啟" if options.cleanup else "關閉"),
                     ("定時休息後續行", "開啟" if options.auto_resume else "關閉"),
                     ("動畫跳過", "開啟" if options.skip_cutin else "關閉")])
    if kind in ("join", "preset", "watch", "preview"):
        rows.append(("驗證提示", "偵測後停止，需手動處理並重新啟動"))
    return rows


class RulesView:
    def __init__(self, parent, simulate):
        import tkinter as tk
        from tkinter import ttk

        self.phase = tk.StringVar(value="尚未執行")
        self.body = tk.Text(parent, height=16, wrap="word", bd=0, padx=14, pady=12,
                            bg=C.SURFACE, fg=C.INK, state="disabled")
        ttk.Label(parent, textvariable=self.phase).pack(anchor="w", padx=16, pady=12)
        self.body.pack(fill="both", expand=True, padx=16)
        self.button = ttk.Button(parent, text=trad("模擬驗證碼並停止"), command=simulate, state="disabled")
        self.button.pack(anchor="w", padx=16, pady=(12, 4))
        ttk.Label(parent, text=trad("僅觸發本機停止與提醒，不會修改遊戲頁面。"), wraplength=540).pack(anchor="w", padx=16, pady=(0, 12))
        self.last = None

    def update(self, snapshot):
        session = snapshot.get("session") or {}
        running = bool(session.get("running"))
        phase = session.get("phase_label") or "閒置"
        self.phase.set(trad(f"目前階段 · {phase}" if running else "目前未執行"))
        self.button.configure(state="normal" if running and not session.get("stop_requested") else "disabled")
        rows = (snapshot.get("options") or {}).get("rules") or []
        stats = snapshot.get("stats") or {}
        live = [(label, stats[key]) for key, label in (("active_target", "已確認目標"), ("active_action", "戰鬥方式")) if stats.get(key)]
        content = "\n\n".join(f"{trad(label)}\n{trad(value)}" for label, value in [*live, *rows])
        content = content or trad("啟動流程後會顯示本次採用的規則。")
        if content != self.last:
            self.body.configure(state="normal")
            self.body.delete("1.0", "end")
            self.body.insert("1.0", content)
            self.body.configure(state="disabled")
            self.last = content
