"""One dedicated tab. Check the URL and verification state before every input."""

from __future__ import annotations

import base64
import io
import json
import re
import time
from contextlib import nullcontext
from pathlib import Path

import numpy as np
from PIL import Image

from raid_session import (
    EP_MANUAL,
    PROBLEM,
    TRANSIENT,
    RaidProblem,
    Stalled,
    is_finder,
    safe_text,
)
from raid_vision import Unsafe, VerificationRequired, check_heading

from .idle import IdleWatch
from . import drops, notice, policy, rewards, unclaimed
from .browser import ORIGIN, official
from .limits import BackupLimit, RoomFull, has_limit, is_limit
from .targets import with_targets
from .transport import CDPCancelled
from .verification import FORM_JS, RULES, challenge_signals

ASSIST = ORIGIN + "/#quest/assist"
PENDING = ASSIST + "/unclaimed"
SUPPORTER = re.compile(
    re.escape(ORIGIN) + r"/#quest/supporter(?:_raid)?/[0-9]+(?:/[0-9]+)*/?"
)


def supporter(state):
    return bool(SUPPORTER.fullmatch(state["url"]))


def current_raid_ok(state):
    """The live entry control on a selected backup, independent of party layout."""
    return bool(
        supporter(state)
        and "#quest/supporter_raid/" in state["url"]
        and state.get("ok")
        and not state.get("controlsBlocked")
        and not state.get("done")
        and not state.get("problem")
        and not state.get("entryProblem")
        and "roomFull" not in state
        and not has_limit(state)
        and state.get("okDialog") is None
        and (not state.get("dialog") or state.get("partyDialog"))
    )


def supporter_controls(state):
    """Limit the button-based fallback to the observed Seofon raid route."""
    if (
        not supporter(state)
        or not re.search(r"#quest/supporter_raid/\d+/305411(?:/|$)", state["url"])
        or state.get("controlsBlocked")
        or state.get("dialog")
        or not state.get("ok")
        or not state.get("cancel")
        or not re.search(r"\bEP\s*:?\s*\d+", state["text"], re.IGNORECASE)
        or not re.search(
            r"drop items|elixir uses allowed|strike time", state["text"], re.IGNORECASE
        )
    ):
        return None
    return tuple(state["cancel"]), tuple(state["ok"])


PROBE = (
    with_targets(Path(__file__).with_suffix(".js").read_text(encoding="utf-8"))
    .replace("null/*__GOLD_BRICKS__*/", drops.GOLD_BRICKS_JS)
    .replace("null/*__VERIFICATION__*/", json.dumps(RULES, ensure_ascii=False))
    .replace("null/*__FORM_JS__*/", FORM_JS)
)
LOGIN = re.compile(
    r"ログインするアカウント|ゲーム初期設定|ログインしてください|sign in to|log in to|login required|ログイン.{0,10}キャンセル|"
    r"^\s*(?:(?:sign|log)\s*in|ログイン)\s*$",
    re.IGNORECASE | re.MULTILINE,
)


class TargetChanged(Stalled):
    """The old target is no longer actionable. Never click its old position."""


class CancelSelection(Unsafe):
    """Discard an uncommitted selection when a list-boundary request arrives."""


class SafeStop(Unsafe):
    """No new selection is pending, so the worker can finish."""


class SupporterProblem(Stalled):
    def __init__(self, state):
        super().__init__("选人页提示已结束或资源不足")
        self.state = state


def loading(state):
    return not state["text"].strip() or bool(
        re.fullmatch(
            r"\s*(?:now\s+)?(?:loading|読み込み中)[. …]*\s*",
            state["text"],
            re.IGNORECASE,
        )
    )


def validate(data, *, siete, recovery=False, classify=False):
    if (
        not data
        or data.get("outside")
        or (data.get("url") and not official(data["url"]))
    ):
        raise Unsafe("离开了游戏页面，已断开")
    if data.get("verification") or challenge_signals(data):
        raise VerificationRequired()
    if not official(data.get("url")):
        raise Unsafe("无法确认游戏网址")
    data = dict(data)
    text = data.get("text") or ""
    if LOGIN.search(text):
        raise Unsafe("请在专用 Chrome 中手动登录")
    if "パーティ編成変更" in text:
        raise Unsafe("游戏要求变更编成，未替你确认，请手动检查")
    if text.strip():
        try:
            data["text"] = safe_text(
                text, siete=siete or is_limit(text), allow_transient=recovery
            )
        except RaidProblem:
            if not classify or (not supporter(data) and data["url"] != ASSIST):
                raise
            data["problem"] = True
    else:
        data["text"] = ""
    data["done"] = (
        bool(data.get("done")) or policy.is_result(text, data["url"])
        or rewards.rendered_result(data)
    )
    return data


