"""Read-only descriptions of the settings captured for a desktop run."""

from desk_language import DisplayVar, trad
from desk_theme import Palette as C
from cdp_engine.idle import IDLE_MIN_SECONDS, IDLE_MAX_SECONDS
from gbf_config import CYCLE_METHODS
import time


def idle_line(stats, *, running, now=None):
    sample = stats.get("idle_observation") if running else None
    if not sample:
        return "靜止監測 · 目前未計時"
    now = time.monotonic() if now is None else now
    elapsed = max(0, now - sample["since"])
    limit = sample["limit"]
    return (f"靜止監測 · 門檻 {limit:.1f} 秒 · 已過 {elapsed:.1f} 秒"
            f" · 剩餘 {max(0, limit - elapsed):.1f} 秒")


def observation_lines(stats, *, now=None):
    now = time.monotonic() if now is None else now
    wait = stats.get("wait_observation")
    click = stats.get("click_observation")
    if wait and wait.get("status") == "waiting":
        remaining = max(0, wait["seconds"] - (now - wait["started"]))
        delay = f'等待中 · 本次 {wait["seconds"]:.3f} 秒 · 剩餘 {remaining:.3f} 秒'
    elif wait:
        delay = f'上次等待 · 設定 {wait["seconds"]:.3f} 秒 · 經過 {wait.get("elapsed", 0):.3f} 秒'
    else:
        delay = "尚無等待紀錄"
    if click:
        offset = f'上次點擊偏移 · X {click["dx"]:+g} / Y {click["dy"]:+g} px · 範圍 ±{click["radius"]} px'
    else:
        offset = "尚無點擊紀錄"
    return delay, offset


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
            if n == 1 and not preset.get("filter_1"):
                rows.append(("選房規則", "設定 1 · 取第一張卡，不篩選名稱、人數及 HP"))
            else:
                rows.append(("救援目標", preset.get(f"raid_{n}") or f"設定 {n}"))
                rows.append(("人數／HP 門檻", " · ".join(
                    f"{count} 人基準 → {hp}%" for count, hp in preset[f"hp_thresholds_{n}"])))
        else:
            rows.append(("流程", "執行一輪" if preset["mode"] == "once" else "迴圈執行"))
            rows.append(("戰鬥方式", CYCLE_METHODS[preset.get("one_cycle_method", "full")]))
            if preset["mode"] == "loop":
                rows.append(("定時休息後續行", "複查本場結算後繼續原關卡"
                             if preset.get("_auto_resume") else "關閉，需手動繼續"))
        if preset["mode"] == "presets":
            rows.append(("捲動上限", str(preset["list_scroll_max"])))
    game = getattr(options, "game", options)
    if kind in ("join", "preview") and getattr(game, "dual", False) is True:
        from cdp_engine.dual import RULE
        rows.extend([("選房規則", "雙 Boss · Finder 4 ↔ 3 · 未滿 6 人"),
                     ("人數／HP 門檻", RULE),
                     ("戰鬥方式", "沿用目前編成，應援完成或到 TURN 2 回到 Finder"),
                     ("三場上限等待", f"{game.max3_rest[0]}–{game.max3_rest[1]} 秒"),
                     ("列表捲動上限", str(game.list_scroll_max))])
    elif kind in ("join", "preview") and hasattr(game, "tiered"):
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


