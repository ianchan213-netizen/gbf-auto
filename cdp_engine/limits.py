"""Only the known three-raid notice may be acknowledged by this handler."""

import random

from raid_vision import Unsafe

from .policy import is_limit


def has_limit(state):
    return state.get("limit_image") in ("en", "jp") or is_limit(state["text"])


class BackupLimit(Unsafe):
    """Interrupt every stage, including a pending confirmation and refresh waits."""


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
    page.sleep(delay)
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
