"""Recognize single-action reward summaries shown after a battle."""

import re
import unicodedata

from raid_session import is_finder
from raid_vision import Unsafe

NUMBER = r"[0-9][0-9,]*"
GAIN = rf"\+\s*{NUMBER}"
BONUS = rf"(?:\s*\(ボーナス\s*{GAIN}\))?"
AWARD = (
    rf"(?:栄誉の輝き|武勲の輝き|[A-Z]{{1,4}}P)\s*{GAIN}{BONUS}"
    r"(?:\s*\((?:日|週|月)の上限に達しました\))?"
)
EXPERIENCE = re.compile(
    rf"(?P<experience>獲得経験値\s+(?:Rankポイント\s*)?{GAIN}{BONUS}"
    rf"\s+(?:EXP\s*)?{GAIN}{BONUS})"
    rf"(?:\s+{AWARD})*(?:\s+OK)?"
)
# The 2x tags and Rank Points / EXP labels can be background images.
# Require both gains and the heading even when those labels are absent.
MULTIPLIER = r"(?:(?:\d+[x×]|[x×]\d+)\s*↑?\s*)?"
EN_GAIN = rf"{GAIN}(?:\s*\(\s*Bonus\s*{GAIN}\s*\))?"
EN_EXPERIENCE = re.compile(
    rf"EXP Gained\s*{MULTIPLIER}(?:Rank Points?\s*)?{EN_GAIN}"
    rf"\s*{MULTIPLIER}(?:EXP\s*)?{EN_GAIN}(?:\s*OK)?", re.I
)
EVENT_ITEMS = re.compile(
    rf"Event Items(?:\s*(?:HONOR\s*)?You got\s+{NUMBER}\s+"
    r"(?:honors?|(?:[a-z]+ )?tokens?(?: for (?:starting the battle|winning|being MVP))?)!)+"
    r"(?:\s*OK)?", re.I
)
SNAKE_REWARD = re.compile(
    r"アイテムゲット\s+(?:.*?\s+)?"
    r"ツチノコの抜け殻\s*を\s*ゲットしました!(?:\s+OK)?"
)


def is_receipt(state):
    return bool(
        state.get("done")
        and state.get("dialog")
        and state.get("ok")
        and result_route(state)
        and receipt_key(state)
    )


def receipt_key(state):
    text = " ".join(unicodedata.normalize("NFKC", state.get("okDialog") or "").split())
    match = EXPERIENCE.fullmatch(text)
    if match:
        return match["experience"]
    if EN_EXPERIENCE.fullmatch(text) or EVENT_ITEMS.fullmatch(text):
        return text
    if SNAKE_REWARD.fullmatch(text):
        return "ツチノコの抜け殻"
    return None


def result_route(state):
    from .page import ASSIST, PENDING

    return state.get("url") in (ASSIST, PENDING) or bool(re.fullmatch(
        re.escape(ASSIST.split("#")[0]) + r"#result_multi/(?:empty/)?[0-9]+/?",
        state.get("url", ""),
    ))


def rendered_result(state):
    return bool(state.get("resultView") and result_route(state))


def result_link(state, destination):
    from .page import ASSIST, PENDING

    name = {ASSIST: "finder", PENDING: "pending"}.get(destination)
    if name and rendered_result(state) and not (state.get("dialog") or state.get("ok")):
        return (state.get("resultLinks") or {}).get(name)
    return None


def list_ready(state, destination):
    from .page import PENDING

    if state["url"] != destination or rendered_result(state):
        return False
    if destination == PENDING:
        return bool(state.get("pendingReady"))
    text = state["text"]
    return is_finder(text) or ("救援依頼一覧" in text and "救援検索" in text)


def return_to_list(page, state, destination):
    """Resolve a visible result, including frames left behind on a list hash."""
    if not (is_receipt(state) or rendered_result(state)):
        return False
    if is_receipt(state):
        state = settle_receipts(page, state)
    if state.get("dialog") or state.get("ok"):
        raise Unsafe("结算出现未识别弹窗，未继续")
    if list_ready(state, destination):
        return True
    if result_link(state, destination):
        page.press_result_link(state, destination)
    elif state["url"] != destination:
        return False
    for attempt, polls in enumerate((12, 30)):
        for _ in range(polls):
            page.sleep(0.25)
            state = page.state()
            if is_receipt(state):
                state = settle_receipts(page, state)
            if state.get("ok") or state.get("dialog"):
                raise Unsafe("返回列表时出现未识别弹窗，未继续")
            if not result_route(state):
                raise Unsafe("结算页面已切换，未继续")
            if list_ready(state, destination):
                return True
        if state["url"] != destination:
            break
        if attempt == 0 and rendered_result(state):
            page.reload_result_list(state)
    raise Unsafe("结算画面未退回列表，未重复操作")


def settle_receipts(page, state):
    """A result can display experience and a separate limited item reward."""
    seen = set()
    for _ in range(4):
        if not is_receipt(state):
            return state
        key = receipt_key(state)
        if key in seen:
            break
        seen.add(key)
        state = _acknowledge_receipt(page, state)
    if not (state.get("dialog") or state.get("ok")):
        return state
    raise Unsafe("结算弹窗仍未关闭，未重复点击")


def _acknowledge_receipt(page, state):
    """Dismiss one receipt and wait for it to close or for the next receipt."""
    from .page import ASSIST, PENDING

    first = state
    for _ in range(8):
        if is_receipt(state) and page.dismiss_receipt(state):
            break
        page.sleep(0.25)
        state = page.state()
        if not (state.get("dialog") or state.get("ok")):
            return state
        if (
            state["epoch"] != first["epoch"]
            or state["url"] not in (first["url"], ASSIST, PENDING)
            or (state.get("okDialog") is not None
                and receipt_key(state) != receipt_key(first))
        ):
            raise Unsafe("结算弹窗已变化，未点击")
    else:
        raise Unsafe("结算弹窗尚未稳定，未点击")
    for _ in range(16):
        page.sleep(0.25)
        latest = page.state()
        if not (latest.get("dialog") or latest.get("ok")):
            return latest
        if is_receipt(latest) and receipt_key(latest) != receipt_key(first):
            return latest
        if latest.get("ok") and latest.get("okDialog") is not None and not is_receipt(latest):
            raise Unsafe("出现其他结算弹窗，未继续")
    raise Unsafe("结算弹窗仍未关闭，未重复点击")
