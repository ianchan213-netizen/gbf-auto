"""Shared participant support handling for the Finder and preset CDP clients."""
import re


class SaluteError(RuntimeError):
    """A support prompt could not be confirmed without risking a second input."""


def same_action(previous, current):
    return (bool(current.get("salute") and current["salute"].get("point"))
            and not (current.get("done") or current.get("result"))
            and all(current.get(k) == previous.get(k) for k in
                    ("url", "epoch", "width", "height", "w", "h", "salute")))


def acknowledge(state, *, read, press, sleep, emit):
    """Wait for a uniquely identified action and acknowledgement, never double-send."""
    url = state.get("url") or ""
    if not state.get("salute") or not re.fullmatch(
            r"https://game\.granbluefantasy\.jp/#raid(?:_multi)?/\d+/?", url):
        return False
    sent = False
    for _ in range(60):
        if state.get("done") or state.get("result"):
            return True
        if state.get("url") != url:
            raise SaluteError("应援期间战斗已切换，未继续")
        action = state.get("salute")
        if not action:
            if not state.get("dialog") and not state.get("ok"):
                if sent:
                    emit("已确认应援弹窗关闭，返回救援列表")
                return sent
        elif not sent and action.get("point"):
            sent = press(state)
            if sent:
                emit("已点一次 " + ("応援する" if action["lang"] == "ja" else "Salute"))
        sleep(.1)
        state = read()
    raise SaluteError("应援弹窗未关闭，未重复点击" if sent else "未确认可点击的应援按钮")
