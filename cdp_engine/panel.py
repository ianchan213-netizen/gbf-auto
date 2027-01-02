"""Read and pin the current Finder panel. Never select a preset on the user's behalf."""

from __future__ import annotations

from dataclasses import dataclass

from raid_session import Stalled, is_finder
from raid_vision import Unsafe

from . import finder, policy, rewards
from .page import ASSIST, TargetChanged, loading


@dataclass(frozen=True)
class Current:
    tiered: bool = True
    water: bool = False
    max3_rest: tuple[int, int] = (175, 200)
    list_scroll_max: int = 8
    dual: bool = False

    def __post_init__(self):
        if not 0 <= self.list_scroll_max <= 50:
            raise ValueError("列表滚动次数需为 0–50")
        lo, hi = self.max3_rest
        if not 1 <= lo <= hi <= 3600:
            raise ValueError("三场上限等待时间需为 1–3600 秒，最小值不能大于最大值")


@dataclass(frozen=True)
class Target:
    name: str
    capacity: int
    english: bool
    slot: int | None

    @classmethod
    def read(cls, state):
        if state["url"] != ASSIST or state.get("ok") or state.get("dialog"):
            raise Unsafe("请打开 Finder 或救援検索并先处理弹窗")
        text = state["text"]
        english = is_finder(text)
        japanese = "救援依頼一覧" in text and "救援検索" in text
        if english == japanese or not state.get("panelVisible"):
            raise Unsafe("请在游戏的 Finder 或救援検索选中一个副本面板")
        slot = state.get("slot")
        if slot is not None and (type(slot) is not int or slot not in (1, 2, 3, 4)):
            raise Unsafe("当前面板标记不唯一，未操作")
        names = set(state.get("targets", ()))
        sizes = set(state.get("capacities", ()))
        if len(names) > 1 or len(sizes) > 1:
            raise Unsafe("列表包含不同副本或人数上限，未操作")
        if not names or not sizes:
            raise Stalled("当前面板没有可核对的房间，等待列表加载")
        name, cap = names.pop(), sizes.pop()
        if not name or type(cap) is not int or not 2 <= cap <= 99:
            raise Unsafe("副本名称或人数上限不明，未操作")
        expected = {finder.PBHL: 30, finder.SEOFON: 6, finder.SIETE: 6}
        if cap != expected.get(name, cap):
            raise Unsafe("副本名称和人数上限不符，未操作")
        return cls(name, cap, english, slot)

    @property
    def label(self):
        location = f"面板 {self.slot}" if self.slot else "当前面板"
        return f"{location} · {self.name} · {self.capacity} 人"

    def use_water(self, opts):
        return (
            opts.water
            and self.english
            and self.name == finder.PBHL
            and self.capacity == 30
        )

    def require(self, state):
        if self.read(state) != self:
            raise Unsafe("Finder 面板或副本已切换，未继续。请重新检查后再开始")

    def eligible(self, card, tiered):
        if (
            card.get("name") != self.name
            or card.get("capacity") != self.capacity
            or not card.get("key")
        ):
            return False
        count = card.get("count")
        if not tiered:
            return type(count) is int and 0 < count < self.capacity
        return policy.eligible(
            count,
            card.get("hp"),
            self.capacity,
            policy.DEFAULT_TIERS,
            proportional=False,
        )

    def only_filtered(self, state, tiered):
        """Require readable rows. Unknown data is not proof of a normal miss."""
        cards = state.get("cards")
        if not cards or state.get("done"):
            return False
        for card in cards:
            count, hp = card.get("count"), card.get("hp")
            if (
                card.get("name") != self.name
                or card.get("capacity") != self.capacity
                or not card.get("key")
                or type(count) is not int
                or not 0 < count <= self.capacity
                or (
                    tiered
                    and count < self.capacity
                    and (type(hp) not in (float, int) or not 0 <= hp <= 100)
                )
                or self.eligible(card, tiered)
            ):
                return False
        return True

    def recheck(self, old, state, tiered):
        self.require(state)
        matches = [
            r
            for r in state["cards"]
            if all(
                r.get(k) == old.get(k)
                for k in ("name", "capacity", "key", "count", "i")
            )
        ]
        if len(matches) != 1 or not self.eligible(matches[0], tiered):
            raise TargetChanged("点击前房间、人数或血量已变化，已取消")
        return matches[0]


