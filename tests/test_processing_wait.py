import json
import shutil
import subprocess
import unittest
from unittest.mock import patch
import gbf_cdp as g

URL = "https://game.granbluefantasy.jp/#raid/123"


class ProcessingTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.ready = 999
        self.dialog = False
        def advance(seconds):
            self.t += seconds
            return True
        def probe():
            return dict(url=URL, dialog=self.dialog, ready=self.t >= self.ready, turn="2")
        for name, value in dict(_battle_state_raw=probe, sleep_i=advance,
                read_text=lambda: "", document_token=lambda: 10,
                wait_new_document=lambda *a: True, check_live_challenge=lambda: None,
                _IDLE_WATCH=g.IdleWatch(now=lambda: self.t, choose=lambda *_: 75)).items():
            self.enterContext(patch.object(g, name, value))
        self.enterContext(patch.object(g.time, "time", lambda: self.t))
        self.enterContext(patch.object(g, "log"))
        self.reload = self.enterContext(patch.object(g, "reload"))
        self.click = self.enterContext(patch.object(g, "click_viewport", return_value=True))
        self.point = self.enterContext(patch.object(g, "_processing_ok", return_value=dict(x=2,y=3)))

    def test_timeout_recovers(self):
        self.ready = 80
        self.assertEqual(g._reload_one_cycle_turn2()["turn"], "2")
        self.assertEqual(self.reload.call_count, 2)
        self.click.assert_not_called()

    def test_click_immediately_only_once(self):
        self.dialog = True
        times = []
        def click(*args, **kwargs):
            times.append(self.t)
            return True
        self.click.side_effect = click
        self.assertIsNone(g._reload_one_cycle_turn2())
        self.assertEqual(times, [0])
        self.assertEqual(self.reload.call_count, 2)
        self.assertGreaterEqual(self.t, 120)

    def test_reload_can_probe_before_raid_document_state_is_available(self):
        def probe():
            if self.t < 1:
                return {}
            return dict(url=URL, ready=True, turn="2")
        with patch.object(g, "_battle_state_raw", side_effect=probe):
            self.assertEqual(g._reload_one_cycle_turn2()["url"], URL)
        self.click.assert_not_called()

    def test_popup_can_finish_rendering_before_dismissal(self):
        self.dialog = True
        self.ready = 5
        self.point.side_effect = lambda url: dict(x=2, y=3) if self.t >= 1 else None

        def dismiss(*args, **kwargs):
            self.dialog = False
            return True

        self.click.side_effect = dismiss
        self.assertEqual(g._reload_one_cycle_turn2()["turn"], "2")
        self.click.assert_called_once()
        self.reload.assert_called_once()

    def test_turn_two_waits_for_processing_ok_to_disappear_before_resuming(self):
        def frame():
            if self.t < 1:
                return dict(url=URL, dialog=True, ready=False, turn=None)
            return dict(url=URL, dialog=False, ready=True, turn="2")

        def press(x, y, **kwargs):
            self.assertEqual(kwargs["label"], "turn processing OK")
            self.assertTrue(kwargs["guard"](x, y))
            return True

        self.click.side_effect = press
        with patch.object(g, "_battle_state_raw", side_effect=frame):
            self.assertEqual(g._reload_one_cycle_turn2(expected_raid=URL)["turn"], "2")
        self.assertGreaterEqual(self.t, 1)
        self.click.assert_called_once()
        self.reload.assert_called_once()

    def test_turn_two_rejects_a_different_raid_immediately_after_reload(self):
        self.dialog = True
        self.assertIsNone(g._reload_one_cycle_turn2(expected_raid=URL + "4"))
        self.point.assert_not_called()
        self.click.assert_not_called()

    def test_full_refresh_ignores_transient_attack_control(self):
        first = dict(url=URL, ready=True, turn="1", attack=True, full_active=False)
        second = dict(first, turn="2")
        rule = g.BattleRefresh(now=lambda: self.t)
        rule.deadline = 5
        with patch.object(g, "battle_state", side_effect=lambda: first if self.t < 12 else second), \
             patch.object(g, "_wait_one_cycle_battle", return_value=first), \
             patch.object(g, "click_one_cycle_full", return_value=True), \
             patch.object(g, "click_sel", return_value=False) as attack:
            self.assertTrue(g._wait_one_cycle_turn2(timeout=25, refresh_rule=rule))
        self.reload.assert_called_once()
        attack.assert_not_called()

    def test_disappearing_attack_control_does_not_end_wait(self):
        first = dict(url=URL, ready=True, turn="1", attack=True, full_active=False)
        second = dict(first, turn="2")
        with patch.object(g, "battle_state", side_effect=lambda: first if self.t < 12 else second), \
             patch.object(g, "click_sel", return_value=False) as attack:
            self.assertTrue(g._wait_one_cycle_turn2(timeout=25))
        attack.assert_called_once_with(".btn-attack-start", jit=0)

    def test_refreshed_turn_one_recovers_once_even_if_full_looks_active(self):
        rule = g.BattleRefresh(now=lambda: self.t)
        rule.deadline = 5
        first = dict(url=URL, ready=True, turn="1", attack=True, full_active=True)
        point = dict(x=2, y=3)
        recovery_times = []

        def recover(x, y, **kwargs):
            self.assertTrue(kwargs["guard"](x, y))
            recovery_times.append(self.t)
            return True

        self.click.side_effect = recover
        with patch.object(g, "battle_state", side_effect=lambda: dict(first, turn="2")
                          if self.t >= 35 else first), \
             patch.object(g, "_wait_one_cycle_battle", return_value=first), \
             patch.object(g, "click_one_cycle_full", return_value=True), \
             patch.object(g, "evaluate", return_value=point):
            self.assertTrue(g._wait_one_cycle_turn2(timeout=45, refresh_rule=rule))
        self.reload.assert_called_once()
        self.click.assert_called_once()
        self.assertGreaterEqual(recovery_times[0], 15)

    def test_refreshed_attack_rechecks_raid_turn_dialog_and_verification(self):
        first = dict(url=URL, ready=True, turn="1", attack=True)
        self.click.side_effect = lambda x, y, **kwargs: kwargs["guard"](x, y)
        with patch.object(g, "evaluate", return_value=dict(x=2, y=3)), \
             patch.object(g, "battle_state") as state:
            for changed in (dict(url=URL + "4"), dict(turn="2"), dict(dialog=True),
                            dict(cutin="busy"), dict(attack=False)):
                with self.subTest(changed=changed):
                    state.return_value = dict(first, **changed)
                    self.assertFalse(g._recover_refreshed_turn_one(URL))
            state.return_value = dict(first, verification_form=True)
            with self.assertRaises(g.CaptchaDetected):
                g._recover_refreshed_turn_one(URL)

    def test_failed_initial_attack_keeps_post_refresh_recovery(self):
        rule = g.BattleRefresh(now=lambda: self.t)
        rule.deadline = 11
        first = dict(url=URL, ready=True, turn="1", attack=True, full_active=False)
        with patch.object(g, "battle_state", side_effect=lambda: dict(first, turn="2")
                          if self.t >= 30 else first), \
             patch.object(g, "_wait_one_cycle_battle", return_value=first), \
             patch.object(g, "click_one_cycle_full", return_value=True), \
             patch.object(g, "click_sel", return_value=False) as early_attack, \
             patch.object(g, "_recover_refreshed_turn_one", return_value=True) as recovery:
            self.assertTrue(g._wait_one_cycle_turn2(timeout=35, refresh_rule=rule))
        early_attack.assert_called_once()
        recovery.assert_called_once_with(URL)

    def test_turn_two_with_unknown_dialog_stops_before_refresh(self):
        state = dict(url=URL, ready=True, turn="2", dialog=True)
        with patch.object(g, "battle_state", return_value=state):
            self.assertFalse(g._wait_one_cycle_turn2(timeout=5))
        self.reload.assert_not_called()
        self.click.assert_not_called()

    def test_timed_full_reload_handles_processing_popup_before_turn_two(self):
        rule = g.BattleRefresh(now=lambda: self.t)
        rule.deadline = 5
        clicked = False
        def current():
            if not self.reload.called:
                return dict(url=URL, ready=True, turn="1", full_active=True)
            if not clicked:
                return dict(url=URL, ready=True, turn="1", dialog=True)
            return dict(url=URL, ready=True, turn="2")
        def dismiss(x, y, **kwargs):
            nonlocal clicked
            self.assertTrue(kwargs["guard"](x, y))
            clicked = True
            return True
        self.click.side_effect = dismiss
        with patch.object(g, "battle_state", side_effect=current), \
             patch.object(g, "click_one_cycle_full") as full, \
             patch.object(g, "click_sel") as attack:
            self.assertTrue(g._wait_one_cycle_turn2(timeout=25, refresh_rule=rule))
        self.reload.assert_called_once()
        self.click.assert_called_once()
        full.assert_not_called()
        attack.assert_not_called()

    def test_timed_full_reload_does_not_repeat_processing_ok(self):
        state = dict(url=URL, ready=True, turn="1", dialog=True)
        with patch.object(g, "battle_state", return_value=state):
            self.assertIsNone(g._wait_one_cycle_battle(5, processing_raid=URL))
        self.click.assert_called_once()

    def test_processing_prompt_can_reappear_after_it_clears(self):
        frames = [
            dict(url=URL, dialog=True),
            dict(url=URL, dialog=False),
            dict(url=URL, dialog=True),
            dict(url=URL, ready=True, turn="2"),
        ]
        with patch.object(g, "battle_state", side_effect=frames):
            self.assertEqual(g._wait_one_cycle_battle(10, processing_raid=URL)["turn"], "2")
        self.assertEqual(self.click.call_count, 2)

    def test_timed_full_reload_rejects_unrecognized_or_other_raid_dialog(self):
        self.point.return_value = None
        for url in (URL, URL + "4"):
            with self.subTest(url=url), patch.object(g, "battle_state",
                    return_value=dict(url=url, ready=True, turn="1", dialog=True)):
                self.assertIsNone(g._wait_one_cycle_battle(5, processing_raid=URL))
        self.click.assert_not_called()

    def test_initial_entry_does_not_dismiss_processing_popup(self):
        with patch.object(g, "battle_state",
                return_value=dict(url=URL, ready=True, turn="1", dialog=True)):
            self.assertIsNone(g._wait_one_cycle_battle(5))
        self.click.assert_not_called()

    def test_entry_waits_out_late_fading_ok_without_clicking(self):
        def frame():
            if self.t < 1:
                return dict(url=g.ONE_CYCLE_URL, dialog=True)
            return dict(url=URL, ready=True, turn="1", dialog=self.t < 3)

        with patch.object(g, "battle_state", side_effect=frame):
            self.assertEqual(g._wait_one_cycle_battle(10)["url"], URL)
        self.assertGreaterEqual(self.t, 3)
        self.click.assert_not_called()

    def test_entry_verification_interrupts_fade_wait(self):
        with patch.object(g, "battle_state", side_effect=[
                dict(url=URL, dialog=True), dict(url=URL, verification_form=True)]):
            with self.assertRaises(g.CaptchaDetected):
                g._wait_one_cycle_battle(10)
        self.click.assert_not_called()

    def test_processing_while_waiting_for_turn_two_clicks_only_once(self):
        def frame():
            return dict(url=URL, ready=True, turn="2", dialog=self.t < 2)
        with patch.object(g, "battle_state", side_effect=frame):
            self.assertTrue(g._wait_one_cycle_turn2(10, battle_url=URL))
        self.click.assert_called_once()

    def test_missing_probe_then_same_raid_continues(self):
        with patch.object(g, "battle_state", side_effect=[
                {}, dict(url=URL, ready=True, turn="2")]):
            self.assertTrue(g._wait_one_cycle_turn2(10, battle_url=URL))

    def test_changed_raid_during_entry_rejected(self):
        with patch.object(g, "battle_state", side_effect=[
                dict(url=URL, dialog=True), dict(url=URL+"4", ready=True, turn="1")]):
            self.assertIsNone(g._wait_one_cycle_battle(10))
        self.click.assert_not_called()

    def test_full_waits_until_overlay_clears_then_checks_again_before_press(self):
        first = dict(url=URL, turn="1", ready=True)
        point = dict(x=10, y=20)
        self.click.side_effect = lambda x, y, **kwargs: kwargs["guard"](x, y)
        with patch.object(g, "_battle_state_raw", return_value=first), \
             patch.object(g, "evaluate", side_effect=[None, point, point]):
            self.assertTrue(g.click_one_cycle_full(URL))
        self.click.assert_called_once()

    def test_full_skips_when_turn_already_advanced(self):
        with patch.object(g, "battle_state", return_value=dict(url=URL, turn="2", ready=True)):
            self.assertTrue(g.click_one_cycle_full(URL))
        self.click.assert_not_called()

    def test_auto_result_while_waiting_for_next(self):
        result = URL.replace("#raid/", "#result/")
        with (patch.object(g, "battle_state", side_effect=[dict(url=URL), dict(url=result)]),
              patch.object(g, "read_text", return_value="QUEST RESULTS"),
              patch.object(g, "retire_next_point") as point):
            self.assertEqual(g._click_retire_next_and_wait_result(), result)
        point.assert_not_called()
        self.click.assert_not_called()

    def test_timed_full_reload_still_stops_for_verification(self):
        with patch.object(g, "battle_state",
                return_value=dict(url=URL, dialog=True, verification_form=True)):
            with self.assertRaises(g.CaptchaDetected):
                g._wait_one_cycle_battle(5, processing_raid=URL)
        self.click.assert_not_called()

    def test_unknown_popup(self):
        self.dialog = True
        self.point.return_value = None
        self.assertIsNone(g._reload_one_cycle_turn2())
        self.click.assert_not_called()
        self.reload.assert_called_once()

    def test_verification(self):
        gstate = dict(url=URL,verification_form=True)
        with patch.object(g, "_battle_state_raw", return_value=gstate):
            with self.assertRaises(g.CaptchaDetected):
                g._reload_one_cycle_turn2()
        self.click.assert_not_called()
        self.reload.assert_called_once()


