"""Fail-closed transitions. There is no browser, input or filesystem access here."""

from __future__ import annotations

import random
import re
import time
import unicodedata
from dataclasses import dataclass

import numpy as np

from cdp_engine.verification import prompt_present
from raid_vision import (
    TEAM_BOXES,
    Unsafe,
    VerificationRequired,
    choose,
    normalize,
    party_check,
    references,
    scan,
    uia_rows,
)

VERIFICATION = re.compile(
    r"captcha|\bverification\b|access authentication|verify (?:that |your |you)|"
    r"security check|are you (?:a )?(?:human|robot)|enter (?:the )?(?:characters|code)|"
    r"anti[- ]?bot|unusual activity|authentication required|"
    r"認証|画像の文字|验证码|驗證碼|安全验证|人機驗證|登入驗證|访问验证",
    re.IGNORECASE,
)
BLOCK = re.compile(
    r"account suspended|restricted access|access denied|service unavailable|maintenance|"
    r"不正な|制限されています|アクセス制限|メンテナンス",
    re.IGNORECASE,
)
PROBLEM = re.compile(
    r"raid (?:is |has )?(?:full|ended)|battle (?:has |is )?(?:ended|full)|"
    r"participant limit|maximum number|not enough AP|insufficient AP|"
    r"not enough (?:raid )?points",
    re.IGNORECASE,
)
TRANSIENT = re.compile(
    r"connection error|an error (?:has )?occurred|network error|接続エラー|通信エラー|エラーが発生しました",
    re.IGNORECASE,
)
SIETE_DIALOG = re.compile(
    r"参戦人数.{0,10}上限|終了しているマルチバトル|最大3つ",
    re.IGNORECASE,
)


EP_MANUAL = re.compile(
    r"not enough EP|insufficient EP|EPが不足|use (?:a |an )?(?:soul balm|soul berry)|"
    r"(?:restore|refill) (?:your )?EP\s*\?|EPを回復しますか",
    re.IGNORECASE,
)
EP_NOTICE = re.compile(
    r"auto[ -]?(?:refill|restore|recovery)|(?:EP|points).{0,32}(?:automatically|auto[ -]?refilled)|"
    r"automatically (?:restore|refill)|EP自動回復|EPを自動",
    re.IGNORECASE,
)


class Stalled(Unsafe):
    """A transient failure. Only the CDP controller may try one recovery."""


class RaidProblem(Unsafe):
    """A refusal or resource warning. Keep other safety stops distinct."""

    def __init__(self):
        super().__init__("满员、已结束、资源不足或异常提示，已停止")


def safe_text(text, *, siete=False, allow_transient=False):
    text = unicodedata.normalize("NFKC", text or "").replace("\ufffc", " ")
    if not text.strip():
        raise Unsafe("Chrome 未提供可读的游戏文字，已停止")
    if VERIFICATION.search(text) or prompt_present(text):
        raise VerificationRequired()
    if BLOCK.search(text):
        raise Unsafe("出现验证、限制或维护提示，已停止。请自行检查游戏")
    if (
        PROBLEM.search(text)
        or EP_MANUAL.search(text)
        or (not siete and SIETE_DIALOG.search(text))
    ):
        raise RaidProblem()
    if not allow_transient and TRANSIENT.search(text):
        raise Stalled("游戏连接异常")
    return text


def ep_notice(text):
    return bool(
        EP_NOTICE.search(text)
        and not is_battle(text)
        and not is_finder(text)
        and not is_party(text)
    )


def is_finder(text):
    return "backup requests" in text.casefold() and "finder" in text.casefold()


def is_party(text):
    return (
        not is_finder(text)
        and re.search(r"\bOK\b", text, re.IGNORECASE)
        and "cancel" in text.casefold()
        and re.search(
            r"auto select|party|arcane field|support summon|drop items|summon|set [ab]",
            text,
            re.IGNORECASE,
        )
    )


def is_battle(text):
    return bool(
        re.search(
            r"\b(?:TURN\s*\d+|Battle Menu|Attack|Full Auto)\b|攻撃|奥義温存",
            text,
            re.IGNORECASE,
        )
    )


class Resting(Unsafe):
    pass


class BreakClock:
    """A local, monotonic active-use clock. No account/session time inference."""

    def __init__(
        self,
        minutes=45,
        low=15,
        high=45,
        now=time.monotonic,
        choose=random.randint,
    ):
        if not 1 <= minutes <= 600 or not 1 <= low <= high <= 240:
            raise ValueError(
                "休息参数需要满足 1 ≤ 运行分钟 ≤ 600，1 ≤ 最短休息 ≤ 最长休息 ≤ 240"
            )
        self.now = now
        self.choose = choose
        self.limit = minutes * 60
        self.low = low
        self.high = high
        self.since = None
        self.accumulated = 0.0
        self.until = None
        self.last_minutes = None

    def elapsed(self):
        return self.accumulated + (0 if self.since is None else self.now() - self.since)

    def left(self):
        return max(0, self.until - self.now()) if self.until is not None else 0

    def start(self):
        if self.until is not None:
            if self.left() > 0:
                raise Resting("仍在休息中")
            self.until = None
            self.accumulated = 0
        if self.since is None:
            self.since = self.now()
        self.check()

    def pause(self):
        self.accumulated = self.elapsed()
        self.since = None

    def rest(self):
        if self.until is None:
            self.pause()
            self.last_minutes = self.choose(self.low, self.high)
            self.until = self.now() + 60 * self.last_minutes

    def due(self):
        return self.since is not None and self.elapsed() >= self.limit

    def check(self):
        if self.due():
            self.rest()
        if self.until is not None:
            raise Resting(f"本次休息 {self.last_minutes} 分钟，结束后请手动重新开始")


