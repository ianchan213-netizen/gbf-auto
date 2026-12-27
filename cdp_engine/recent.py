"""Read Recent after a three-raid refusal. No room actions are permitted here."""

import numpy as np
from PIL import Image

from raid_vision import Unsafe

from .page import ASSIST, loading

POLL = 30
_CHECKS = 30
# Horizontal colour averages of the small Joined and EP tags. These are not
# player portraits, names or full screenshots. Fall back to pixels for sprites.
_JOINED = np.array(
    [
        (215, 199, 197),
        (241, 234, 222),
        (226, 204, 165),
        (213, 176, 129),
        (181, 141, 108),
        (179, 145, 117),
        (162, 126, 100),
        (167, 128, 99),
        (163, 113, 48),
        (224, 166, 62),
        (146, 108, 48),
    ]
)
_COST = np.array(
    [
        (232, 206, 116),
        (224, 196, 103),
        (214, 184, 106),
        (167, 130, 74),
        (185, 137, 81),
        (170, 113, 56),
        (176, 125, 62),
        (159, 124, 54),
        (157, 127, 47),
        (154, 125, 33),
        (123, 88, 33),
    ]
)
_DARK_COST = np.array(
    [
        (75, 75, 78),
        (72, 72, 71),
        (71, 69, 67),
        (123, 110, 107),
        (122, 97, 94),
        (125, 91, 86),
        (98, 69, 63),
        (81, 68, 63),
        (69, 62, 61),
        (35, 30, 28),
        (39, 20, 18),
    ]
)


def badge(im, rect, viewport, dimensions):
    """True for Joined, False for an identified cost label, None for unknown."""
    x, y, w, h = rect
    if not w or not 0.16 <= h / w <= 0.38:
        return None
    sx, sy = im.width / dimensions[0], im.height / dimensions[1]
    left, right = x + 0.74 * w, x + 0.85 * w
    top = max(y + 0.18 * h, viewport[0], 0)
    bottom = min(y + 0.66 * h, viewport[1], dimensions[1])
    if left < 0 or right > dimensions[0]:
        return None
    rect = tuple(map(round, (left * sx, top * sy, right * sx, bottom * sy)))
    height = round((bottom - top) * 440 / w)
    if height < 22 or rect[3] - rect[1] < 12:
        return None
    stripe = im.crop(rect).resize((12, height), Image.Resampling.BILINEAR)
    colors = np.asarray(stripe.convert("RGB"), dtype=float).mean(axis=1)
    bands = np.lib.stride_tricks.sliding_window_view(colors, 22, axis=0)
    bands = bands.reshape(-1, 3, 11, 2).mean(axis=3).transpose(0, 2, 1)

    def error(sample):
        return np.abs(bands - sample).mean(axis=(1, 2)).min()

    joined, cost = error(_JOINED), error(_COST)
    if joined < 23 and joined + 4 < cost:
        return True
    if cost < 19 and cost + 6 < joined:
        return False
    # A dark EP badge has a grey bar, white lettering and small red pips.
    # Check those pips in the original pixels of the matching band. Averaging
    # the whole stripe down to 12 pixels can erase them or include chat.
    if joined > 38:
        errors = np.abs(bands - _DARK_COST).mean(axis=(1, 2))
        i = int(errors.argmin())
        if errors[i] < 17:
            band_top = rect[1] + round((i + 4) * (rect[3] - rect[1]) / height)
            band_bottom = rect[1] + round((i + 17) * (rect[3] - rect[1]) / height)
            end = min(im.width, round((x + 0.93 * w) * sx))
            band = im.crop((rect[0], band_top, end, band_bottom)).convert("RGB")
            r, g, b = np.asarray(band).transpose(2, 0, 1)
            red = (r > 165) & (g < 105) & (b < 105)
            white = (r > 175) & (g > 175) & (b > 175)
            if red.sum() >= 3 and white.sum() >= 3:
                return False
    return None


def _pending(s, previous_epoch):
    if s.get("ok") or s.get("dialog"):
        raise Unsafe("Recent 检查出现未知弹窗，未操作")
    if loading(s):
        return "救援页面仍在加载"
    if s["url"] != ASSIST or s.get("done"):
        raise Unsafe("已离开救援列表，停止检查 Joined")
    if not s.get("epoch") or s["epoch"] == previous_epoch:
        return "尚未读到刷新后的新页面"
    if s.get("busy"):
        return "列表仍有加载标记"
    if s.get("view") not in ("recent", "finder"):
        return "未识别当前救援标签"
    if s["view"] == "recent":
        rows = s["recentRows"]
        if not rows and not s.get("emptyList"):
            return "Recent 暂无房间，也没有空列表提示"
        if any(not r["name"] for r in rows):
            return "Recent 房间名称尚未加载"
    return None


