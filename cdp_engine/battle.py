"""One confirmed turn. A cut-in reload is independent of error recovery."""

import re
from urllib.parse import urlsplit

from raid_session import Stalled
from raid_vision import Unsafe
from battle_refresh import BattleRefresh

from . import policy, salute
from .page import TargetChanged

PERCIVAL = policy.PERCIVAL


def percival_cutin(text):
    return policy.find_anim_marker(text, PERCIVAL) is not None


def battle_page(state):
    return bool(re.match(r"^raid(?:_multi)?(?:/|$)", urlsplit(state["url"]).fragment))


def salute_if_present(page, state, emit):
    try:
        return salute.acknowledge(state, read=page.state, press=page.press_salute,
                                  sleep=page.sleep, emit=emit)
    except salute.SaluteError as exc:
        raise Unsafe(str(exc)) from exc


def full_turn(page, emit, *, skip_cutin, initial=None):
    """Observe the first turn. Never fire a character skill or change a party."""
    first = None
    battle_url = None
    old_document = None
    sent = False
    refreshed = False
    changed = 0
    state = initial
    attack_seen = 0
    stale_entry_reads = 0
    refresh_rule = BattleRefresh()
    entry_checked = False
    for poll in range(1, 301):
        if page.runtime:
            page.runtime.stats(polls_last=poll, text_reads_last=poll,
                               anim_skips_last=int(refreshed))
        if state is None:
            page.sleep(0.4)
            state = page.state()
        if state["done"]:
            emit("已确认战斗结算")
            return
        if not battle_page(state):
            if state["text"] and "loading" not in state["text"].casefold():
                raise Unsafe("战斗页面已变化")
            state = None
            continue
        if battle_url is not None and state["url"] != battle_url:
            raise Unsafe("战斗已切换，未继续操作")
        if state.get("salute"):
            if salute_if_present(page, state, emit):
                return
            state = None
            continue
        if state.get("ok"):
            if state.get("staleEntryOk") and stale_entry_reads < 6:
                stale_entry_reads += 1
                state = None
                continue
            raise Unsafe("战斗出现未预期的确认窗口")
        if state["epoch"] == old_document:
            state = None
            continue
        turn = state.get("turn")
        if turn and first is not None and turn != first:
            if turn < first:
                raise Unsafe("无法确认回合变化")
            if not refresh_rule.pending:
                emit(f"回合 {first} → {turn} · 已完成")
                return
        if turn and first is None:
            first = turn
            battle_url = state["url"]
        if state.get("active"):
            delay = refresh_rule.full_started(turn)
            if delay is not None:
                emit(f"全局规则 · FULL 后 {delay:.1f} 秒刷新一次")
        if turn and not entry_checked:
            entry_checked = True
            if refresh_rule.entered():
                old_document = state["epoch"]
                page.reload(state)
                emit("全局规则 · 入场 30% 概率刷新一次")
                state = None
                continue
        if turn and not state.get("dialog") and refresh_rule.due():
            old_document = state["epoch"]
            page.reload(state)
            sent = False
            emit("全局规则 · TURN 1 FULL 后 10–15 秒刷新一次")
            state = None
            continue
        if turn and first is not None and turn != first:
            # Keep observing the timer without starting an extra turn.
            state = None
            continue
        # The desktop option explicitly covers only one visible Percival animation.
        reason = (
            skip_cutin
            and turn
            and policy.anim_skip_reason(
                state.get("cutin"),
                int(refreshed),
                0,
                False,
                markers=PERCIVAL,
                maximum=1,
            )
        )
        if reason:
            # One visible animation per battle, never match text in a skill description.
            old_document = state["epoch"]
            refreshed = True
            sent = False
            page.reload(state)
            emit("识别到限定帕西瓦尔三技能 · 刷新一次，复查回合")
        elif (turn and not sent and not state.get("full")
              and not state.get("active") and not state.get("cutin")
              and not state.get("dialog") and state.get("attack")):
            # Allow the battle controls a second observation to finish loading.
            attack_seen += 1
            if attack_seen >= 2:
                try:
                    page.press(state, "attack")
                except TargetChanged:
                    attack_seen = 0
                    state = None
                    continue
                emit("未找到 FULL · 已按攻击，等待 5–10 秒后刷新")
                import random
                page.sleep(random.uniform(5, 10))
                fresh = page.state()
                if fresh["done"]:
                    emit("已确认结算")
                    return
                if fresh["url"] == battle_url and salute_if_present(page, fresh, emit):
                    return
                if (not battle_page(fresh) or fresh["url"] != battle_url
                        or fresh["epoch"] != state["epoch"] or fresh.get("ok")
                        or fresh.get("dialog")):
                    raise Unsafe("战斗页面已变化，未刷新")
                page.reload(fresh)
                for _ in range(90):
                    page.sleep(0.5)
                    fresh = page.state()
                    if fresh.get("epoch") != state["epoch"] and fresh.get("epoch"):
                        break
                else:
                    raise Stalled("攻击后刷新未完成")
                if fresh["url"] == battle_url and salute_if_present(page, fresh, emit):
                    return
                emit("刷新完成 · 返回救援列表")
                from .page import ASSIST
                page.navigate(ASSIST)
                return
        elif turn and state["full"] and not sent and not state.get("cutin"):
            if not state["active"]:
                try:
                    page.press(state, "full")
                except TargetChanged:
                    changed += 1
                    if changed > 2:
                        raise
                    emit("FULL 或回合变化，重新读取战斗状态")
                    state = None
                    continue
                emit("刷新后补按 FULL" if refreshed else "已开启 FULL")
            else:
                emit("FULL 已开启，保持当前状态")
            sent = True
            delay = refresh_rule.full_started(turn)
            if delay is not None:
                emit(f"全局规则 · FULL 后 {delay:.1f} 秒刷新一次")
        if not state.get("attack") or state.get("full") or state.get("cutin"):
            attack_seen = 0
        state = None
    raise Stalled("等待回合推进或结算超时")


