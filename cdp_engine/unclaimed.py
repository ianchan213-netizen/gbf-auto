"""Recover from the game's unclaimed-battle refusal."""

import re
import unicodedata
from urllib.parse import urlsplit

from raid_vision import Unsafe

from . import rewards


MESSAGE = re.compile(r"未確認バトルを確認して(?:下さい|ください)[。.!]?")
DIALOG = re.compile(r"(?:マルチバトル\s*)?" + MESSAGE.pattern + r"(?:\s*OK)?")


class UnclaimedLimit(Unsafe):
    """Entry was refused until outstanding results are checked."""

    def __init__(self, state):
        super().__init__("需要确认未领取的战斗结算")
        self.state = state


def has_notice(state):
    if not state.get("dialog") or state.get("done"):
        return False
    modal = state.get("okDialog")
    if modal is not None:
        return bool(DIALOG.fullmatch(unicodedata.normalize("NFKC", modal).strip()))
    # The text can render before its OK becomes hit-testable.
    return not state.get("ok") and bool(MESSAGE.search(state["text"]))


def open_list(page, first, emit):
    from .page import ASSIST, PENDING, supporter

    dismissed_at = None
    navigated = False
    for step in range(20):
        if step:
            page.sleep(0.25)
        state = page.state(allow_unclaimed=True)
        if state["url"] == PENDING:
            if dismissed_at is not None and rewards.return_to_list(page, state, PENDING):
                continue
            if state.get("dialog") or state.get("ok"):
                continue
            return
        if (
            state["url"] not in (ASSIST, first["url"])
            or state["epoch"] != first["epoch"]
            or state.get("done")
        ):
            break
        if dismissed_at is None and has_notice(state) and page.dismiss_unclaimed(state):
            dismissed_at = step
            emit("未确认战斗已达上限 · 已确认一次，等待列表")
        elif not has_notice(state):
            if state.get("dialog") or state.get("ok"):
                break
            if (
                dismissed_at is not None
                and step - dismissed_at >= 4
                and not navigated
                and (state["url"] == ASSIST or supporter(state))
            ):
                page.navigate(PENDING)
                navigated = True
    raise Unsafe("未能打开未确认战斗列表，请检查页面")


def clear(page, maximum, emit):
    from .page import PENDING

    emit("正在查看未确认战斗")
    checked = 0
    for _ in range(maximum):
        if page.state()["url"] != PENDING:
            page.navigate(PENDING)
        page.sleep(2.5)
        for _ in range(20):
            state = page.state()
            if rewards.return_to_list(page, state, PENDING):
                state = page.state()
            if state.get("ok") or state.get("dialog"):
                raise Unsafe("未确认战斗列表出现弹窗，请手动处理")
            if state["url"] == PENDING and state.get("pendingReady"):
                break
            page.sleep(0.4)
        else:
            raise Unsafe("未能确认未确认战斗列表")
        if not state.get("pending"):
            break
        page.at_list()
        page.press(state, "pending")
        for _ in range(20):
            page.sleep(0.5)
            result = page.state()
            if rewards.is_experience(result):
                rewards.acknowledge_experience(page, result)
                checked += 1
                break
            if result.get("ok") or result.get("dialog"):
                raise Unsafe("未确认战斗结算出现弹窗，请手动处理")
            if rewards.rendered_result(result) or (re.fullmatch(
                r"result_multi/(?:empty/)?[0-9]+/?", urlsplit(result["url"]).fragment
            ) and re.search(
                r"獲得できる報酬はありません|獲得アイテム|獲得経験値|quest result|no loot",
                result["text"], re.IGNORECASE,
            )):
                checked += 1
                break
        else:
            raise Unsafe("未能确认战斗结算")
    emit(f"未确认战斗 · 已核实 {checked} 件")
