"""Opt-in Finder rotation for two low-HP six-player raids."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
import unicodedata

from raid_session import Stalled, ep_notice, is_finder
from raid_vision import Unsafe

from . import rewards
from .battle import battle_page, salute_if_present
from .entry import confirm_entry
from .page import ASSIST, TargetChanged, loading, supporter
from .siete import Siete


@dataclass(frozen=True)
class Boss:
    slot: int
    name: str
    japanese: str
    maximum_hp: int

    def matches(self, title):
        name = unicodedata.normalize("NFKC", title or "").strip().casefold()
        name = re.sub(r"^lv(?:l)?\.?\s*\d+\s*", "", name)
        name = re.sub(r"\s*\(impossible\)$", "", name)
        return name in (self.name.casefold(), self.japanese) or (
            self.slot == 4 and name == "dark rupture zero"
        )

    def eligible(self, row):
        hp, count = row.get("hp"), row.get("count")
        return (self.matches(row.get("name")) and row.get("capacity") == 6
                and type(count) is int and 0 < count < 6
                and type(hp) in (float, int) and 0 < hp <= self.maximum_hp
                and bool(row.get("key")) and not row.get("joined")
                and not re.fullmatch(r"(?:00:)?00:00", row.get("time") or ""))


ZERO = Boss(4, "Dark Rapture Zero", "ダーク・ラプチャー・ゼロ", 20)
HEXA = Boss(3, "Hexachromatic Hierarch", "天元たる六色の理", 40)
RULE = "④ Dark Rapture Zero ≤ 20%  ·  ③ Hexachromatic Hierarch ≤ 40%"


def _finder(state):
    text = " ".join(state["text"].split())
    return (state["url"] == ASSIST and state.get("panelVisible")
            and not any(state.get(k) for k in ("ok", "dialog", "done", "busy"))
            and (is_finder(text) or ("救援依頼一覧" in text and "救援検索" in text)))


def identify(state):
    """A switching tab can light up while the old cards are still present."""
    if not _finder(state) or not state.get("targets"):
        return None
    for boss in (ZERO, HEXA):
        if (state.get("slot") in (None, boss.slot)
                and all(boss.matches(t) for t in state["targets"])
                and all(c == 6 for c in state.get("capacities", ()))):
            return boss
    return None


def candidate(state, boss):
    if identify(state) != boss:
        return None
    return next((row for row in state["cards"] if row.get("point") and boss.eligible(row)), None)


def recheck(state, boss, row):
    if identify(state) != boss:
        return None
    # Joining players can change the count even during a single CDP round trip.
    hits = [r for r in state["cards"] if r.get("key") == row["key"]]
    if (len(hits) == 1 and boss.eligible(hits[0]) and hits[0]["i"] == row["i"]
            and hits[0]["point"] == row["point"]):
        return hits[0]["point"]
    return None


def wait_list(page):
    modal_reads = 0
    for _ in range(60):
        state = page.state("dual")
        if rewards.return_to_list(page, state, ASSIST):
            continue
        if _finder(state):
            if state.get("slot") == -1:
                raise Unsafe("Finder 面板选中标记不唯一")
            return state
        if state["url"] == ASSIST and (state.get("dialog") or state.get("ok")):
            modal_reads += 1
            if modal_reads >= 18:
                raise Unsafe("Finder 出现未识别的弹窗")
        else:
            modal_reads = 0
        page.sleep(.12)
    raise Stalled("请先打开 Finder / 救援検索，确认第 4 和第 3 栏")


def preview(state, emit):
    if not _finder(state):
        raise Unsafe("请先打开 Finder / 救援検索")
    emit("双 Boss · " + RULE + " · 只读，不切换面板")
    boss = identify(state)
    if not boss:
        emit("当前栏为空或配置不符，请核对第 4 栏和第 3 栏")
        return
    for row in state["cards"] + state.get("below", []):
        match = "达标" if boss.eligible(row) else "跳过"
        hp = row.get("hp")
        emit(f"{boss.name} · 第 {row['i']+1} 行 · {row.get('count')}/6 · "
             f"HP {hp if hp is not None else '?'}% · {match}")


def engage(page, boss, entry_url, emit):
    """One confirmed raid. Salute takes precedence over reload, FULL and TURN 2."""
    expected = entry_url.split("#quest/supporter_raid/", 1)[-1].split("/")[0]
    url = None
    reloaded = None
    full_sent = False
    turn_two = 0
    for _ in range(900):
        page.sleep(.12)
        state = page.state()
        if state["done"]:
            emit("双 Boss · 已进入结算")
            return
        if not battle_page(state):
            if loading(state) or (not url and (supporter(state) or ep_notice(state["text"]))):
                continue
            raise Unsafe("未确认进场，未重复点击")
        if (not re.fullmatch(r"raid(?:_multi)?/" + re.escape(expected) + "/?",
                             state["url"].partition("#")[2])
                or url and url != state["url"]):
            raise Unsafe("战斗编号与参战页不符，未继续")
        url = state["url"]
        if reloaded is not None and state["epoch"] == reloaded:
            continue
        if state.get("salute"):
            if salute_if_present(page, state, emit):
                return
            continue
        if state.get("dialog") or state.get("ok"):
            turn_two = 0
            continue  # Allow a dialog to finish painting. Never press a generic OK.
        turn = state.get("turn")
        if not state.get("epoch"):
            continue
        try:
            if boss == HEXA and reloaded is None:
                # The wipe may happen before the TURN widget is ever painted.
                page.reload(state, joined=True)
                reloaded = state["epoch"]
                emit("Hexachromatic Hierarch · 已进场，刷新一次，等待应援或 FULL")
                continue
            if not turn:
                turn_two = 0
                continue
            if turn >= 2:
                # Let a late wipe popup render on top of the turn indicator.
                turn_two += 1
                if turn_two >= 4:
                    emit(f"{boss.name} · TURN {turn}，返回 Finder")
                    return
                continue
            turn_two = 0
            if state.get("active"):
                full_sent = True
            elif state.get("full") and not full_sent and not state.get("cutin"):
                page.press(state, "full")
                full_sent = True
                emit(f"{boss.name} · 已点 FULL，等待应援或 TURN 2")
        except TargetChanged:
            continue
    raise Unsafe("双 Boss · 未确认应援、TURN 2 或结算，保留战斗页面")


class DualFinder(Siete):
    """Yield to the controller after each scan for stop, rest and capacity checks."""

    def __init__(self, page, options, emit):
        super().__init__(page, options, emit)
        self.expected = None
        self.started = False
        self.scans = 0
        self.last_switch = 0.0
        self.missing_switch = 0

    def prepare(self):
        if not self.started:
            self.wait_list()
            self.emit("双 Boss 搜索 · " + RULE)
            self.started = True

    def wait_list(self):
        return wait_list(self.page)

    def _settled(self):
        expected, self.expected = self.expected, None
        for attempt in range(32):
            state = self.wait_list()
            boss = identify(state)
            if boss and (expected is None or expected == boss.slot):
                return state, boss
            slot = state.get("slot")
            if expected is None and (slot in (1, 2) or (slot is None and state.get("targets"))):
                return state, None
            if (not state.get("targets") and attempt >= 5
                    and (expected is None or slot in (None, expected))):
                return state, None
            self.page.sleep(.06)
        if boss:
            return state, boss  # The game did not switch. Retry from the live panel.
        raise Unsafe("Finder 栏位与副本不符，请设置 4 为 Dark Rapture Zero、3 为 Hexachromatic Hierarch")

    def _switch(self, state, slot):
        point = state.get("switches", {}).get(str(slot))
        if not point:
            self.missing_switch += 1
            if self.missing_switch == 5:
                self.emit(f"等待 Finder 第 {slot} 栏可点击，请保持面板可见")
            if self.missing_switch >= 35:
                raise Unsafe(f"未找到可点击的 Finder 第 {slot} 栏，请确认游戏设置")
            self.page.sleep(.18)
            return
        self.missing_switch = 0

        def locate(current):
            if (not _finder(current) or current.get("targets") != state.get("targets")
                    or current.get("switches", {}).get(str(slot)) != point):
                return None
            active = identify(current)
            if active and candidate(current, active):
                return None
            return point

        # Pace only tab changes. Always recheck for newly arrived matches
        # before leaving this panel. An eligible row never waits on this timer.
        remaining = .45 - (time.monotonic() - self.last_switch)
        if remaining > 0:
            self.page.sleep(remaining)
        self.page.finder_choice(state, locate)
        self.last_switch = time.monotonic()
        self.expected = slot
        self.page.sleep(.065)

    def _enter(self, state, boss, row):
        start = time.perf_counter()
        self.page.finder_choice(state, lambda fresh: recheck(fresh, boss, row))
        elapsed = round((time.perf_counter() - start) * 1000)
        self.emit(f"{boss.name} · 第 {row['i']+1} 行 · {row['count']}/6 · HP {row['hp']:g}%"
                  f" · 达标到点房 {elapsed} ms")
        if self.page.runtime:
            self.page.runtime.stats(candidate={**row, "i": row["i"] + 1})
        entry = confirm_entry(self.page, None, self.emit, time.monotonic,
                              boss.name, current_team=True, fast=True)
        self.emit(f"选房至参战 OK · {round((time.perf_counter() - start)*1000)} ms")
        engage(self.page, boss, entry, self.emit)
        return True

    def one(self):
        requested = self.expected
        state, boss = self._settled()
        slot = boss.slot if boss else state.get("slot") or requested
        self.scans += 1
        if self.page.runtime:
            self.page.runtime.stats(active_target=f"双 Boss · 第 {slot or '?'} 栏",
                                    active_action="应援或 TURN 2 后返回 Finder")
        try:
            if boss:
                for step in range(self.opts.game.list_scroll_max + 1):
                    row = candidate(state, boss)
                    if row:
                        return self._enter(state, boss, row)
                    if (step == self.opts.game.list_scroll_max or not state.get("more")
                            or not any(boss.eligible(r) for r in state.get("below", []))):
                        break
                    self.page.state("next")
                    self.page.sleep(.045)
                    state = self.wait_list()
                    if identify(state) != boss:
                        return False
            if state.get("scroll", 0):
                self.page.state("top")
                self.page.sleep(.045)
                state = self.wait_list()
            if self.scans == 1 or self.scans % 30 == 0:
                self.emit(f"双 Boss · 已检查 {self.scans} 次，未达标继续轮换")
            self._switch(state, 3 if slot == 4 else 4)
        except TargetChanged:
            if self.page.pending_entry:
                raise Unsafe("参战已送出，未重复点击")
            self.page.sleep(.045)
        return False