def water_turn(page, emit):
    """Confirm READY Enabled or live FULL on entry and after each reload."""
    from raid_session import ep_notice, is_party

    from . import water
    from .page import loading, supporter

    battle_url = None
    previous_epoch = None
    epoch = None
    tapped = False
    enabled = False
    hud_frames = 0
    hud_candidate = None
    hud_pressed = False
    first_turn = None
    refresh_rule = BattleRefresh()
    entry_checked = False
    summon_refreshed = False
    for _ in range(360):
        page.sleep(0.13)
        state = page.state()
        if state["done"]:
            emit("水大巴 · 已结算，停止操作")
            return
        if not battle_page(state):
            if loading(state) or (
                battle_url is None
                and (
                    supporter(state)
                    or is_party(state["text"])
                    or ep_notice(state["text"])
                )
            ):
                continue
            raise Unsafe("水大巴未进入预期战斗页")
        if battle_url is not None and state["url"] != battle_url:
            raise Unsafe("战斗已切换，停止水大巴操作")
        if state.get("salute"):
            if salute_if_present(page, state, emit):
                return
            continue
        if state["ok"] or state.get("dialog"):
            raise Unsafe("战斗出现未知确认框")
        if state["epoch"] == previous_epoch:
            continue
        if epoch is None:
            epoch = state["epoch"]
            battle_url = state["url"]
            hud_candidate = None
            hud_pressed = False
        if state.get("turn") and not entry_checked:
            entry_checked = True
            if refresh_rule.entered():
                page.reload(state)
                previous_epoch = state["epoch"]
                epoch = None
                enabled = tapped = False
                hud_frames = 0
                emit("全局规则 · 入场 30% 概率刷新一次")
                continue
        if epoch != state["epoch"]:
            raise Unsafe("战斗页被另外刷新，已停止")
        image = page.frame()
        if not enabled:
            indicator = water.ready(image)
            evidence = "READY Enabled"
            if indicator is not None:
                hud_candidate = None
                if not indicator.enabled:
                    if tapped or hud_pressed or state.get("active"):
                        continue
                    tapped = page.enable_ready(state, indicator)
                    if tapped:
                        emit("水大巴 · READY 未开启，已点一次，等待 Enabled")
                        continue
                    # A late Enabled banner appeared on the second read.
            elif state.get("turn") and state.get("active"):
                evidence = "战斗页 FULL 已开启"
            else:
                # READY can disappear between frames. Never toggle a running
                # FULL or infer success from a click. A visible button alone
                # does not establish that the battle is waiting for input.
                if state.get("full") or state.get("turn"):
                    hud_frames += 1
                actionable = (
                    state.get("turn") and state.get("full")
                    and state.get("active") is False and not state.get("cutin")
                    and (state.get("attack") or state.get("fullOff"))
                    and not tapped and not hud_pressed
                )
                candidate = (
                    state.get("turn"), state.get("full"), state.get("attack"), state.get("fullOff")
                ) if actionable else None
                if candidate and candidate == hud_candidate:
                    try:
                        page.press(state, "full")
                    except TargetChanged:
                        candidate = None
                    else:
                        hud_pressed = True
                        hud_frames = 0
                        emit("水大巴 · 已进入战斗页，补按一次 FULL，等待开启确认")
                hud_candidate = candidate
                if hud_frames >= (6 if tapped and not state.get("cutin") else 24):
                    raise Unsafe("未能确认 READY Enabled 或战斗页 FULL 已开启，未重复切换 FA")
                continue
            enabled = True
            if first_turn is None:
                first_turn = state.get("turn")
            delay = refresh_rule.full_started(state.get("turn"))
            if delay is not None:
                emit(f"全局规则 · FULL 后 {delay:.1f} 秒刷新一次")
            # An entry reload may show Enabled before TURN has rendered.
            # Continue until the first FULL timer has actually been scheduled.
            if (previous_epoch is not None and not refresh_rule.pending
                    and (summon_refreshed or refresh_rule.finished)):
                emit(f"水大巴 · 刷新后已确认 {evidence}")
                return
            emit(f"水大巴 · 入场已确认 {evidence}")
            continue
        if state.get("turn") and first_turn is None:
            first_turn = state["turn"]
        delay = refresh_rule.full_started(state.get("turn"))
        if delay is not None:
            emit(f"全局规则 · FULL 后 {delay:.1f} 秒刷新一次")
        if not state.get("dialog") and refresh_rule.due():
            page.reload(state)
            emit("全局规则 · TURN 1 FULL 后 10–15 秒刷新一次")
            previous_epoch = epoch
            epoch = None
            enabled = tapped = False
            hud_frames = 0
            continue
        if not summon_refreshed and water.summon(image).matched:
            # The marker and greyed Call must still coexist on a fresh frame.
            if not water.summon(page.frame()).matched:
                continue
            page.reload(state)
            summon_refreshed = True
            emit("水大巴 · 紫色召唤图标与灰色 Quick Summon 已确认，刷新一次")
            previous_epoch = epoch
            epoch = None
            enabled = tapped = False
            hud_frames = 0
            continue
        if (first_turn and state.get("turn") and state["turn"] > first_turn
                and not refresh_rule.pending):
            emit("水大巴 · 回合已推进，未同时看到两个召唤信号，未刷新")
            return
    if enabled:
        raise Unsafe("未同时确认紫色召唤与 Quick Summon 已使用，未执行召唤刷新")
    if battle_url is None or (epoch is None and previous_epoch):
        raise Stalled("等待水大巴战斗载入超时")
    raise Unsafe("未能核实 READY Enabled 或战斗页 FULL，请手动确认 FA")
