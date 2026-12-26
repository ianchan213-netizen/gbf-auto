"""One dedicated tab. Check the URL and verification state before every input."""

from __future__ import annotations

import base64
import io
import json
import re
import time
from pathlib import Path

import numpy as np
from PIL import Image

from raid_session import TRANSIENT, Stalled, is_finder, safe_text
from raid_vision import Unsafe, VerificationRequired, check_heading

from . import notice, policy
from .browser import ORIGIN, official
from .limits import BackupLimit, has_limit, is_limit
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


def supporter_controls(state):
    """Limit the button-based fallback to the observed Seofon raid route."""
    if (
        not supporter(state)
        or not re.search(r"#quest/supporter_raid/\d+/305411(?:/|$)", state["url"])
        or state.get("controlsBlocked")
        or state.get("dialog")
        or not state.get("ok")
        or not state.get("cancel")
        or not re.search(r"\bEP\s*:?\s*\d+", state["text"], re.I)
        or not re.search(
            r"drop items|elixir uses allowed|strike time", state["text"], re.I
        )
    ):
        return None
    return tuple(state["cancel"]), tuple(state["ok"])


PROBE = (
    with_targets(Path(__file__).with_suffix(".js").read_text(encoding="utf-8"))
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


def loading(state):
    return not state["text"].strip() or bool(
        re.fullmatch(
            r"\s*(?:now\s+)?(?:loading|読み込み中)[. …]*\s*",
            state["text"],
            re.IGNORECASE,
        )
    )


def validate(data, *, siete, recovery=False):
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
    text = data.get("text") or ""
    if LOGIN.search(text):
        raise Unsafe("请在专用 Chrome 中手动登录")
    if "パーティ編成変更" in text:
        raise Unsafe("游戏要求变更编成，未替你确认，请手动检查")
    if text.strip():
        data["text"] = safe_text(
            text, siete=siete or is_limit(text), allow_transient=recovery
        )
    else:
        data["text"] = ""
    data["done"] = bool(data.get("done")) or policy.is_result(text, data["url"])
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
        self.break_notice = None

    def check(self):
        # Timed automatic breaks happen only at a list boundary. A manual
        # break or user stop always takes immediate priority.
        if self.break_notice is None or self.clock.until is not None:
            self.clock.check()
        if self.stop.is_set():
            raise Unsafe("用户已停止")
        if self.tab.closed:
            raise Unsafe("与专用 Chrome 的连接已断开")

    def scheduled_break(self):
        if self.break_notice is None or not self.clock.due():
            return
        self.check()
        if self.pending_entry:
            raise Unsafe("参战结果未确认，不自动恢复")
        self.clock.rest()
        self.break_notice(
            f"定时休息 {self.clock.last_minutes} 分钟 · 结束后复查当前列表"
        )
        while self.clock.left() > 0:
            if self.stop.wait(min(0.25, self.clock.left())) or self.tab.closed:
                raise Unsafe("已取消定时恢复")
        if self.stop.is_set() or self.tab.closed:
            raise Unsafe("已取消定时恢复")
        self.clock.start()
        self.check()
        self.break_notice("休息结束 · 正在重新核对游戏页面")

    def sleep(self, seconds):
        start = time.monotonic()
        deadline = start + seconds
        next_check = start + 10
        while True:
            self.check()
            now = time.monotonic()
            if now >= deadline:
                return
            if now >= next_check:
                # The three-raid cooldown may last minutes. Only observe it here.
                self.state(allow_limit=True, recovery=True)
                next_check = now + 10
                continue
            self.stop.wait(min(0.1, deadline - now))

    def state(self, request="state", *, recovery=False, allow_limit=False):
        self.check()
        if request not in {
            "list",
            "state",
            "panel",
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
                if request not in {"state", "list", "panel", "recent"} or not re.search(
                    r"Execution context was destroyed|Cannot find context",
                    str(exc),
                    re.IGNORECASE,
                ):
                    raise
                if attempt == 2:
                    raise Stalled("等待新页面超时") from exc
                self.sleep(0.3)
        self.check()
        result = validate(data, siete=self.siete, recovery=recovery)
        if (
            notice.FILE.is_file()
            and (result["url"] == ASSIST or supporter(result))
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
        if not self.readonly and not allow_limit and has_limit(result):
            raise BackupLimit("同时救援已达三场")
        return result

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

    def _dispatch(self, point, state, *, recheck_row=None):
        self._writable()
        x, y = point
        if not (0 < x < state["width"] and 0 < y < state["height"]):
            raise Unsafe("目标不在游戏可见区域内")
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
        guard = self.state(request, allow_limit=has_limit(state))
        if has_limit(guard) != has_limit(state) or any(
            guard.get(key) != state.get(key)
            for key in (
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
                "full",
                "cutin",
                "cancel",
                "controlsBlocked",
                "pending",
                "refresh",
            )
        ):
            raise Unsafe("点击前页面发生变化，已取消")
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
        self._writable()
        args = {"x": x, "y": y, "button": "left", "clickCount": 1}
        self.tab.send(
            "Input.dispatchMouseEvent", dict(args, type="mousePressed", buttons=1)
        )
        # Always balance a button down even if Stop was pressed meanwhile.
        self.tab.send(
            "Input.dispatchMouseEvent", dict(args, type="mouseReleased", buttons=0)
        )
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
            self.pending_entry = True
        elif not is_finder(state["text"]) or state["ok"] or supporter(state):
            raise Unsafe("未确认英文救援列表")
        self._dispatch(css, state)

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
        self._writable()
        latest = self.state(allow_limit=True)
        if not (
            has_limit(state)
            and has_limit(latest)
            and latest["ok"]
            and all(
                state[k] == latest[k] for k in ("url", "epoch", "ok", "width", "height")
            )
        ):
            return False
        self._dispatch(latest["ok"], latest)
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
        if field not in {"ok", "full", "refresh", "pending"}:
            raise Unsafe("未知按钮")
        if field == "refresh" and "panelVisible" in state:
            from .panel import Target

            latest = self.state("panel")
            Target.read(state).require(latest)
        else:
            latest = self.state()
        if (
            not state.get(field)
            or latest.get(field) != state[field]
            or any(latest[k] != state[k] for k in ("url", "epoch", "turn"))
            or (field != "ok" and (latest["ok"] or latest["done"]))
            or (field == "full" and (latest["active"] or latest["cutin"]))
            or (field == "ok" and "パーティ編成変更" in latest["text"])
        ):
            if (
                latest["url"] == state["url"]
                and not latest["ok"]
                and field in ("refresh", "full", "pending")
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

    def reload(self, previous, *, recovery=False, limit=False):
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
            current = self.state(recovery=recovery, allow_limit=limit)
        limit_ok = limit and has_limit(previous) and has_limit(current)
        if limit and not limit_ok:
            raise Unsafe("上限提示已变化，未刷新")
        if not current.get("epoch") or current["epoch"] == self.reload_epoch:
            raise Unsafe("无法确认上一次刷新完成，未重复刷新")
        if (
            (current["url"], current["epoch"], current["turn"])
            != (previous["url"], previous["epoch"], previous["turn"])
            or (
                current["ok"]
                and not limit_ok
                and not (recovery and TRANSIENT.search(current["text"]))
            )
            or current["done"]
            or (not recovery and current["cutin"] != previous["cutin"])
        ):
            raise Unsafe("刷新前页面已变化")
        self._writable()
        self.reload_epoch = current["epoch"]
        self.tab.send("Page.reload", {"ignoreCache": False})

    def navigate(self, url, *, recovery=False):
        self._writable()
        if url not in (ASSIST, PENDING):
            raise Unsafe("未允许的目标页面")
        current = self.state(recovery=recovery)
        if current["ok"] and not (
            current["done"] or (recovery and TRANSIENT.search(current["text"]))
        ):
            raise Unsafe("出现未处理的确认窗口，未跳转")
        self._writable()
        reply = self.tab.send("Page.navigate", {"url": url})
        if reply.get("errorText"):
            raise Unsafe("返回救援列表失败")
