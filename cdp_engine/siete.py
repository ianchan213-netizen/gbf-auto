"""Japanese Siete / English Seofon list and party flow, using the same HP rules as the GUI."""

from __future__ import annotations

import random
import time

import gbf_auto as legacy
from raid_session import Stalled, ep_notice, is_finder
from raid_vision import Unsafe, party_check

from . import finder, panel, unclaimed, water
from .battle import battle_page, full_turn, water_turn
from .entry import confirm_entry
from .page import ASSIST, current_raid_ok, supporter


def is_list(state):
    return finder.on_list(state, False)


eligible = finder.eligible
recheck = finder.recheck


def preview(state, emit):
    if legacy.is_max3_dialog(state["text"]):
        emit("七剑 · 已达三场上限 · 未操作")
        return
    finder.preview(state, emit, False)


class Siete:
    def __init__(self, page, options, emit):
        self.page, self.opts, self.emit = page, options, emit

    def wait_list(self):
        return finder.wait_list(self.page, False)

    def back(self):
        self.page.navigate(ASSIST)
        return self.wait_list()

    def handle_limit(self, state):
        text = state["text"]
        maximum = legacy.is_max3_dialog(text)
        if not maximum and not (
            "終了しているマルチバトル" in text
            or ("参戦人数" in text and "上限" in text)
        ):
            return False
        self.page.press(state, "ok")
        self.page.pending_entry = False
        if maximum:
            delay = random.randint(*self.opts.game.max3_rest)
            self.emit(f"同时救援已达三场 · 等待 {delay} 秒后返回")
            self.page.sleep(delay)
        else:
            self.page.sleep(0.6)
        self.back()
        return True

    def select(self):
        return finder.select(
            self.page, self.emit, pbhl=False, on_dialog=self.handle_limit
        )

    def one(self):
        page = self.page
        state = page.state("list")
        if self.handle_limit(state):
            return False
        if not is_list(state) or state["ok"]:
            raise Unsafe("请选择 Seofon (Impossible) 或 シエテＨＬ 救援列表")
        for _ in range(12):
            if state["refresh"]:
                break
            page.sleep(0.5)
            state = page.state("list")
            if not is_list(state) or state["ok"]:
                raise Unsafe("七剑列表或弹窗已变化")
        if not state["refresh"]:
            raise Stalled("找不到列表刷新按钮")
        english = is_finder(state["text"])
        page.press(state, "refresh")
        page.sleep(1)
        if not self.select():
            return False
        return self.enter(english, seofon=True, name="七剑")

    def enter(self, english, *, seofon, name):
        page = self.page
        confirmed = False
        if english:
            confirm_entry(
                page,
                lambda im: party_check(im, False),
                self.emit,
                time.monotonic,
                f"{name} · 沿用当前队伍",
                seofon=seofon,
                current_team=True,
            )
            confirmed = True
        for _ in range(80):
            page.sleep(0.5)
            state = page.state()
            if self.handle_limit(state):
                return False
            text = state["text"]
            if not confirmed and state.get("partyBp") and current_raid_ok(state):
                page.confirm_current_raid(state)
                confirmed = True
                self.emit(f"{name} · 已确认当前编成，等待入场")
                continue
            if not confirmed and state.get("raidDeck"):
                continue
            if supporter(state) and "サポーター" in text:
                if not confirmed and state["ok"]:
                    if state.get("controlsBlocked") or state.get("okDialog") is not None or (
                        state.get("dialog") and not state.get("partyDialog")
                    ):
                        raise Unsafe("选人页出现其他弹窗，未点参战 OK")
                    try:
                        page.press(state, "ok")
                    except TimeoutError:
                        page.pending_entry = True
                        raise
                    page.pending_entry = True
                    confirmed = True
                    self.emit(f"{name} · 已确认当前编成，等待入场")
                continue
            if battle_page(state) or state["done"]:
                if not confirmed:
                    raise Unsafe("未核实参战确认，未执行战斗")
                page.pending_entry = False
                full_turn(
                    page, self.emit, skip_cutin=self.opts.skip_cutin, initial=state
                )
                page.pending_entry = False
                return True
            if english and confirmed and supporter(state):
                continue
            if state["ok"] and not ep_notice(text):
                raise Unsafe("出现未知弹窗，请手动处理")
        raise Stalled("等待编成或入场超时")

    def cleanup(self):
        unclaimed.clear(self.page, self.opts.unclaimed_max, self.emit)
        self.back()


class CurrentFinder(Siete):
    """Use the same confirmation and FULL paths without choosing a preset."""

    target = None

    def prepare(self):
        if self.target is not None:
            return
        state = panel.wait_list(self.page)
        self.target = panel.Target.read(state)
        using_water = self.target.use_water(self.opts.game)
        if self.page.runtime:
            self.page.runtime.stats(active_target=self.target.label,
                                    active_action="目前隊伍 / 水隊 READY" if using_water else "目前隊伍 FULL")
        if using_water:
            water.reference()
        action = "沿用当前队伍，检查水大巴 READY" if using_water else "沿用当前队伍 FULL"
        self.emit(f"已锁定 {self.target.label} · {action}")

    def wait_list(self):
        return panel.wait_list(self.page, self.target)

    def one(self):
        self.prepare()
        if not panel.search(
            self.page, self.target, self.opts.game, self.emit, self.handle_limit
        ):
            return False
        if self.target.use_water(self.opts.game):
            confirm_entry(
                self.page,
                lambda im: party_check(im, False),
                self.emit,
                time.monotonic,
                "水大巴 · 沿用当前队伍",
                current_team=True,
            )
            water_turn(self.page, self.emit)
            return True
        return self.enter(
            self.target.english,
            seofon=self.target.name == finder.SEOFON,
            name=self.target.name,
        )
