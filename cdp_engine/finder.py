"""Tiered Finder search for English 30-player Wings of Terror and 6-player Seofon."""

from __future__ import annotations

import gbf_auto as legacy
from raid_session import Stalled, is_finder
from raid_vision import Unsafe

from . import policy, rewards
from .page import ASSIST, TargetChanged, loading

PBHL = "Wings of Terror (Impossible)"
SEOFON = "Seofon (Impossible)"
SIETE = "シエテHL"


def on_list(state, pbhl):
    if state["url"] != ASSIST:
        return False
    text = state["text"]
    targets = set(state.get("targets", [])) | {
        r["name"] for r in state.get("cards", [])
    }
    if is_finder(text):
        wanted = PBHL if pbhl else SEOFON
        return wanted in targets if targets else wanted in text
    return (
        not pbhl
        and legacy.is_list_screen(text)
        and (SIETE in targets if targets else SIETE in text)
    )


def eligible(row, pbhl=False):
    cap = 30 if pbhl else 6
    names = (PBHL,) if pbhl else (SIETE, SEOFON)
    if (
        row.get("name") not in names
        or row.get("capacity", cap) != cap
        or not row.get("key")
    ):
        return False
    return policy.eligible(
        row.get("count"),
        row.get("hp"),
        cap,
        legacy.CFG["hp_thresholds"],
        proportional=False,
    )


def recheck(old, rows, pbhl=False):
    matches = [
        row
        for row in rows
        if all(old[k] == row[k] for k in ("i", "name", "key", "count"))
    ]
    if len(matches) != 1 or not eligible(matches[0], pbhl):
        raise TargetChanged("房间、人数或血量已经变化，未点击旧位置")
    return matches[0]


def preview(state, emit, pbhl):
    if not on_list(state, pbhl) or state["ok"]:
        raise Unsafe(
            "请在 Finder 选中 Wings of Terror (Impossible)"
            if pbhl
            else "请选择 Seofon (Impossible) 或 シエテＨＬ"
        )
    cap = 30 if pbhl else 6
    for r in state["cards"]:
        label = "跳过"
        if eligible(r, pbhl):
            label = "优先" if policy.is_priority_candidate(r) else "可选"
        emit(f"第 {r['i'] + 1} 行　{r['count'] or '?'}/{cap}　HP {r['hp']}%　{label}")
    emit(
        ("大巴" if pbhl else "七剑")
        + f" · 可见 {len(state['cards'])} 行 · 未翻页或点击"
    )


def select(
    page, emit, *, pbhl, on_dialog=None, panel=None, tiered=True, max_scrolls=None,
    initial_state=None,
):
    """Bound the scroll depth and revisit the first eligible row if needed."""
    if max_scrolls is None:
        max_scrolls = legacy.CFG["list_scroll_max"]
    state = initial_state
    if state is None or not state.get("atListTop"):
        page.state("top")
        page.sleep(0.3)
        state = None
    fallback = None
    seen = set()
    for step in range(max_scrolls + 1):
        if state is None:
            state = page.state("panel" if panel else "list")
        if loading(state):
            if panel:
                from .panel import wait_list as wait_panel

                state = wait_panel(page, panel)
            else:
                state = wait_list(page, pbhl)
        if on_dialog and on_dialog(state):
            return False
        if panel:
            panel.require(state)
        elif not on_list(state, pbhl) or state["ok"]:
            raise Unsafe("救援列表或副本已变化，未选房")
        sig = tuple((r["i"], r["name"], r["key"]) for r in state["cards"])
        if sig in seen:
            break
        seen.add(sig)
        for row in state["cards"]:
            allowed = panel.eligible(row, tiered) if panel else eligible(row, pbhl)
            if not allowed:
                continue
            if not tiered or policy.is_priority_candidate(row):
                return choose(page, row, pbhl, emit, tiered, panel, tiered)
            if fallback is None:
                fallback = step, row
        if not state["more"] or step == max_scrolls:
            break
        page.state("next")
        page.sleep(0.4)
        state = None
    if fallback is not None:
        original, row = fallback
        if original != step:
            page.state("top")
            page.sleep(0.35)
            for _ in range(original):
                page.state("next")
                page.sleep(0.4)
        return choose(page, row, pbhl, emit, False, panel, tiered)
    # A cross-page miss can leave the refresh control outside the viewport.
    # Restore the list before the cooldown, not after looking up that control.
    if panel and (step or state.get("scroll", 0) > 0):
        page.state("top")
    emit(
        "没有符合人数及 HP 条件的房间，6 秒后刷新列表"
        if tiered
        else "没有可加入的房间，6 秒后刷新列表"
    )
    page.sleep(6)
    return False


def choose(page, row, pbhl, emit, priority, panel=None, tiered=True):
    if page.runtime:
        page.runtime.stats(candidate={**row, "i": row["i"] + 1})
    cap = panel.capacity if panel else 30 if pbhl else 6
    hp = f"{row['hp']:g}%" if row.get("hp") is not None else "未知"
    emit(
        f"{'优先房' if priority else '首个达标房'} · 第 {row['i'] + 1} 行 · {row['count']}/{cap} · HP {hp}"
    )
    if panel:
        try:
            page.select_row(row, panel=panel, tiered=tiered)
        except TargetChanged as exc:
            # The guarded selection rejected this card before mouse-down.
            # The next scan reads a fresh list and rechecks the pinned target.
            emit(f"{exc} · 6 秒后重新检查列表")
            page.sleep(6)
            return False
    elif pbhl:
        page.select_row(row, pbhl=True)
    else:
        page.select_row(row)
    return True


def wait_list(page, pbhl):
    for _ in range(40):
        page.sleep(0.5)
        state = page.state("list")
        if rewards.return_to_list(page, state, ASSIST):
            continue
        if on_list(state, pbhl) and not state["ok"] and not state.get("dialog"):
            return state
    raise Stalled("未能返回目标救援列表")


def find_pbhl(page, emit):
    state = page.state("list")
    if not on_list(state, True) or state["ok"]:
        raise Unsafe("请打开英文 Finder 的 Wings of Terror (Impossible) 列表")
    if not state["refresh"]:
        raise Stalled("列表刷新按钮尚未就绪")
    page.press(state, "refresh")
    # Avoid choosing from stale cards while the Finder is loading.
    for _ in range(15):
        page.sleep(0.4)
        new = page.state("list")
        if new["ok"]:
            raise Unsafe("刷新后出现未知弹窗，未选房")
        if on_list(new, True) and (
            new["text"] != state["text"] or new["cards"] != state["cards"]
        ):
            page.sleep(0.4)
            return select(page, emit, pbhl=True)
    raise Stalled("6 秒内未确认新的大巴列表")
