"""Check the English raid confirmation on a stable supporter route."""

from functools import partial

from raid_session import Stalled, ep_notice, is_finder, is_party
from raid_vision import PartyNotReady, Unsafe, party_from_buttons

from .page import ASSIST, current_raid_ok, loading, supporter, supporter_controls


def inspect_entry(state, image, check_party, *, seofon=False):
    """Only English Seofon may fall back to an independently verified button pair."""
    if state.get("controlsBlocked"):
        raise PartyNotReady("网页按钮被遮挡、禁用或不唯一")
    try:
        result = check_party(image)
    except PartyNotReady:
        controls = supporter_controls(state) if seofon else None
        if not controls:
            raise
        cancel, ok = [
            (x * image.width / state["width"], y * image.height / state["height"])
            for x, y in controls
        ]
        verify = partial(party_from_buttons, cancel=cancel, ok=ok)
        return verify(image), verify, controls
    return result, check_party, None


def dimensions(state, image):
    targets = (
        "、".join(
            label
            for key, label in (("cancel", "Cancel"), ("ok", "OK"))
            if state.get(key)
        )
        or "未检出"
    )
    return (
        f"网页 {state['width']}×{state['height']}，截图 {image.width}×{image.height}"
        f" · 网页按钮 {targets}"
    )


def confirm_entry(
    page, check_party, emit, now, team_message, *, seofon=False, current_team=False,
    fast=False,
):
    """Use the game's OK for current-team raids, with image fallback for older layouts."""
    deadline = now() + 18
    route = None
    previous = None
    partial_list = False
    reason = "页面尚未就绪"
    frames = 0
    while now() < deadline:
        page.sleep(0.05 if fast else 0.3)
        state = page.state()
        text = state["text"]
        if not supporter(state):
            if route is not None:
                raise Unsafe("确认期间已离开参战页，未点击")
            if not state["ok"] and not state["done"]:
                if state["url"] == ASSIST:
                    # Chrome sometimes paints the side menu before changing the hash.
                    partial_list = not (loading(state) or is_finder(text))
                    continue
                if loading(state) or ep_notice(text):
                    continue
            raise Unsafe("选房后未进入参战页或出现未知弹窗，未点击")
        current = (state["url"], state["epoch"], state["width"], state["height"])
        if route is None:
            route = current
            # Time spent waiting for the hash change is not a failed image read.
            deadline = now() + 18
            emit(
                "已进入参战页 · 等待参战 OK"
                if current_team
                else "已进入参战页 · 等待编成及 Cancel、OK 显示"
            )
        if current != route or state["done"]:
            raise Unsafe("参战房间或窗口已变化，未点击")
        if current_team and current_raid_ok(state):
            page.confirm_current_raid(state)
            emit(f"{team_message} · 已点网页 OK")
            return state["url"]
        if fast:
            # A pending supporter screen often takes several frames to paint.
            # Never interpret a loading frame or a different modal as entry.
            if state.get("dialog") and not state.get("partyDialog") and state.get("ok"):
                raise Unsafe("选人页出现其他弹窗，未点参战 OK")
            continue
        if current_team and state.get("dialog") and not state.get("partyDialog"):
            raise Unsafe("编成页上有其他弹窗，未点参战 OK")
        image = page.frame()
        frames += 1
        try:
            (ok, failed), verify, controls = inspect_entry(
                state, image, check_party, seofon=seofon
            )
        except PartyNotReady as exc:
            reason = str(exc)
            previous = None
            continue
        if failed:
            raise Unsafe("队伍不一致 · " + "、".join(failed))
        reason = "未能连续两次核对同一组按钮"
        if now() >= deadline:
            break
        signature = (ok, image.size, controls)
        if previous == signature:
            if controls:
                emit("七剑 · 已核对网页上的 EP 信息、Cancel 和 OK 位置及两次按钮截图")
            elif not is_party(text):
                emit("网页按钮文字不全 · 已通过参战网址及两次画面核对")
            emit(team_message)
            page.click(ok, image, confirm=verify, expected=route, controls=controls)
            return
        previous = signature
    if route is not None:
        emit(f"参战页复查 {frames} 次 · {dimensions(state, image)}")
        raise Unsafe(f"参战页等待 18 秒 · {reason}，未点击")
    if partial_list:
        raise Unsafe("救援列表已变化，未能确认参战页，未点击")
    raise Stalled("等待进入参战页超时")