def protection_rules(kind, options, *, backend, minutes, preset=None, cfg=None):
    """Describe protections used by this run; never change their settings."""
    rows = []
    if kind in ("join", "preset"):
        cycle = kind == "preset" and (preset or {}).get("mode") in ("once", "loop")
        method = preset.get("one_cycle_method", "full") if cycle else "full"
        rotating = kind == "join" and getattr(getattr(options, "game", options), "dual", False) is True
        if rotating:
            rows.extend([("雙 Boss 入場", "第 4 欄開 FULL，第 3 欄先重新整理一次，沒有應援就開 FULL"),
                         ("應援優先", "看到 Salute 或「応援する」按一次，確認彈窗關閉就回 Finder")])
        elif method == "full":
            rows.append(("全局戰鬥刷新", "進本後 30% 機率刷新 1 次；TURN 1 FULL 後隨機 10–15 秒刷新 1 次"))
        elif method == "attack":
            rows.append(("直接攻擊", "每回合按一次 ATTACK，不檢查或切換 FULL"))
            rows.append(("攻擊後刷新", "仍在同場同回合就立即重新整理一次。出現 Next 或彈窗時略過刷新"))
            rows.append(("未擊倒時", "確認新回合後繼續攻擊，直到本場結算"))
            rows.append(("結算獎勵", "依序按下 EXP Gained 與 Event Items 的 OK，確認彈窗關閉後才計入場數"))
        else:
            rows.append(("直接攻擊", "TURN 1 按一次 ATTACK，不開 FULL，不重按"))
            rows.append(("未擊倒時", "確認 TURN 2 後撤退"))
        if not rotating:
            rows.append(("靜止刷新", f"{IDLE_MIN_SECONDS}–{IDLE_MAX_SECONDS} 秒 · 畫面變化後重新計時"))
        if kind == "preset":
            if cfg is None:
                from gbf_config import defaults
                cfg = defaults()
            rows.append(("等待回合", f"{cfg['battle_turn_wait']:g} 秒"))
            if cycle:
                rows.append(("回合處理中", "確認本場英日文提示和唯一可點的 OK 後，按一次並等待恢復"))
                if method == "full":
                    rows.extend([
                        ("TURN 2 重新整理後", "先等 45 秒 · 未就緒時繼續監測靜止門檻"),
                        ("卡死恢復", "此階段最多刷新 1 次 · 新頁載入後再等 45 秒"),
                    ])
                if method != "attack":
                    rows.append(("撤退逾時", "選單 30 秒 · 確認視窗 10 秒 · 等待撤退完成 20 秒"))
                    rows.append(("撤退確認", "同一場的原按鈕持續可點 2 秒才補點一次，Next 只按一次"))
            else:
                lo, hi = cfg["max3_rest"]
                rows.extend([
                    ("連續異常", f"{cfg['max_consecutive_errors']} 次後停止"),
                    ("離開遊戲頁", f"連續 {cfg['max_consecutive_offpage']} 次後停止"),
                    ("重連失敗", f"連續 {cfg['max_consecutive_rebind']} 次後停止"),
                    ("三場上限等待", f"{lo:g}–{hi:g} 秒"),
                ])
        rows.append(("時間上限", f"{minutes} 分鐘"))
        limit = (preset or {}).get("_maximum", getattr(options, "maximum", 0))
        if kind == "preset" or backend == "cdp":
            rows.append(("場數上限", "1" if (preset or {}).get("mode") == "once" else str(limit or "不限")))
        rows.append(("立即停止", "F8 中止工具操作，遊戲 FULL 可能繼續"))
    if kind in ("join", "preset", "preview", "watch"):
        rows.append(("驗證提示", "偵測後停止，需手動處理並重新啟動"))
    game = getattr(options, "game", options)
    bounds = getattr(game, "max3_rest", None)
    if bounds is None and hasattr(game, "japanese"):
        bounds = game.japanese.max3_rest
    if kind in ("join", "preview") and bounds:
        rows.append(("三場上限等待", f"{bounds[0]}–{bounds[1]} 秒"))
    if kind == "join" and backend == "cdp":
        rows.extend([
            ("入場確認", "點擊前重新核對頁面；入場結果不明時不重送"),
            ("異常恢復", "最多 1 次，核實完成一場後重設"),
            ("Recent 滿 3 場", "每 30 秒複查一次"),
            ("安全停止", "下次選房前停止，已送出的入場請求仍需核對"),
        ])
        if hasattr(options, "unclaimed_every"):
            interval = options.unclaimed_every
            cleanup = ("關閉" if not options.cleanup else
                       "僅啟動時" if interval == 0 else f"每 {interval} 場，單次最多 {options.unclaimed_max} 件")
            rows.append(("未確認戰鬥處理", cleanup))
    elif kind == "join" and backend != "cdp":
        rows.append(("前台視窗", "失焦、移動、遮擋或畫面變更時取消操作"))
    return rows


class RulesView:
    def __init__(self, parent):
        import tkinter as tk
        from tkinter import ttk

        self.phase = DisplayVar(value="尚未執行")
        self.wait_line = DisplayVar(value="尚無等待紀錄")
        self.click_line = DisplayVar(value="尚無點擊紀錄")
        self.idle_line = DisplayVar(value="靜止監測 · 目前未計時")
        live = tk.Frame(parent, bg=C.SURFACE, highlightbackground=C.LINE, highlightthickness=1)
        live.pack(fill="x", padx=16, pady=(12, 0))
        for variable in (self.idle_line, self.wait_line, self.click_line):
            tk.Label(live, textvariable=variable, bg=C.SURFACE, fg=C.INK, anchor="w",
                     wraplength=550, justify="left").pack(fill="x", padx=10, pady=3)
        body_frame = tk.Frame(parent, bg=C.SURFACE)
        self.body = tk.Text(body_frame, height=16, wrap="word", bd=0, padx=14, pady=12,
                            bg=C.SURFACE, fg=C.INK, state="disabled")
        ttk.Label(parent, textvariable=self.phase).pack(anchor="w", padx=16, pady=12)
        scrollbar = ttk.Scrollbar(body_frame, orient="vertical", command=self.body.yview)
        scrollbar.pack(side="right", fill="y")
        self.body.configure(yscrollcommand=scrollbar.set)
        self.body.pack(side="left", fill="both", expand=True)
        body_frame.pack(fill="both", expand=True, padx=16)
        self.last = None

    def update(self, snapshot):
        session = snapshot.get("session") or {}
        running = bool(session.get("running"))
        phase = session.get("phase_label") or "閒置"
        self.phase.set(f"目前階段 · {phase}" if running else "上次執行設定" if session.get("started_at") else "目前未執行")
        rows = (snapshot.get("options") or {}).get("rules") or []
        stats = snapshot.get("stats") or {}
        self.idle_line.set(idle_line(stats, running=running))
        delay, offset = observation_lines(stats)
        self.wait_line.set(delay)
        self.click_line.set(offset)
        live = [(label, stats[key]) for key, label in (("active_target", "已確認目標"), ("active_action", "戰鬥方式")) if stats.get(key)]
        protections = (snapshot.get("options") or {}).get("protections") or []
        keys = {key for key, _ in protections}
        details = [(k, v) for k, v in [*live, *rows]
                   if k not in keys and not (k == "運行時間上限" and "時間上限" in keys)]
        lines = []
        for title, items in (("防呆保護", protections), ("執行設定", details)):
            if items:
                lines.append(title)
                lines.extend(f"{trad(k)}　{trad(v)}" for k, v in items)
        content = "\n".join(lines) or "啟動流程後會顯示本次採用的規則。"
        if content != self.last:
            self.body.configure(state="normal")
            position = self.body.yview()[0]
            self.body.delete("1.0", "end")
            self.body.insert("1.0", content)
            self.body.yview_moveto(position)
            self.body.configure(state="disabled")
            self.last = content