@dataclass
class Options:
    profile: dict
    fire: bool = False
    repeat: bool = False
    refresh: bool = False


def fresh_row(before, after, card):
    """Check the same row again immediately before input, ignoring countdown ticks."""
    p = normalize(after)
    if (
        not p
        or before.x != p.x
        or before.scale != p.scale
        or before.anchors != p.anchors
    ):
        return False
    y = card.row
    for region in [
        (164, y + 9, 430, y + 35),
        (182, y + 59, 229, y + 82),
        (165, y + 85, 380, y + 101),
        (195, y + 42, 320, y + 49),
    ]:
        a = np.asarray(before.img.crop(region), dtype=np.int16)
        b = np.asarray(p.img.crop(region), dtype=np.int16)
        if np.abs(a - b).mean() > 1.6:
            return False
    return True


def wait_for_battle(io, emit, now):
    deadline = now() + 25
    while True:
        io.sleep(1)
        state = safe_text(io.read())
        if is_battle(state) and not is_party(state):
            emit("已看到战斗界面")
            break
        if now() >= deadline:
            raise Stalled("参战确认后未能核实结果")
        if not (is_party(state) or "loading" in state.casefold() or ep_notice(state)):
            raise Unsafe("已按 OK，但未核实入场结果。请检查游戏，不会重复点击")


def confirm_desktop(io, check_party, emit, now, team_message):
    deadline = now() + 18
    while True:
        io.sleep(0.55)
        check = safe_text(io.read())
        if is_party(check):
            break
        if now() >= deadline:
            raise Stalled("等待参战页面超时")
        if not (is_finder(check) or "loading" in check.casefold() or ep_notice(check)):
            raise Unsafe("未确认参战页面，没有继续操作")
    ok, failed = check_party(io.frame())
    if failed:
        raise Unsafe("队伍不一致 · " + "、".join(failed))
    io.sleep(0.3)
    if not is_party(safe_text(io.read())):
        raise Unsafe("确认页已变化")
    frame = io.frame()
    ok2, failed = check_party(frame)
    if failed or ok != ok2:
        raise Unsafe("队伍或确认按钮位置已变化")
    emit(team_message)
    io.click(ok, frame)


def select_visible(io, options, emit):
    profile = options.profile
    txt = safe_text(io.read())
    if not is_finder(txt):
        raise Unsafe("需要英文 Backup Requests → Finder 页面")
    image = io.frame()
    cards, mode, panel = scan(image, profile, txt)
    io.check()
    emit(mode + " · " + "，".join(c.summary() for c in cards))
    hit = choose(cards)
    if hit is None:
        if not options.refresh or not all(
            c.reason in ("已满或人数异常", "血量低于要求或不可读")
            and c.hp is not None
            and 1 <= c.count <= c.capacity
            for c in cards
        ):
            raise Unsafe("没有符合条件或可确认的卡片，未点击")
        io.sleep(6)
        latest = safe_text(io.read())
        if not is_finder(latest):
            raise Unsafe("页面已变化，未刷新")
        frame = io.frame()
        again, _, p2 = scan(frame, profile, latest)
        if choose(again):
            return False
        if any(
            c.reason not in ("已满或人数异常", "血量低于要求或不可读")
            or c.hp is None
            or not 1 <= c.count <= c.capacity
            for c in again
        ) or not fresh_row(p2, io.frame(), again[0]):
            raise Unsafe("列表异常，未刷新")
        io.click(p2.point(437, p2.anchors[0] - 429 + 292), frame)
        emit("已刷新已确认的列表")
        io.sleep(2)
        return False
    # Corroborate both row identity and the count, with no host data logged.
    latest = safe_text(io.read())
    if not is_finder(latest):
        raise Unsafe("救援列表已经变化")
    image2 = io.frame()
    if not fresh_row(panel, image2, hit):
        raise Unsafe("所选卡片已发生变化，未点击")

    if mode == "UI Automation" and uia_rows(txt, profile) != uia_rows(latest, profile):
        raise Unsafe("参战人数已变化，未点击")
    emit(f"选择第 {hit.index} 行，等待参战确认")
    io.click(hit.point, image2)
    return True


def run_session(
    io,
    options,
    emit,
    now=time.monotonic,
    *,
    after_join=None,
    select_room=None,
    verify_party=None,
    confirm_entry=confirm_desktop,
    wait_entry=None,
):
    """One explicit session. Leave optional battle actions and recovery to the caller."""

    def check_party(frame):
        if verify_party is not None:
            return verify_party(frame)
        return party_check(frame, options.fire)

    if options.fire and set(references().get("fire", {})) != set(TEAM_BOXES):
        raise Unsafe("未登记队伍截图，未开始参战")
    while True:
        io.check()
        if select_room is not None:
            if not select_room(io, emit):
                continue
        elif not select_visible(io, options, emit):
            continue
        team_message = (
            "队伍核对通过"
            if options.fire or verify_party
            else "沿用当前队伍，未切换编成"
        )
        confirm_entry(io, check_party, emit, now, team_message)
        emit("已点击一次 OK，等待游戏确认参战")
        if wait_entry is not None:
            wait_entry()
        else:
            wait_for_battle(io, emit, now)
        if after_join is not None and after_join():
            return
        if not options.repeat:
            return
        emit("战斗期间只等待。回到 Finder 后再处理下一次参战")
        while True:
            io.sleep(2.0)
            state = safe_text(io.read())
            if is_finder(state):
                break
            if not (
                is_battle(state)
                or re.search(
                    r"quest result|victory|exp gained|loading|honor gained",
                    state,
                    re.IGNORECASE,
                )
            ):
                raise Unsafe("未知页面，已停止等待")