def preview(state, opts, emit):
    target = Target.read(state)
    emit(target.label)
    for row in state["cards"]:
        hp = row.get("hp")
        desc = "HP 未知" if hp is None else f"HP {hp:g}%"
        badge = "跳过"
        if target.eligible(row, opts.tiered):
            badge = (
                "优先" if opts.tiered and policy.is_priority_candidate(row) else "可选"
            )
        emit(
            f"第 {row['i'] + 1} 行 · {row.get('count') or '?'}/{target.capacity} · {desc} · {badge}"
        )
    action = "当前队伍 · 水大巴 READY 或 FULL" if target.use_water(opts) else "当前队伍 FULL"
    emit(f"{target.label} · {action} · 只读，未点击")
    return target


def wait_list(page, target=None):
    """An empty/loading list is transient. A different panel is not."""
    modal_reads = 0
    for _ in range(30):
        state = page.state("panel")
        if rewards.return_to_list(page, state, ASSIST):
            continue
        if state.get("ok") or state.get("dialog"):
            modal_reads += 1
            if modal_reads >= 6:
                raise Unsafe("出现未识别弹窗，未继续")
            page.sleep(0.4)
            continue
        modal_reads = 0
        if loading(state):
            page.sleep(0.4)
            continue
        if state["url"] == ASSIST and (
            state.get("panelVisible") or state.get("targets")
        ):
            try:
                if target is None:
                    Target.read(state)
                else:
                    target.require(state)
                return state
            except Stalled:
                pass
        page.sleep(0.4)
    raise Stalled("没有读到当前面板的副本名称和人数上限")


def _refresh_state(page, target, opts, emit):
    state = wait_list(page, target)
    if state.get("scroll", 0) > 0:
        page.state("top")
        page.sleep(0.35)
        state = wait_list(page, target)
    for _ in range(6):
        if state.get("refresh"):
            return state
        page.sleep(0.5)
        state = wait_list(page, target)
    if state.get("refresh"):
        return state
    if target.only_filtered(state, opts.tiered):
        emit("当前可见房间均未达标，刷新按钮尚未就绪，稍后继续检查")
        page.sleep(3)
        return None
    raise Stalled("列表刷新按钮持续不可用")


def search(page, target, opts, emit, on_dialog):
    state = _refresh_state(page, target, opts, emit)
    if state is None:
        return False
    old = policy.room_keys(state["cards"])
    try:
        page.press(state, "refresh")
    except TargetChanged:
        # No click was sent. Discard this snapshot and recheck the pinned panel.
        wait_list(page, target)
        emit("刷新按钮已变化，取消旧点击，6 秒后重新检查")
        page.sleep(6)
        return False
    empty = False
    for _ in range(15):
        page.sleep(0.4)
        fresh = page.state("panel")
        if rewards.return_to_list(page, fresh, ASSIST):
            return False
        if on_dialog(fresh):
            return False
        if loading(fresh):
            continue
        if fresh.get("ok") or fresh.get("dialog") or fresh["url"] != ASSIST:
            raise Unsafe("刷新后页面变化或出现弹窗，未选房")
        if not fresh.get("targets"):
            empty = True
            continue
        target.require(fresh)
        if fresh["cards"] and (empty or policy.room_keys(fresh["cards"]) != old):
            return finder.select(
                page,
                emit,
                pbhl=False,
                on_dialog=on_dialog,
                panel=target,
                tiered=opts.tiered,
                max_scrolls=opts.list_scroll_max,
                initial_state=fresh,
            )
    emit("房间列表没有更新，跳过旧卡，稍后重新检查")
    page.sleep(1)
    return False
