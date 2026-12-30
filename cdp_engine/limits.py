"""Handle a room refusal separately from the simultaneous raid limit."""

import random

from raid_vision import Unsafe

from .policy import is_limit


def has_limit(state):
    return state.get("limit_image") in ("en", "jp") or is_limit(state["text"])


class BackupLimit(Unsafe):
    """Interrupt every stage, including a pending confirmation and refresh waits."""


class RoomFull(Unsafe):
    def __init__(self, state):
        super().__init__("当前房间已满")
        self.state = state


def return_to_assist(page, previous, *, refreshed=False):
    """Do not acknowledge an underlying party OK or advance into a battle."""
    from .page import ASSIST, loading, supporter

    for step in range(40):
        page.sleep(0.25)
        state = page.state(inspect_refusal=True)
        if refreshed and state["epoch"] == previous["epoch"]:
            continue
        if loading(state):
            continue
        if state.get("done") or state["url"] not in (ASSIST, previous["url"]):
            raise Unsafe("已离开选人页或救援列表，未继续")
        if state.get("entryProblem"):
            raise Unsafe("刷新后仍提示已结束或资源不足，未重复刷新")
        if "roomFull" in state:
            if refreshed:
                raise RoomFull(state)
            continue  # The same OK may linger during its exit animation.
        if state.get("dialog"):
            raise Unsafe("出现其他弹窗，未继续操作")
        if state["url"] == ASSIST and not state["ok"]:
            return
        if step >= 5 and supporter(state) and supporter(previous):
            page.navigate(ASSIST, after_refusal=state)
            return
    raise Unsafe("等待退回救援列表超时，未重复操作")


def handle_full(page, first, emit):
    """Single-room rejection: one scoped OK, no F5 or capacity cooldown."""
    current = first
    for _ in range(8):
        if (current["url"], current["epoch"]) != (first["url"], first["epoch"]):
            raise Unsafe("满员弹窗页面已变化，未操作")
        if "roomFull" not in current:
            break
        if current["roomFull"] and page.dismiss_full(current):
            page.pending_entry = False
            reason = "房间已满或已结束" if current.get("rejectedRoom") else "房间已满"
            emit(reason + " · 已点一次弹窗 OK，返回 Finder")
            return_to_assist(page, current)
            return
        page.sleep(0.2)
        current = page.state(inspect_refusal=True)
    raise Unsafe("未能确认满员弹窗的独立 OK，未点击或刷新")


def handle_limit(page, bounds, emit):
    from .page import ASSIST, loading, supporter

    first = page.state(allow_limit=True)
    if first["url"] != ASSIST and not supporter(first):
        raise Unsafe("三场上限出现在未知页面，未操作")
    page.pending_entry = False  # The game explicitly declined entry.
    dismissed = False
    for _ in range(8):
        current = page.state(allow_limit=True)
        if not has_limit(current):
            break
        if (first["url"], first["epoch"]) != (current["url"], current["epoch"]):
            raise Unsafe("上限弹窗位置已变化，未点击")
        if current["ok"] and page.dismiss_limit(current):
            dismissed = True
            break
        page.sleep(0.25)
    delay = random.randint(*bounds)
    emit(
        ("三场上限 · 已确认一次" if dismissed else "三场上限 · 未重复确认")
        + f"，等待 {delay} 秒后复查"
    )
    page.capacity_wait(delay)
    current = page.state(allow_limit=True)
    if has_limit(current):
        if (current["url"], current["epoch"]) != (first["url"], first["epoch"]):
            raise Unsafe("等待期间页面已切换，未刷新")
        emit("三场上限弹窗仍在，刷新一次")
        page.reload(current, limit=True)
        for _ in range(40):
            page.sleep(0.5)
            result = page.state(allow_limit=True)
            if result["epoch"] != current["epoch"] and not loading(result):
                if has_limit(result):
                    raise Unsafe("刷新后仍显示三场上限，未再次点击")
                current = result
                break
        else:
            raise Unsafe("等待上限页面刷新超时")
    if current["ok"] or (current["url"] != ASSIST and not supporter(current)):
        raise Unsafe("等待后页面变化，请手动确认")
    if current["url"] != ASSIST:
        page.navigate(ASSIST)
    from .recent import wait_for_space

    emit("三场上限等待结束，检查 Recent 的 Joined 房间")
    wait_for_space(page, emit)