@unittest.skipUnless(shutil.which("node"), "Node.js is required for the popup DOM fixture")
class ProcessingPopupDomTests(unittest.TestCase):
    def test_popup_wrapper_can_wrap_inner_button_container(self):
        with patch.object(g, "evaluate", side_effect=lambda script: script):
            script = g._processing_ok(URL)
        fixture = r"""
        const assert = require('node:assert/strict');
        const query = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        global.location = {href: 'https://game.granbluefantasy.jp/#raid/123'};
        global.performance = {timeOrigin: 42};
        global.getComputedStyle = () => ({visibility: 'visible'});
        const wrapper = {
            matches: () => false,
            innerText: 'ターン処理待機\n直前のターンを処理中です\nOK',
            querySelectorAll: () => [ok],
        };
        const inner = {matches: () => false, innerText: 'OK', parentElement: wrapper};
        const ok = {
            parentElement: inner,
            matches: () => false,
            contains: node => node === ok,
            getBoundingClientRect: () => ({left: 10, top: 20, width: 40, height: 30}),
            getClientRects: () => [{}],
        };
        global.document = {querySelectorAll: () => [ok], elementFromPoint: () => ok};
        assert.deepEqual(eval(query), {x:30, y:35, epoch:42});
        wrapper.innerText = 'Waiting for Turn\nThe previous turn is still being processed.\nOK';
        assert.deepEqual(eval(query), {x:30, y:35, epoch:42});
        wrapper.innerText = 'Waiting for Turn\nUse an item?\nOK';
        assert.equal(eval(query), null);
        wrapper.innerText = 'Turn Processing\nThe previous turn is being processed.\nOK';
        assert.deepEqual(eval(query), {x:30, y:35, epoch:42});
        const prompt = 'Processing\nWaiting for last turn to be processed\nOK';
        for (const message of [prompt, 'Waiting for last turn to be processed',
                'Processing\nWaiting for the last turn\nto be processed.\nOK']) {
            wrapper.innerText = message;
            assert.deepEqual(eval(query), {x:30, y:35, epoch:42}, message);
        }
        for (const other of ['Processing\nOK', 'Processing\nUse an item?\nOK',
                'Processing\nWaiting for last turn to be processed\nUse an item?\nOK',
                'Retreat\nWaiting for last turn to be processed\nOK']) {
            wrapper.innerText = other;
            assert.equal(eval(query), null, other);
        }
        wrapper.innerText = prompt;
        ok.matches = () => true;
        assert.equal(eval(query), null);
        ok.matches = () => false;
        document.elementFromPoint = () => null;
        assert.equal(eval(query), null);
        document.elementFromPoint = () => ok;
        const cancel = {getClientRects: () => [{}], contains: () => false};
        wrapper.querySelectorAll = () => [ok, cancel];
        assert.equal(eval(query), null);
        wrapper.querySelectorAll = () => [ok];
        location.href += '4';
        assert.equal(eval(query), null);
        """
        subprocess.run(["node", "-e", fixture], input=json.dumps(script), encoding="utf-8",
                       check=True, timeout=10)