def _stable(page, wanted=None, previous_epoch=None, *, emit=None, retry_tab=False):
    """Require two consistent reads. Allow extra time at tab/reload boundaries."""
    last = None
    checks = _CHECKS * (3 if emit is not None else 1)
    for i in range(1, checks + 1):
        s = page.state("recent")
        pending = _pending(s, previous_epoch)
        steady = not pending and last is not None and _same(last, s)
        if steady:
            if not wanted or s["view"] == wanted:
                return s
            # A click can be swallowed by Finder while it finishes mounting.
            # Only return a confirmed Finder to the caller for one fresh attempt.
            if (
                retry_tab
                and i >= _CHECKS
                and s["view"] == "finder"
                and s.get("recentTab")
            ):
                return s
        last = None if pending else s
        if i % _CHECKS == 0:
            reason = pending or (
                f"当前仍在 {s['view'].title()}，等待切换到 {wanted.title()}"
                if wanted and s["view"] != wanted
                else "列表或标签位置仍在变化"
            )
            if i == checks:
                raise Unsafe(f"未能确认 Recent / Finder 列表 · {reason}，未继续搜怪")
            emit(f"三场上限复查 · {reason}，继续等候，不重复刷新")
            page.scheduled_break()
            last = None
        page.sleep(0.4)


def _same(a, b):
    return all(
        a.get(k) == b.get(k)
        for k in (
            "url",
            "epoch",
            "view",
            "width",
            "height",
            "busy",
            "recentRows",
            "emptyList",
            "viewport",
            "scroll",
            "more",
            "finderTab",
            "recentTab",
        )
    )


def _keys(state):
    return tuple(
        (row["key"], row["name"], row["joined"]) for row in state["recentRows"]
    )


def _scroll(page, state, request):
    page.state(request)
    page.sleep(0.35)
    after = _stable(page, "recent")
    if after["epoch"] != state["epoch"] or _keys(state) != _keys(after):
        raise Unsafe("Recent 房间列表发生变化，未使用旧计数")
    return after


def count(page, state):
    """Scan all loaded rows, not just what fits on screen. Stop once full."""
    if state["scroll"] > 0:
        state = _scroll(page, state, "recentTop")
    found = {r["key"] for r in state["recentRows"] if r["joined"]}
    checked = set(found)
    for _ in range(32):
        if len(found) >= 3:
            return len(found), state, ()
        rows = state["recentRows"]
        remaining = [r for r in rows if r["key"] not in checked]
        if not remaining:
            return len(found), state, ()
        image = page.frame()
        check = page.state("recent")
        if check.get("ok") or check.get("dialog") or not _same(state, check):
            raise Unsafe("Recent 截图与列表不一致，未返回 Finder")
        for row in remaining:
            value = badge(
                image, row["rect"], state["viewport"], (state["width"], state["height"])
            )
            if value is not None:
                checked.add(row["key"])
                if value:
                    found.add(row["key"])
        if len(found) >= 3 or all(r["key"] in checked for r in rows):
            return len(found), state, ()
        if not state["more"]:
            break
        after = _scroll(page, state, "recentMore")
        if after["scroll"] <= state["scroll"]:
            break
        state = after
    # Each unresolved ID could account for at most one more joined raid.
    unknown = {}
    for i, row in enumerate(state["recentRows"], 1):
        if row["key"] not in checked:
            unknown.setdefault(row["key"], i)
    return len(found), state, tuple(unknown.values())


def _open_recent(page, state, emit):
    if state["view"] == "recent":
        return state
    if not state.get("recentTab"):
        page.state("top")
        page.sleep(0.35)
        state = _stable(page, emit=emit)
        if state["view"] == "recent":
            return state
    page.switch_assist(state, "recent")
    page.sleep(0.6)
    state = _stable(page, "recent", emit=emit, retry_tab=True)
    if state["view"] == "finder":
        emit("仍在 Finder，重新核对后再点一次 Recent")
        page.scheduled_break()
        page.switch_assist(state, "recent")
        page.sleep(0.6)
        state = _stable(page, "recent", emit=emit)
    return state


def wait_for_space(page, emit):
    """The initial cooldown elapsed. Only a fresh Recent count can release the wait."""
    page.scheduled_break()
    state = _stable(page, emit=emit)
    while True:
        state = _open_recent(page, state, emit)
        joined, state, unknown = count(page, state)
        maximum = joined + len(unknown)
        if unknown:
            numbers = "、".join(map(str, unknown))
            summary = (
                f"已确认 Joined {joined} 场，第 {numbers} 行未读清，最多 {maximum} 场"
            )
        else:
            summary = f"Joined {joined}/3"
        # Require positive evidence that the badge scan worked, or the
        # explicit empty-list signal checked by _stable. Never assume zero.
        any_read = len(unknown) < len({r["key"] for r in state["recentRows"]})
        if maximum < 3 and (not unknown or any_read):
            if state["scroll"] > 0:
                state = _scroll(page, state, "recentTop")
            if state["scroll"] > 0:
                raise Unsafe("Recent 未能回到顶部，未切换 Finder")
            emit(f"Recent · {summary}，返回 Finder")
            page.switch_assist(state, "finder")
            _stable(page, "finder", emit=emit)
            return
        emit(f"Recent · {summary}，{POLL} 秒后重新检查")
        page.capacity_wait(POLL)
        page.scheduled_break()
        current = _stable(page, emit=emit)
        if current["view"] == "finder":
            emit("等待期间回到 Finder，重新打开 Recent 核对 Joined")
            state = current
            continue
        if current["epoch"] != state["epoch"] or _keys(current) != _keys(state):
            emit("Recent 列表已更新，直接复查 Joined")
            state = current
            continue
        emit("Recent 列表未变化，刷新一次后复查 Joined")
        page.reload(current)
        # A browser reload may restore Finder. Always reopen Recent first.
        state = _stable(page, previous_epoch=current["epoch"], emit=emit)
        if state["view"] == "finder":
            emit("刷新后回到 Finder，重新打开 Recent 核对 Joined")