class Page:
    def __init__(self, tab, stop, clock, *, siete=False, readonly=False):
        self.tab = tab
        self.stop = stop
        self.clock = clock
        self.siete = siete
        self.readonly = readonly
        self.last_frame = None
        self.reload_epoch = None
        self.pending_entry = False
        self.gold_seen = {}
        self.break_notice = None
        self.runtime = None
        self.control_notice = None
        self.idle = IdleWatch(observe=self._observe_idle)
        self._idle_busy = False
        self._idle_suspended = False

    def check(self):
        # Timed automatic breaks happen only at a list boundary. A manual
        # break or user stop always takes immediate priority.
        if self.break_notice is None or self.clock.until is not None:
            self.clock.check()
        if self.stop.is_set():
            raise Unsafe("用户已停止")
        if self.tab.closed:
            raise Unsafe("与专用 Chrome 的连接已断开")

    def at_list(self):
        """A pause is acknowledged only between rooms, never mid-confirmation."""
        rt = self.runtime
        if rt is None or self.pending_entry:
            return
        self.check()
        if rt.stop_requested:
            raise SafeStop("已安全停止，未再选房")
        if not rt.paused:
            return
        self.idle.reset()
        self.clock.pause()
        rt.stats(pause_ack=True)
        self.control_notice("已暂停 · 继续时重新核对列表")
        try:
            while rt.paused:
                self.check()
                if rt.stop_requested:
                    raise SafeStop("已安全停止，未再选房")
                self.stop.wait(0.15)
        finally:
            rt.stats(pause_ack=False)
        self.check()
        if rt.stop_requested:
            raise SafeStop("已安全停止，未再选房")
        self.idle.reset()
        self.clock.start()
        self.control_notice("继续 · 重新检查列表")

    def capacity_wait(self, seconds):
        if self.runtime is None:
            self.sleep(seconds)
            return
        self.idle.reset()
        self._idle_suspended = True
        self.runtime.stats(wait_until=time.monotonic() + seconds)
        try:
            self.sleep(seconds, capacity=True)
        finally:
            self._idle_suspended = False
            self.idle.reset()
            self.runtime.stats(wait_until=None)

    def scheduled_break(self):
        self.at_list()
        if self.break_notice is None or not self.clock.due():
            return
        self.check()
        if self.pending_entry:
            raise Unsafe("参战结果未确认，不自动恢复")
        self.idle.reset()
        self.clock.rest()
        if self.runtime:
            self.runtime.set_phase("rest")
            self.runtime.begin_rest(self.clock.left())
        self.break_notice(
            f"定时休息 {self.clock.last_minutes} 分钟 · 结束后复查当前列表"
        )
        try:
            while self.clock.left() > 0:
                if self.runtime and self.runtime.stop_requested:
                    raise SafeStop("定时恢复已取消")
                if self.stop.wait(min(0.25, self.clock.left())) or self.tab.closed:
                    raise Unsafe("已取消定时恢复")
            if self.stop.is_set() or self.tab.closed:
                raise Unsafe("已取消定时恢复")
        finally:
            if self.runtime:
                self.runtime.end_rest()
        self.clock.start()
        self.idle.reset()
        self.check()
        self.break_notice("休息结束 · 正在重新核对游戏页面")
        self.at_list()

    def _observe_idle(self, value):
        if self.runtime:
            self.runtime.stats(idle_observation=value)

    def sleep(self, seconds, *, capacity=False):
        with self.runtime.observe_wait(seconds) if self.runtime else nullcontext():
            return self._sleep(seconds, capacity=capacity)

    def _sleep(self, seconds, *, capacity=False):
        start = time.monotonic()
        deadline = start + seconds
        next_check = start + 10
        while True:
            self.check()
            if capacity:
                self.at_list()
            now = time.monotonic()
            if now >= deadline:
                return
            if now >= next_check:
                # The three-raid cooldown may last minutes. Only observe it here.
                self.state(allow_limit=True, recovery=True)
                next_check = now + 10
                continue
            self.stop.wait(min(0.1, deadline - now))

    def state(
        self,
        request="state",
        *,
        recovery=False,
        allow_limit=False,
        inspect_refusal=False,
        allow_unclaimed=False,
    ):
        self.check()
        if request not in {
            "list",
            "state",
            "panel",
            "dual",
            "top",
            "next",
            "recent",
            "recentTop",
            "recentMore",
        }:
            raise ValueError("unknown page operation")
        if request in {"recentTop", "recentMore"}:
            self._writable()
            before = self.state("recent")
            if (
                before["url"] != ASSIST
                or before.get("view") != "recent"
                or before.get("dialog")
                or before.get("ok")
                or before.get("busy")
            ):
                raise Unsafe("Recent 列表已变化，未滚动")
        if request in {"top", "next"}:
            self._writable()
            self.state("list")
        expression = f"({PROBE})({json.dumps(request)})"
        for attempt in range(3):
            try:
                data = self.tab.evaluate(expression, cancel_event=self.stop)
                break
            except CDPCancelled as exc:
                raise Unsafe("用户已停止") from exc
            except RuntimeError as exc:
                # A navigation may replace the document while a read is in flight.
                if request not in {"state", "list", "panel", "dual", "recent"} or not re.search(
                    r"Execution context was destroyed|Cannot find context",
                    str(exc),
                    re.IGNORECASE,
                ):
                    raise
                if attempt == 2:
                    raise Stalled("等待新页面超时") from exc
                self.sleep(0.3)
        self.check()
        result = validate(
            data, siete=self.siete, recovery=recovery, classify=not self.readonly
        )
        if supporter(result) or result["url"] == ASSIST:
            self._check_notice(result, inspect_refusal)
        if not self.readonly and not allow_limit and has_limit(result):
            raise BackupLimit("同时救援已达三场")
        if (
            not self.readonly
            and not allow_unclaimed
            and (result["url"] == ASSIST or supporter(result))
            and unclaimed.has_notice(result)
        ):
            raise unclaimed.UnclaimedLimit(result)
        if self.runtime:
            if not self.readonly and result.get("goldBricks"):
                drops.record(self.runtime, result["url"], result["goldBricks"], self.gold_seen)
            values = {"turn": result.get("turn")}
            if request in {"list", "panel", "dual", "recent"}:
                values["cards_seen"] = len(result.get("cards") or [])
            self.runtime.stats(**values)
            if not self.runtime.paused and not self.runtime.stop_requested:
                phase = ("result" if result.get("done") else
                         "battle" if result.get("turn") else
                         "party" if supporter(result) else
                         "list" if result.get("url") == ASSIST else None)
                if phase:
                    self.runtime.set_phase(phase)
        paused = self.runtime and (self.runtime.paused or self.runtime.stop_requested)
        if (request not in {"state", "list", "panel", "recent"} or self.readonly or recovery or allow_limit or allow_unclaimed or self.pending_entry
                or self._idle_busy or self._idle_suspended or paused
                or result.get("dialog") or result.get("ok")):
            self.idle.reset()
            return result
        if self.idle.due(result):
            # Refresh only the verified game tab, and never an outstanding entry.
            self._writable()
            if self.control_notice:
                self.control_notice("页面静止超过随机 60–100 秒 · 自动刷新一次")
            self._idle_busy = True
            try:
                old_epoch = result.get("epoch")
                if not old_epoch:
                    raise Unsafe("无法确认页面版本，未刷新")
                self.reload_epoch = old_epoch
                self.tab.send("Page.reload", {"ignoreCache": False})
                for _ in range(40):
                    self.sleep(0.5)
                    fresh = self.state()
                    if fresh.get("epoch") and fresh["epoch"] != old_epoch and not loading(fresh):
                        break
                else:
                    raise Stalled("静止刷新后页面未恢复")
                return fresh if request == "state" else self.state(request)
            finally:
                self._idle_busy = False
                self.idle.reset()
        return result

    def _check_notice(self, result, inspect_refusal):
        """Recognize a foreground refusal before interpreting party/list controls."""
        text = result["text"]
        can_inspect = not self.readonly and not result["done"]
        modal = result.get("okDialog")
        single_ok = (
            can_inspect and result.get("dialog") and result["ok"] and modal is not None
        )
        full = bool(single_ok and notice.FULL_DIALOG.fullmatch(modal))
        if single_ok and notice.OTHER_REFUSAL.fullmatch(modal):
            # Same one-action refusal path. Never match a generic OK, a
            # resource warning, or a bare fragment elsewhere on the page.
            full = True
            result["rejectedRoom"] = modal
        waiting_ok = can_inspect and notice.FULL.search(text)
        image = None
        if (
            notice.FILE.is_file()
            and not (full or waiting_ok or result.get("problem") or unclaimed.has_notice(result))
            and not rewards.is_receipt(result)
            and not (result.get("partyDialog") and current_raid_ok(result))
            and (
                (not result["ok"] and is_limit(result["text"]))
                or (
                    not is_limit(result["text"])
                    and (
                        result.get("dialog")
                        or (result["ok"] and result["url"] == ASSIST)
                    )
                )
            )
        ):
            image = self._capture()
            match = notice.match(image)
            if match:
                language, (x, y) = match
                point = [
                    round(x * result["width"] / image.width),
                    round(y * result["height"] / image.height),
                ]
                if result["ok"] and any(
                    abs(a - b) > 14 for a, b in zip(result["ok"], point)
                ):
                    raise Unsafe("上限弹窗按钮位置不符，未点击")
                result["limit_image"] = language
                result["ok"] = result["ok"] or point
        if (
            single_ok
            and not has_limit(result)
            and not full
            and re.fullmatch(r"(?:Battle\s*)?(?:OK)?", modal, re.IGNORECASE)
        ):
            if image is None:
                image = self._capture()
            x, y = result["ok"]
            full = notice.full_image(
                image,
                (
                    x * image.width / result["width"],
                    y * image.height / result["height"],
                ),
            )
        if full or waiting_ok:
            other = (text.replace(modal, "", 1) if result.get("rejectedRoom")
                     else notice.FULL.sub("", text))
            if (
                has_limit(result)
                or PROBLEM.search(other)
                or EP_MANUAL.search(other)
                or TRANSIENT.search(other)
            ):
                raise Unsafe("满员提示与其他提示同时出现，未操作")
            result["roomFull"] = full
            if not inspect_refusal:
                raise RoomFull(result)
        elif result.get("problem"):
            # Never accept a purchase/restore prompt or turn an unidentified
            # full-room notice into a refresh of the underlying party page.
            if not (
                can_inspect
                and supporter(result)
                and not has_limit(result)
                and re.search(
                    r"\bended\b|not enough (?:AP|EP|(?:raid )?points)|insufficient (?:AP|EP)|EPが不足",
                    text,
                    re.IGNORECASE,
                )
                and not re.search(
                    r"full\b|use (?:a |an )?soul|(?:restore|refill) (?:your )?EP|EPを回復",
                    text,
                    re.IGNORECASE,
                )
            ):
                raise RaidProblem()
            result["entryProblem"] = True
            if not inspect_refusal:
                raise SupporterProblem(result)

    def read(self, **kw):
        state = self.state()
        text = state["text"]
        # The original confirmation can remain visible after the click. Never
        # interpret a skill called "Attack" in that panel as a successful join.
        if self.pending_entry and supporter(state):
            return "Loading"
        if state["turn"] and state["full"]:
            text += f"\nTURN {state['turn']}"
        return text or "Loading"

    def _writable(self):
        self.check()
        if self.readonly:
            raise Unsafe("只读检查禁止操作页面")

    def _capture(self):
        try:
            raw = self.tab.send(
                "Page.captureScreenshot",
                {"format": "png", "fromSurface": True, "captureBeyondViewport": False},
                cancel_event=self.stop,
            )
        except CDPCancelled as exc:
            raise Unsafe("用户已停止") from exc
        self.check()
        with Image.open(
            io.BytesIO(base64.b64decode(raw["data"], validate=True))
        ) as src:
            if src.width * src.height > 20_000_000:
                raise Unsafe("请缩小游戏窗口")
            image = src.convert("RGB")
        check_heading(image)
        self.check()
        return image

    def frame(self):
        state = self.state()
        image = self._capture()
        self.last_frame = (
            state["url"],
            state["epoch"],
            state["width"],
            state["height"],
        )
        self.check()
        return image

    def confirm_current_raid(self, state):
        """Read the verification header, then use the actual OK in CSS pixels."""
        self._writable()
        if self.pending_entry or not current_raid_ok(state):
            raise Unsafe("参战页已变化或已确认，未重复点击")
        self._capture()
        self._dispatch(state["ok"], state, confirm_entry=True, direct_entry=True)

    def finder_choice(self, state, locate):
        """One fresh DOM read from selection to mouse-down. No saved screen coordinates."""
        self._writable()
        current = self.state("dual")
        if self.pending_entry or self.runtime and (self.runtime.paused or self.runtime.stop_requested):
            raise CancelSelection("已取消本次选房")
        if (current["url"] != ASSIST or state["url"] != ASSIST
                or not current.get("panelVisible") or current.get("busy")
                or any(current.get(k) for k in ("ok", "dialog", "done"))
                or any(current.get(k) != state.get(k) for k in
                       ("epoch", "slot", "width", "height"))):
            raise TargetChanged("Finder 正在变化，已取消旧点击")
        point = locate(current)
        if not point:
            raise TargetChanged("面板或房间已变化，重新检查")
        self._send_click(point, current)

    def press_salute(self, state):
        """Only a unique, visible action in the same raid's support dialog."""
        self._writable()
        from .salute import same_action
        current = self.state()
        if (not re.fullmatch(re.escape(ORIGIN) + r"/#raid(?:_multi)?/\d+/?", current["url"])
                or not same_action(state, current)):
            return False
        self._send_click(current["salute"]["point"], current)
        return True

    def _dispatch(self, point, state, *, recheck_row=None, confirm_entry=False, direct_entry=False):
        self._writable()
        # A verification form may appear during OCR or target checking.
        # Always re-read immediately before pressing, never between down and up.
        request = (
            "recent"
            if "view" in state
            else "panel"
            if "panelVisible" in state
            else "list"
            if recheck_row
            else "state"
        )
        guard = self.state(request)
        if guard.get("salute") and not state.get("salute"):
            raise TargetChanged("出现应援提示，重新检查")
        if direct_entry and (self.pending_entry or not current_raid_ok(guard)):
            raise Unsafe("参战 OK 不再可用或已确认，未点击")
        if direct_entry and guard.get("partyBp") != state.get("partyBp"):
            raise Unsafe("参战 BP 已变化或无法核实，未点击")
        if direct_entry and state.get("raidDeck") and not guard.get("raidDeck"):
            raise Unsafe("参战编成按钮已变化，未点击")
        checked = (
            "url",
            "epoch",
            "turn",
            "width",
            "height",
            "ok",
            "dialog",
            "done",
            "view",
            "slot",
            "capacities",
            "active",
            "fullOff",
            "full",
            "attack",
            "cutin",
            "cancel",
            "partyDialog",
            "salute",
            "controlsBlocked",
            "pending",
            "resultView",
            "resultLinks",
            "refresh",
        )
        changed = [key for key in checked if guard.get(key) != state.get(key)]
        if changed:
            if (
                (guard["url"] == ASSIST or supporter(guard))
                and (guard.get("dialog") or guard.get("ok") or "refresh" in changed)
                and not {"epoch", "url"}.intersection(changed)
            ):
                # A modal can hide controls one frame before its text appears.
                # Re-read for a known refusal, never resume the original click.
                for _ in range(4):
                    self.sleep(0.15)
                    fresh = self.state()
                    if any(fresh[k] != guard[k] for k in ("url", "epoch")):
                        break
            if request == "panel" and changed == ["refresh"]:
                # The position is stale. The search loop must reacquire its
                # pinned panel before issuing any new input.
                raise TargetChanged("列表刷新按钮已变化，未点击")
            raise Unsafe("点击前页面发生变化，已取消 · " + "、".join(changed))
        if request == "panel" and guard.get("targets") != state.get("targets"):
            raise Unsafe("点击前 Finder 副本已变化")
        if recheck_row is not None and tuple(recheck_row(guard)["point"]) != tuple(
            point
        ):
            raise TargetChanged("房间位置发生变化，未点击")
        if "view" in state and any(
            guard.get(k) != state.get(k)
            for k in ("recentRows", "recentTab", "finderTab", "busy")
        ):
            raise Unsafe("点击前 Recent 列表已变化，已取消")
        if (
            recheck_row
            and self.runtime
            and (self.runtime.paused or self.runtime.stop_requested)
        ):
            raise CancelSelection("已取消本次选房")
        self._send_click(point, guard, confirm_entry=confirm_entry)

    def _send_click(self, point, state, *, confirm_entry=False):
        self._writable()
        x, y = point
        if not (0 < x < state["width"] and 0 < y < state["height"]):
            raise Unsafe("目标不在游戏可见区域内")
        args = {"x": x, "y": y, "button": "left", "clickCount": 1}
        if confirm_entry:
            self.pending_entry = True
        self.tab.send(
            "Input.dispatchMouseEvent", dict(args, type="mousePressed", buttons=1)
        )
        # Always balance a button down even if Stop was pressed meanwhile.
        self.tab.send(
            "Input.dispatchMouseEvent", dict(args, type="mouseReleased", buttons=0)
        )
        if self.runtime:
            self.runtime.observe_click(0, 0, 0)
        self.check()

    def click(self, point, reference, *, confirm=None, expected=None, controls=None):
        """The existing English scanner provides image pixels, not CSS pixels."""
        self._writable()
        previous = self.last_frame
        fresh = self.frame()
        if (
            previous is None
            or previous != self.last_frame
            or fresh.size != reference.size
        ):
            raise Unsafe("点击前页面位置已变化")
        x, y = point
        box = (x - 26, y - 14, x + 26, y + 14)
        delta = np.asarray(fresh.crop(box), dtype=np.int16) - np.asarray(
            reference.crop(box), dtype=np.int16
        )
        if np.abs(delta).mean() > 4:
            raise Unsafe("点击前目标已变化")
        state = self.state()
        if (state["url"], state["epoch"], state["width"], state["height"]) != previous:
            raise Unsafe("游戏页已变化")
        css = (x * state["width"] / fresh.width, y * state["height"] / fresh.height)
        if confirm is not None:
            if (
                expected != previous
                or not supporter(state)
                or self.pending_entry
                or state["done"]
            ):
                raise Unsafe("参战页已变化或已确认，未重复点击")
            if state.get("controlsBlocked") or (
                controls is not None and supporter_controls(state) != controls
            ):
                raise Unsafe("参战按钮被遮挡或已变化，未点击")
            ok, failed = confirm(fresh)
            if failed or ok != point:
                raise Unsafe("点击前队伍或确认按钮发生变化")
            # If Chrome exposes an OK hit target, it must be this very button.
            target = state.get("ok")
            if target and (
                abs(target[0] - css[0]) > 40 or abs(target[1] - css[1]) > 12
            ):
                raise Unsafe("确认按钮被其他对话框遮挡，未点击")
            if controls is not None:
                # Preserve the exact CSS centre rather than round-trip image pixels.
                css = controls[1]
        elif not is_finder(state["text"]) or state["ok"] or supporter(state):
            raise Unsafe("未确认英文救援列表")
        self._dispatch(css, state, confirm_entry=confirm is not None)

    def enable_ready(self, state, indicator):
        """Only a positively identified blank READY prompt can receive this tap."""
        from .battle import battle_page
        from .water import ready

        self._writable()
        if indicator.enabled or not battle_page(state):
            raise Unsafe("READY 已开启或不在战斗页面")
        image = self.frame()
        current = ready(image)
        latest = self.state()
        if (
            current is None
            or (not current.enabled and current != indicator)
            or latest["ok"]
            or latest["done"]
            or any(
                state[key] != latest[key]
                for key in ("url", "epoch", "width", "height", "turn")
            )
            or self.last_frame
            != (state["url"], state["epoch"], state["width"], state["height"])
        ):
            raise Unsafe("READY 状态已变化，未重复点击")
        if current.enabled:
            return False
        x, y = current.point
        self._dispatch(
            (x * latest["width"] / image.width, y * latest["height"] / image.height),
            latest,
        )
        return True

    def dismiss_limit(self, state):
        return self._dismiss_notice(state, has_limit, allow_limit=True)

    def dismiss_full(self, state):
        return self._dismiss_notice(state, lambda s: s.get("roomFull"), inspect_refusal=True)

    def dismiss_unclaimed(self, state):
        return self._dismiss_notice(state, unclaimed.has_notice, allow_unclaimed=True)

    def dismiss_receipt(self, state):
        dismissed = self._dismiss_notice(state, rewards.is_receipt, receipt=True)
        if dismissed and self.control_notice:
            self.control_notice("战斗结算 · 已确认奖励弹窗")
        return dismissed

    def _dismiss_notice(self, state, matches, *, receipt=False, **state_options):
        """Guard the foreground notice, not the live list behind it."""
        self._writable()
        if not receipt and (state["url"] != ASSIST and not supporter(state)):
            return False

        if not matches(state) or not state["ok"] or bool(state.get("done")) != receipt:
            return False
        for _ in range(2):
            latest = self.state(**state_options)
            if (
                not matches(latest)
                or state.get("rejectedRoom") != latest.get("rejectedRoom")
                or bool(latest.get("done")) != receipt
                or (receipt and rewards.receipt_key(state) != rewards.receipt_key(latest))
                or any(
                    state[k] != latest[k]
                    for k in ("url", "epoch", "ok", "width", "height")
                )
            ):
                return False
        self._send_click(latest["ok"], latest)
        return True

    def switch_assist(self, state, destination):
        """Only the opposite, uniquely hit-tested tab on a settled Assist view."""
        self._writable()
        source = {"recent": "finder", "finder": "recent"}.get(destination)
        field = destination + "Tab"
        latest = self.state("recent")
        if (
            not source
            or state.get("view") != source
            or state.get("url") != ASSIST
            or not state.get(field)
            or any(
                s.get(k)
                for s in (state, latest)
                for k in ("dialog", "ok", "done", "busy")
            )
            or any(
                state.get(k) != latest.get(k)
                for k in ("url", "epoch", "view", "width", "height", field)
            )
            or (
                destination == "finder"
                and state.get("recentRows") != latest.get("recentRows")
            )
        ):
            raise Unsafe("救援页面或标签位置已变化，未切换")
        self._dispatch(latest[field], latest)

    def press(self, state, field):
        self._writable()
        if field not in {"ok", "full", "attack", "refresh", "pending"}:
            raise Unsafe("未知按钮")
        if field == "refresh" and "panelVisible" in state:
            from .panel import Target

            latest = self.state("panel")
            Target.read(state).require(latest)
        else:
            latest = self.state()
        if field in ("full", "attack") and latest.get("salute"):
            raise TargetChanged("出现应援提示，重新检查")
        if (
            not state.get(field)
            or latest.get(field) != state[field]
            or any(latest[k] != state[k] for k in ("url", "epoch", "turn"))
            or (field != "ok" and (latest["ok"] or latest["done"]))
            or (field == "pending" and (latest["url"] != PENDING or latest.get("dialog")))
            or (field == "full" and (
                latest["active"] or latest["cutin"] or latest.get("dialog")
                or latest.get("attack") != state.get("attack")
                or latest.get("fullOff") != state.get("fullOff")
            ))
            or (field == "attack" and (
                latest.get("full") or latest.get("active") or latest.get("cutin")
                or latest.get("dialog") or not latest.get("turn")
                or not latest["url"].split("#")[-1].startswith(("raid/", "raid_multi/"))
            ))
            or (field == "ok" and "パーティ編成変更" in latest["text"])
        ):
            if (
                latest["url"] == state["url"]
                and not latest["ok"]
                and field in ("refresh", "full", "attack", "pending")
            ):
                raise TargetChanged("按钮或回合已变化，取消旧点击")
            if (
                field == "ok"
                and supporter(latest)
                and not latest["ok"]
                and not latest["done"]
            ):
                raise TargetChanged("确认按钮已消失，重新检测")
            raise Unsafe("页面或弹窗已变化，取消点击")
        if field == "ok" and latest["text"] != state["text"]:
            # Allow a ticking countdown behind a modal, but not a different dialog.
            def trim(text):
                return re.sub(r"\d+:\d+:\d+", "", text)

            if trim(latest["text"]) != trim(state["text"]):
                raise Unsafe("确认信息已变化")
        self._dispatch(latest[field], latest)

    def select_row(self, old, *, pbhl=False, panel=None, tiered=True):
        self._writable()
        if panel is not None:
            state = self.state("panel")
            row = panel.recheck(old, state, tiered)
            self._dispatch(
                row["point"],
                state,
                recheck_row=lambda current: panel.recheck(old, current, tiered),
            )
            return
        state = self.state("list")
        from .finder import on_list, recheck

        if not on_list(state, pbhl) or state["ok"] or is_limit(state["text"]):
            raise Unsafe("列表已被对话框遮挡")

        row = recheck(old, state["cards"], pbhl)
        self._dispatch(
            row["point"],
            state,
            recheck_row=lambda current: recheck(old, current["cards"], pbhl),
        )

    def reload(self, previous, *, recovery=False, limit=False, joined=False):
        self._writable()
        if previous.get("view") == "recent":
            current = self.state("recent")
            if (
                current.get("view") != "recent"
                or current.get("dialog")
                or current.get("busy")
            ):
                raise Unsafe("Recent 页面已切换，未刷新")
        else:
            refusal = recovery and previous.get("entryProblem") and supporter(previous)
            current = self.state(
                recovery=recovery, allow_limit=limit, inspect_refusal=bool(refusal)
            )
            if refusal and (
                "roomFull" in current
                or not current.get("entryProblem")
                or current.get("okDialog") != previous.get("okDialog")
            ):
                if "roomFull" in current:
                    raise RoomFull(current)
                raise Unsafe("选人提示已变化，未刷新")
        if current.get("salute"):
            raise TargetChanged("出现应援提示，未刷新")
        if joined:
            # A confirmed new raid can begin rendering the turn or a cut-in
            # between these reads. Guard the raid ID and document, not the HUD.
            if (not self.pending_entry or not re.fullmatch(
                    re.escape(ORIGIN) + r"/#raid(?:_multi)?/\d+/?", previous["url"])):
                raise Unsafe("无法核实参战，未刷新")
            if (current.get("dialog") or current["ok"] or current["done"]
                    or current["url"] != previous["url"] or current["epoch"] != previous["epoch"]):
                raise TargetChanged("进场画面变化，重新检查")
        limit_ok = limit and has_limit(previous) and has_limit(current)
        if limit and not limit_ok:
            raise Unsafe("上限提示已变化，未刷新")
        if not current.get("epoch") or current["epoch"] == self.reload_epoch:
            raise Unsafe("无法确认上一次刷新完成，未重复刷新")
        if (
            (current["url"], current["epoch"]) != (previous["url"], previous["epoch"])
            or (not joined and current["turn"] != previous["turn"])
            or (
                current["ok"]
                and not limit_ok
                and not (recovery and current.get("entryProblem"))
                and not (recovery and TRANSIENT.search(current["text"]))
            )
            or current["done"]
            or (not joined and not recovery and current["cutin"] != previous["cutin"])
        ):
            raise Unsafe("刷新前页面已变化")
        self._writable()
        self.reload_epoch = current["epoch"]
        self.tab.send("Page.reload", {"ignoreCache": False})

    def navigate(self, url, *, recovery=False, after_refusal=None):
        self._writable()
        if url not in (ASSIST, PENDING):
            raise Unsafe("未允许的目标页面")
        current = self.state(recovery=recovery)
        if self.runtime and not recovery:
            for _ in range(8):
                if not drops.RAID_RESULT.fullmatch(current["url"]) or (
                    (current.get("goldBricks") or {}).get("ready") or current.get("dialog")
                ):
                    break
                self.sleep(0.2)
                current = self.state()
        if after_refusal is not None and (
            url != ASSIST
            or not supporter(current)
            or current["done"]
            or current.get("dialog")
            or current.get("controlsBlocked")
            or (current["ok"] and not current.get("cancel"))
            or any(
                current.get(k) != after_refusal.get(k)
                for k in ("url", "epoch", "cancel", "ok", "turn")
            )
        ):
            raise Unsafe("选人页或按钮已变化，未跳转")
        if (current.get("salute") and url == ASSIST and self.control_notice
                and not recovery and after_refusal is None):
            # A wipe can render just after the last TURN 2 sample.
            from .battle import salute_if_present
            previous_url = current["url"]
            salute_if_present(self, current, self.control_notice)
            current = self.state()
            if current["url"] != previous_url and not current.get("done"):
                raise Unsafe("应援期间页面变化，未跳转")
        if current.get("salute"):
            raise Unsafe("应援弹窗尚未处理，未跳转")
        if not recovery and after_refusal is None:
            if rewards.return_to_list(self, current, url):
                return
            if rewards.is_receipt(current):
                current = self.state()
        if current["ok"] and not (
            after_refusal is not None
            or current["done"]
            or (recovery and TRANSIENT.search(current["text"]))
        ):
            raise Unsafe("出现未处理的确认窗口，未跳转")
        self._writable()
        reply = self.tab.send("Page.navigate", {"url": url})
        if reply.get("errorText"):
            raise Unsafe("返回救援列表失败")

    def press_result_link(self, state, destination):
        point = rewards.result_link(state, destination)
        if not point:
            raise Unsafe("无法确认结算返回按钮，未点击")
        self._dispatch(point, state)

    def reload_result_list(self, state):
        """Reload a list hash once when its previous result still covers the page."""
        self._writable()
        current = self.state()
        if (
            self.pending_entry or current["url"] not in (ASSIST, PENDING)
            or not rewards.rendered_result(current) or current.get("dialog") or current.get("ok")
            or not current.get("epoch") or current["epoch"] == self.reload_epoch
            or any(state[key] != current[key] for key in ("url", "epoch"))
        ):
            raise Unsafe("无法确认结算残留画面，未刷新")
        self.reload_epoch = current["epoch"]
        self.tab.send("Page.reload", {"ignoreCache": False})
