"""Offline desktop cycle replays. Never open a browser or send input."""
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import desk_presets
from desk_rules import protection_rules, run_rules
import gbf_cdp as g
import gbf_runtime

BASE = "https://game.granbluefantasy.jp/#"
TARGET = BASE + "quest/supporter/980231/1"
RAID = BASE + "raid/876"
RESULT = BASE + "result/876"
ATTACK = dict(url=RAID, turn="1", attack=True, ready=False)
POINT = dict(x=275, y=382)
EXP = "EXP Gained\n2x↑ Rank Points +1529 (Bonus +1529)\n2x↑ EXP +2494 (Bonus +2494)\nOK"
ITEMS = ("Event Items\nYou got 44000 honors!\nYou got 8 water tokens\nfor starting the battle!"
         "\nYou got 15 water tokens for winning!\nYou got 8 water tokens for being MVP!\nOK")


class DirectCycleTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.state = {"url": BASE + "mypage"}
        self.text = "QUEST RESULTS"
        self.after_attack = dict(url=RESULT)
        self.actions = []
        self.expected_reloads = 0
        self.on_wait = None
        self.next = False
        self.rt = gbf_runtime.Runtime(now=lambda: self.t)
        self.rt.session_start({})
        for name, value in dict(RT=self.rt, MAX_BATTLES=2, BATTLES_DONE=0,
                                _IDLE_ENABLED=False, KEEP_CHROME=True).items():
            self.enterContext(patch.object(g, name, value))
        self.enterContext(patch.object(gbf_runtime, "RT", self.rt))
        self.enterContext(patch.object(g.time, "monotonic", lambda: self.t))
        self.enterContext(patch.object(g.time, "time", lambda: self.t))
        self.enterContext(patch.dict(g.CFG, battle_turn_wait=4))
        for name, value in {
            "_wait_for_gbf_page": lambda: True, "is_gbf_page": lambda: True,
            "sleep_i": self.advance, "_battle_state_raw": lambda: self.state,
            "read_text": lambda: self.text, "page_url": lambda: self.state["url"],
            "click_one_cycle_supporter_ok": self.enter, "evaluate": self.point,
            "click_viewport": self.click,
        }.items():
            self.enterContext(patch.object(g, name, value))
        for name in ("cdp_call", "log", "note", "_wait_one_cycle_supporter",
                     "_open_raid_menu_and_click_retreat", "_open_one_cycle_result_once",
                     "click_one_cycle_full", "reload"):
            setattr(self, name, self.enterContext(patch.object(g, name)))

    def advance(self, seconds):
        self.t += seconds
        if self.on_wait:
            self.on_wait()

    def enter(self, target):
        self.assertEqual(target, TARGET)
        self.actions.append("OK")
        self.state = ATTACK.copy()
        return True

    def point(self, script):
        if g._ATTACK_BUTTON in script:
            return POINT if self.state.get("attack") else None
        self.assertIn(g._WIN_NEXT, script)
        return POINT if self.next else None

    def click(self, x, y, *, jit, label, guard):
        if not guard(x, y):
            return False
        self.actions.append(label)
        self.state = self.after_attack.copy() if label == "ATTACK" else {"url": RESULT}
        return True

    def play(self, method="attack", loop=False):
        return g.run_one_cycle(TARGET, method=method, loop=loop)

    def tearDown(self):
        self.click_one_cycle_full.assert_not_called()
        self.assertEqual(self.reload.call_count, self.expected_reloads)
        self._open_one_cycle_result_once.assert_not_called()

    def test_two_automatic_results_reopen_same_target_and_obey_limit(self):
        self.assertIn("ATTACK → 結算", self.play(loop=True))
        self.assertEqual(self.actions, ["OK", "ATTACK"] * 2)
        self.assertEqual([c.args for c in self.cdp_call.call_args_list],
                         [("Page.navigate", {"url": TARGET})] * 2)
        self.assertEqual(self.rt.stats_get("battles_done"), 2)
        self._open_raid_menu_and_click_retreat.assert_not_called()

    def test_next_button_then_japanese_result_never_retires_on_kill(self):
        self.next = True
        self.text = "獲得経験値"
        self.after_attack = {"url": RAID}
        self.assertIn("ATTACK → 結算", self.play("attack_retreat"))
        self.assertEqual(self.actions, ["OK", "ATTACK", "battle Next"])
        self._open_raid_menu_and_click_retreat.assert_not_called()

    def test_wait_for_rewards_and_skip_second_attack(self):
        self.text = "Loading..."
        self.on_wait = lambda: setattr(self, "text", "EXP Gained\n1850") if self.t >= 1 else None
        self.assertIn("單次流程完成", self.play())
        self.assertGreaterEqual(self.t, 1)
        self.assertEqual(self.actions, ["OK", "ATTACK"])

    def test_exp_then_delayed_event_items_then_restart_only_after_both_close(self):
        self.text = "Rank 425(MAX)\nEMP 21318\nMaster lvl 30(MAX)"
        clean = dict(url=BASE + "result_multi/876", epoch=37, resultView=True)
        self.after_attack = dict(clean, dialog=True, ok=[304, 690], okDialog=EXP)
        later = None
        receipts = []

        def click(x, y, **kwargs):
            nonlocal later
            if kwargs['label'] == 'ATTACK':
                return self.click(x, y, **kwargs)
            self.assertTrue(kwargs['guard'](x, y))
            self.assertEqual(g.BATTLES_DONE, len(receipts) // 2)
            receipts.append(self.state['okDialog'])
            self.state = clean.copy()
            if receipts[-1] == EXP:
                later = self.t + .55
            return True

        def advance():
            nonlocal later
            if later and self.t >= later:
                self.state = dict(clean, dialog=True, ok=[244, 735], okDialog=ITEMS)
                later = None

        self.on_wait = advance
        with patch.object(g, "click_viewport", side_effect=click):
            self.assertIn("單次流程完成", self.play(loop=True))
        self.assertEqual(receipts, [EXP, ITEMS] * 2)
        self.assertEqual(g.BATTLES_DONE, 2)

    def test_event_alone_and_japanese_exp(self):
        for text in (ITEMS, "獲得経験値\n+32126 (ボーナス +32126)\n+11683 (ボーナス +11683)",
                     "EXP Gained\n+1,529 (Bonus +1,529)\n+2,494 (Bonus +2,494)"):
            with self.subTest(text=text):
                self.actions.clear()
                self.after_attack = dict(url=RESULT, epoch=2, dialog=True, ok=[204, 401], okDialog=text)
                self.assertIn("單次流程完成", self.play())
                self.assertEqual(self.actions, ["OK", "ATTACK", "result OK"])

    def test_persistent_event_does_not_count_or_double_click(self):
        self.after_attack = dict(url=RESULT, epoch=9, dialog=True, ok=[20, 98], okDialog=ITEMS)
        def stuck(x, y, **kwargs):
            clicked = self.click(x, y, **kwargs)
            self.state = self.after_attack.copy()
            return clicked
        with patch.object(g, "click_viewport", side_effect=stuck):
            self.assertIn("中止", self.play(loop=True))
        self.assertEqual(self.actions, ["OK", "ATTACK", "result OK"])
        self.assertEqual(g.BATTLES_DONE, 0)

    def test_no_unscoped_unknown_or_other_battle_receipts(self):
        for change in (dict(url=RESULT + '1'), dict(ok=None), dict(okDialog=None),
                       dict(okDialog='Event Items\nUse an item?\nOK'),
                       dict(okDialog=EXP + '\nPurchase?\nOK'), dict(turn='1')):
            with self.subTest(change=change):
                self.actions.clear()
                self.state = {"url": BASE + "mypage"}
                self.after_attack = dict(url=RESULT, epoch=9, dialog=True, ok=[20, 98], okDialog=ITEMS) | change
                self.assertIn("中止", self.play(loop=True))
                self.assertEqual(self.actions, ["OK", "ATTACK"])
                self.assertEqual(g.BATTLES_DONE, 0)

    def test_result_hover_rechecks_button_document_and_contents(self):
        popup = dict(url=RESULT, epoch=12, dialog=True, ok=[20, 98], okDialog=EXP)
        for change in (dict(url=RESULT+'8'), dict(epoch=13), dict(okDialog=ITEMS),
                       dict(ok=[24, 98]), dict(dialog=False)):
            with self.subTest(change=change):
                self.state = popup | change
                self.assertFalse(g._click_cycle_receipt(popup))
        self.assertEqual(self.actions, [])

    def test_processing_after_attack_clicks_only_that_ok_then_waits_for_result(self):
        self.after_attack = {"url": RAID, "dialog": True}
        with patch.object(g, "_processing_ok", return_value=POINT) as locate:
            self.assertIn("單次流程完成", self.play())
        self.assertTrue(all(call.args == (RAID,) for call in locate.call_args_list))
        self.assertEqual(self.actions, ["OK", "ATTACK", "turn processing OK"])
        self.assertEqual(g.BATTLES_DONE, 1)

    def test_processing_guard_cancels_if_page_changes_before_click(self):
        self.after_attack = {"url": RAID, "dialog": True}
        points = iter([POINT])
        with patch.object(g, "_processing_ok", side_effect=lambda url: next(points, None)):
            self.assertIn("中止", self.play("attack_retreat"))
        self.assertEqual(self.actions, ["OK", "ATTACK"])
        self._open_raid_menu_and_click_retreat.assert_not_called()

    def test_attack_until_result_repeats_each_turn_then_restarts_at_one(self):
        turns = []
        def click(x, y, **kwargs):
            turn = int(self.state["turn"])
            turns.append(turn)
            self.after_attack = dict(ATTACK, turn=str(turn + 1)) if turn < 4 else {"url": RESULT}
            return self.click(x, y, **kwargs)
        with patch.object(g, "click_viewport", side_effect=click):
            self.assertIn("ATTACK → 結算", self.play(loop=True))
        self.assertEqual(turns, [1, 2, 3, 4] * 2)
        self.assertEqual(self.actions, ["OK"] + ["ATTACK"] * 4 + ["OK"] + ["ATTACK"] * 4)
        self.assertEqual(g.BATTLES_DONE, 2)
        self._open_raid_menu_and_click_retreat.assert_not_called()

    def test_multi_raid_ignores_full_flags_and_empty_animation_labels(self):
        multi = BASE + "raid_multi/1234567890"
        def enter(target):
            self.enter(target)
            self.state.update(url=multi, ready=False, cutin=" ", full_active=False)
            return True
        self.after_attack = dict(ATTACK, url=multi, turn="2", ready=True, full_active=True)
        def click(x, y, **kwargs):
            if self.state["turn"] == "2":
                self.after_attack = dict(url=BASE + "result_multi/1234567890", ready=True)
            return self.click(x, y, **kwargs)
        self.text = "RAID RESULTS"
        with patch.object(g, "click_one_cycle_supporter_ok", side_effect=enter), \
             patch.object(g, "click_viewport", side_effect=click):
            self.assertIn("單次流程完成", self.play())
        self.assertEqual(self.actions, ["OK", "ATTACK", "ATTACK"])
        self.assertEqual(g.BATTLES_DONE, 1)

    def test_immediate_reload_after_each_attack_until_settlement(self):
        self.expected_reloads = 3
        self.state = dict(ATTACK, epoch=1)
        self.after_attack = self.state
        def reloaded(epoch, timeout):
            self.assertEqual(self.actions, ["ATTACK"] * epoch)
            self.assertEqual(self.reload.call_count, epoch)
            self.state = (dict(ATTACK, turn=str(epoch+1), epoch=epoch+1)
                          if epoch < 3 else dict(url=RESULT))
            self.after_attack = self.state
            return True
        with patch.object(g, "wait_new_document", side_effect=reloaded):
            self.assertIn("單次流程完成", g._direct_attack_round(RAID, "attack"))
        self.assertEqual(self.actions, ["ATTACK"] * 3)

    def test_reload_never_repeats_same_turn(self):
        self.expected_reloads = 1
        self.state = dict(ATTACK, epoch=1)
        self.after_attack = self.state
        with patch.object(g, "document_token", return_value=2):
            self.assertIn("未重複攻擊", g._direct_attack_round(RAID, "attack"))
        self.assertEqual(self.actions, ["ATTACK"])

    def test_reload_timeout_stops_before_any_more_input(self):
        self.expected_reloads = 1
        self.state = dict(ATTACK, epoch=1)
        self.after_attack = self.state
        with patch.object(g, "document_token", return_value=1):
            self.assertIn("重新整理逾時", g._direct_attack_round(RAID, "attack"))
        self.assertEqual(self.actions, ["ATTACK"])

    def test_no_refresh_over_victory_new_turn_dialog_or_retreat(self):
        before = dict(ATTACK, epoch=45)
        for change in (dict(url=RESULT), dict(url=RAID+'0'), dict(epoch=46), dict(dialog=True),
                       dict(commandEnd=True), dict(turn="2"), dict(result=True), dict(salute=True),
                       dict(battlePopup=True)):
            with self.subTest(change=change):
                self.state = before | change
                self.assertTrue(g._after_direct_attack(before, 1, 'attack'))
        self.state = before.copy()
        self.assertTrue(g._after_direct_attack(before, 1, 'attack_retreat'))
        self.state.update(verification_form=True)
        with self.assertRaises(g.CaptchaDetected):
            g._after_direct_attack(before, 1, 'attack')

    def test_same_turn_or_late_old_turn_never_repeats_attack(self):
        self.after_attack = dict(ATTACK, turn="2")
        def wait():
            if self.actions.count("ATTACK") == 2:
                self.state.update(turn="1" if self.t < 1 else "2")
        self.on_wait = wait
        self.assertIn("未重複攻擊", self.play())
        self.assertEqual(self.actions, ["OK", "ATTACK", "ATTACK"])
        self.assertEqual(g.BATTLES_DONE, 0)

    def test_each_successful_attack_gets_its_own_wait_budget(self):
        self.after_attack = ATTACK.copy()
        def wait():
            if self.t >= 6:
                self.state = {"url": RESULT}
            elif self.t >= 3:
                self.state.update(turn="2")
        self.on_wait = wait
        self.assertIn("單次流程完成", self.play())
        self.assertEqual(self.actions, ["OK", "ATTACK", "ATTACK"])

    def test_next_wins_over_a_stale_attack_and_no_turn_after_next(self):
        self.after_attack = dict(ATTACK, turn="2", full_active=True)
        self.next = True
        self.assertIn("單次流程完成", self.play())
        self.assertEqual(self.actions, ["OK", "ATTACK", "battle Next"])

    def test_changed_turn_during_second_hover_aborts_without_input(self):
        self.after_attack = dict(ATTACK, turn="2")
        def point(script):
            if self.state.get("turn") == "2" and g._ATTACK_BUTTON in script:
                self.state.update(turn="3")
            return self.point(script)
        with patch.object(g, "evaluate", side_effect=point):
            self.assertIn("中止", self.play())
        self.assertEqual(self.actions, ["OK", "ATTACK"])
        self.assertEqual(g.BATTLES_DONE, 0)

    def test_turn_two_retreat_waits_for_same_battle_result(self):
        self.after_attack = dict(ATTACK, turn="2")
        with patch.object(g, "_wait_retreat_confirm_or_left", return_value=("left", None)), \
             patch.object(g, "_click_retire_next_and_wait_result", return_value=BASE + "result/empty/876"):
            self.assertIn("ATTACK → TURN 2 → 撤退", self.play("attack_retreat"))
        self._open_raid_menu_and_click_retreat.assert_called_once()
        self.assertEqual(self.actions, ["OK", "ATTACK"])
        self.assertEqual(g.BATTLES_DONE, 1)

    def test_changed_battle_or_dialog_during_hover_never_sends_attack(self):
        for change in (dict(url=RAID + "4"), dict(cutin="busy"), dict(dialog=True),
                       dict(turn="2"), dict(attack=False)):
            with self.subTest(change=change):
                self.actions.clear()
                self.state = ATTACK.copy()
                def move(script):
                    self.state.update(change)
                    return POINT
                with patch.object(g, "evaluate", side_effect=move):
                    self.assertIn("中止", g._direct_attack_round(RAID, "attack"))
                self.assertFalse(self.actions)

    def test_verification_after_attack_interrupts_loop(self):
        self.after_attack = {"url": RESULT, "verification_form": True}
        with self.assertRaises(g.CaptchaDetected):
            self.play(loop=True)
        self.assertEqual(self.actions, ["OK", "ATTACK"])

    def test_wrong_result_id_aborts_loop(self):
        self.after_attack = {"url": RESULT + "3"}
        self.assertIn("不符", self.play(loop=True))
        self.assertEqual(self.actions, ["OK", "ATTACK"])
        self.assertEqual(g.BATTLES_DONE, 0)

    def test_unchanged_turn_times_out_without_resending_attack(self):
        self.after_attack = ATTACK.copy()
        self.assertIn("未重複攻擊", self.play(loop=True))
        self.assertEqual(self.actions, ["OK", "ATTACK"])
        self.assertEqual(g.BATTLES_DONE, 0)

    def test_unconfirmed_or_obstructed_result_never_counts(self):
        self.text = "Loading..."
        self.assertIn("中止", self.play(loop=True))
        self.assertEqual(g.BATTLES_DONE, 0)
        self.assertEqual(self.actions, ["OK", "ATTACK"])

    def test_bad_method_rejected_before_navigation(self):
        self.assertIn("戰鬥方式無效", self.play("typo"))
        self.cdp_call.assert_not_called()
        self.assertFalse(self.actions)

    def test_attack_requires_an_explicit_official_target(self):
        for url in (None, "https://example.org/#quest/supporter/980231/1"):
            self.assertIn("未開始", g.run_one_cycle(url, method="attack"))
        self.cdp_call.assert_not_called()

    def test_waits_for_a_result_dialog_to_close(self):
        self.after_attack = {"url": RESULT, "dialog": True}
        self.on_wait = lambda: self.state.update(dialog=False)
        self.assertIn("單次流程完成", self.play())
        self.assertGreater(self.t, 0)
        self.assertEqual(self.actions, ["OK", "ATTACK"])

    def test_attack_result_ignores_active_full_even_during_hover(self):
        self.state = dict(ATTACK, full_active=True, ready=True)
        self.assertIn("單次流程完成", g._direct_attack_round(RAID, "attack"))
        self.assertEqual(self.actions, ["ATTACK"])

    def test_active_full_still_prevents_attack_retreat(self):
        self.state = dict(ATTACK, full_active=True)
        self.assertIsNone(g._wait_one_cycle_battle(2, method="attack_retreat"))
        self.assertIn("中止", g._direct_attack_round(RAID, "attack_retreat"))
        self.assertFalse(self.actions)

    def test_later_turn_waits_for_hit_target_and_does_not_use_animation_text(self):
        self.after_attack = dict(ATTACK, turn="2", cutin="animating")
        def wait():
            if self.t >= 1:
                self.state.update(cutin=" ")
        self.on_wait = wait
        def point(script):
            if self.state.get("turn") == "2" and g._ATTACK_BUTTON in script:
                self.assertGreaterEqual(self.t, 1)
                if self.t < 2:
                    return None
                self.after_attack = {"url": RESULT}
            return self.point(script)
        with patch.object(g, "evaluate", side_effect=point):
            self.assertIn("單次流程完成", self.play())
        self.assertEqual(self.actions, ["OK", "ATTACK", "ATTACK"])
        self.assertGreaterEqual(self.t, 2)

    def test_later_turn_never_attacks_a_different_battle(self):
        self.after_attack = dict(ATTACK, url=RAID + "0", turn="2")
        self.assertIn("中止", self.play(loop=True))
        self.assertEqual(self.actions, ["OK", "ATTACK"])
        self.assertEqual(self.rt.stats_get("battles_done"), 0)

    @unittest.skipUnless(shutil.which("node"), "Node required for DOM check")
    def test_probe_multi_without_full_ignores_empty_or_hidden_animation(self):
        with patch.object(g, "SKIP_CUTIN", True):
            script = g._probe_js()
        harness = """
        const assert = require('node:assert/strict');
        const location = {hash:'#raid_multi/1234567890'};
        const el = textContent => ({
          nodeType:1, textContent, getAttribute:()=>null, hasAttribute:()=>false,
          getBoundingClientRect:()=>({left:320,top:400,width:180,height:60})
        });
        const attack = el('ATTACK'), name = el(''), box = el(' ');
        const getComputedStyle = el => ({display:el.display || 'block',opacity:'1'});
        const nodes = {'.btn-attack-start':attack,'.txt-cutin-party':name,'.prt-cutin':box};
        const document = {
          URL:'https://game.granbluefantasy.jp/'+location.hash,
          querySelector:sel=>nodes[sel] || null,
          querySelectorAll:sel=>sel==='#js-turn-num-count > div' ? [{className:'num-info1'}] : []
        };
        const probe = () => SCRIPT;
        const first = probe();
        assert.equal(first.turn, '1');
        assert.equal(first.attack, true);
        assert.equal(first.ready, false);
        assert.equal(first.dialog, false);
        assert.equal(first.cutin, '');
        name.textContent='old move'; name.display='none';
        assert.equal(probe().cutin, '');
        name.display='block';
        assert.equal(probe().cutin, 'old move');
        """.replace("SCRIPT", script)
        subprocess.run(["node", "-e", harness], check=True, timeout=10)

    def test_stop_during_result_wait(self):
        self.after_attack = ATTACK.copy()
        self.on_wait = lambda: self.rt.request_stop("now")
        with self.assertRaises(g.StopRequested):
            self.play(loop=True)
        self.assertEqual(self.actions, ["OK", "ATTACK"])
        self.assertEqual(g.BATTLES_DONE, 0)

    @unittest.skipUnless(shutil.which("node"), "Node required for DOM check")
    def test_point_requires_one_visible_uncovered_button(self):
        script = g._js(g._DIRECT_POINT, sel=g._ATTACK_BUTTON)
        harness = """
        const assert = require('node:assert/strict');
        const innerHeight = 800, innerWidth = 500;
        const el = x => ({
          nodeType: 1, tagName: 'BUTTON', className: 'btn-attack-start',
          getBoundingClientRect: () => ({left:x,top:300,width:40,height:30}),
          getAttribute: () => null, hasAttribute: () => false, closest: () => null
        });
        const a=el(10), b=el(210);
        const getComputedStyle = () => ({opacity:'1'});
        const document = {querySelectorAll: () => [a], elementFromPoint: x => x<200 ? a : b};
        const probe = () => SCRIPT;
        assert.equal(probe().x, 30);
        document.querySelectorAll = () => [a,b];
        assert.equal(probe(), null);
        document.querySelectorAll = () => [b];
        document.elementFromPoint = () => a;
        assert.equal(probe(), null);
        """.replace("SCRIPT", script)
        subprocess.run(["node", "-e", harness], check=True, timeout=10)


class SavedMethods(unittest.TestCase):
    def test_legacy_presets_keep_url_and_default_to_full(self):
        data = desk_presets.defaults()
        data.update(one_cycle_url=TARGET, mode="loop")
        del data["one_cycle_method"]
        with TemporaryDirectory() as folder, patch.object(
                desk_presets, "path", return_value=Path(folder) / "raid-presets.json"):
            desk_presets.path().write_text(json.dumps(data))
            restored = desk_presets.load()
            self.assertEqual(restored["one_cycle_method"], "full")
            self.assertEqual(restored["one_cycle_url"], TARGET)
            for method in ("attack", "attack_retreat"):
                restored["one_cycle_method"] = method
                desk_presets.save(restored)
                self.assertEqual(desk_presets.load(), restored)
                self.assertEqual(g.session_options(restored)["one_cycle_method"], method)
            with self.assertRaises(ValueError):
                desk_presets.validate(dict(restored, one_cycle_method="typo"))

    def test_rules_describe_selected_mode(self):
        for method in ("attack", "attack_retreat"):
            opts = dict(mode="loop", one_cycle_method=method)
            args = dict(minutes=45, backend="cdp", preset=opts)
            rules = dict(run_rules("preset", {}, **args))
            self.assertIn("ATTACK", rules["戰鬥方式"])
            protections = dict(protection_rules("preset", {}, **args))
            self.assertIn("英日文", protections["回合處理中"])
            self.assertNotIn("全局戰鬥刷新", protections)
            self.assertEqual("撤退逾時" in protections, method == "attack_retreat")
            if method == "attack":
                self.assertIn("每回合", protections["直接攻擊"])
                self.assertIn("每回合", desk_presets.METHOD_HINTS[method])
