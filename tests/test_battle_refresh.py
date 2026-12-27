"""Refresh budgets, real battle state transitions and cancellation, without Chrome."""
import unittest
from unittest.mock import Mock, patch

from battle_refresh import BattleRefresh
from cdp_engine import battle, water
from raid_vision import Unsafe, VerificationRequired
from test_cdp_desk import state


class RefreshRules(unittest.TestCase):
    def test_entry_probability_boundary_and_single_use(self):
        for sample, expected in [(0, True), (.29999, True), (.30, False), (.99, False)]:
            with patch('battle_refresh.random.random', return_value=sample):
                rule = BattleRefresh()
            self.assertEqual(rule.entered(), expected)
            self.assertFalse(rule.entered())

    def test_timer_only_turn_one_drawn_once_and_never_rearmed(self):
        now = [50.0]
        rule = BattleRefresh(now=lambda: now[0])
        with patch('battle_refresh.random.uniform', return_value=12.5) as choose:
            self.assertIsNone(rule.full_started(2))
            self.assertEqual(rule.full_started('1'), 12.5)
            self.assertIsNone(rule.full_started(1))
            choose.assert_called_once_with(10.0, 15.0)
        now[0] = 62.49
        self.assertFalse(rule.due())
        now[0] = 62.5
        self.assertTrue(rule.due())
        self.assertFalse(rule.pending)
        self.assertFalse(rule.due())
        self.assertIsNone(rule.full_started(1))


class BattleFlow(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.rule = BattleRefresh(now=lambda: self.now)
        self.rule.entry = False
        self.page = Mock(runtime=None)
        self.page.sleep.side_effect = self.sleep
        self.log = Mock()
        self.factory = patch.object(battle, 'BattleRefresh', return_value=self.rule)
        self.factory.start()
        self.addCleanup(self.factory.stop)
        choose = patch('battle_refresh.random.uniform', return_value=10)
        choose.start()
        self.addCleanup(choose.stop)

    def sleep(self, seconds):
        self.now += seconds

    def run_battle(self, initial=None, skip=True):
        return battle.full_turn(self.page, self.log, skip_cutin=skip, initial=initial or state())

    def test_entry_reload_waits_for_new_document_before_full(self):
        self.rule.entry = True
        self.page.state.side_effect = [state(), state(epoch=2), state(epoch=2, done=True)]
        self.run_battle()
        self.page.reload.assert_called_once_with(state())
        self.page.press.assert_called_once_with(state(epoch=2), 'full')

    def test_timer_survives_turn_advance_and_does_not_start_turn_two(self):
        self.page.state.side_effect = lambda: state(turn=2, epoch=2 if self.page.reload.called else 1)
        self.run_battle(skip=False)
        self.assertGreaterEqual(self.now, 10)
        self.page.reload.assert_called_once_with(state(turn=2))
        self.page.press.assert_called_once_with(state(), 'full')

    def test_timed_reload_resumes_full_only_once_without_resetting_timer(self):
        def current():
            if not self.page.reload.called:
                return state(active=True)
            if self.page.press.call_count < 2:
                return state(epoch=2)
            return state(epoch=2, turn=2)
        self.page.state.side_effect = current
        self.run_battle()
        self.page.reload.assert_called_once()
        self.assertEqual(self.page.press.call_count, 2)
        self.assertFalse(self.rule.pending)

    def test_result_cancels_pending_refresh(self):
        self.page.state.return_value = state(done=True)
        self.run_battle()
        self.page.reload.assert_not_called()

    def test_changed_raid_and_dialog_cancel_refresh(self):
        for changed in [state(url=state()['url']+'9'), state(ok=[1, 2])]:
            with self.subTest(changed=changed):
                self.page.state.return_value = changed
                with self.assertRaises(Unsafe):
                    self.run_battle()
                self.page.reload.assert_not_called()

    def test_verification_and_stop_during_timer_propagate(self):
        for exc in [VerificationRequired(), Unsafe('用户已停止')]:
            with self.subTest(exc=exc):
                self.page.state.side_effect = exc
                with self.assertRaises(type(exc)):
                    self.run_battle()
                self.page.reload.assert_not_called()

    def test_cutin_refresh_keeps_original_full_deadline(self):
        def current():
            if not self.page.reload.called:
                return state(cutin=battle.PERCIVAL[0])
            if self.page.reload.call_count == 1:
                return state(epoch=2, active=True)
            return state(epoch=3, turn=2)
        self.page.state.side_effect = current
        self.run_battle()
        self.assertEqual(self.page.reload.call_count, 2)
        self.assertLess(self.now, 11)

    def test_water_timer_refresh_rechecks_ready_enabled(self):
        self.page.state.side_effect = lambda: state(epoch=2 if self.page.reload.called else 1)
        on = water.Ready(True, (235, 366))
        with patch.object(water, 'ready', return_value=on), \
             patch.object(water, 'summon', return_value=water.Summon(False, False)):
            battle.water_turn(self.page, self.log)
        self.page.reload.assert_called_once()
        self.assertGreaterEqual(self.now, 10)
        self.page.enable_ready.assert_not_called()

    def test_water_enabled_before_turn_is_visible_after_entry_reload(self):
        self.rule.entry = True
        frames = iter([state(), state(epoch=2, turn=None)])
        self.page.state.side_effect = lambda: next(
            frames, state(epoch=1 + self.page.reload.call_count)
        )
        with patch.object(water, "ready", return_value=water.Ready(True, (235, 366))), \
             patch.object(water, "summon", return_value=water.Summon(False, False)):
            battle.water_turn(self.page, self.log)
        self.assertEqual(self.page.reload.call_count, 2)
        self.assertGreaterEqual(self.now, 10)
        self.page.press.assert_not_called()

    def test_water_entry_refresh_does_not_skip_full_timer(self):
        self.rule.entry = True
        self.page.state.side_effect = lambda: state(epoch=1 + self.page.reload.call_count)
        on = water.Ready(True, (235, 366))
        with patch.object(water, 'ready', return_value=on), \
             patch.object(water, 'summon', return_value=water.Summon(False, False)):
            battle.water_turn(self.page, self.log)
        self.assertEqual(self.page.reload.call_count, 2)
        self.assertGreaterEqual(self.now, 10)


class OneCycleRefresh(unittest.TestCase):
    def test_turn_two_waits_for_refresh_without_starting_an_extra_turn(self):
        import gbf_cdp as g
        now = [0.0]
        rule = BattleRefresh(now=lambda: now[0])
        with patch('battle_refresh.random.uniform', return_value=10):
            rule.full_started(1)
        screen = {'url': 'https://game.granbluefantasy.jp/#raid/123',
                  'turn': '2', 'ready': True}
        def sleep(seconds):
            now[0] += seconds
        with patch.object(g, 'battle_state', return_value=screen), \
             patch.object(g, 'sleep_i', side_effect=sleep), \
             patch.object(g, 'check_stop'), patch.object(g, 'check_challenge'), \
             patch.object(g, 'log'), patch.object(g, 'document_token', return_value=1), \
             patch.object(g, 'wait_new_document', return_value=True), \
             patch.object(g, '_wait_one_cycle_battle', return_value=screen), \
             patch.object(g, 'reload') as reload, \
             patch.object(g, 'click_one_cycle_full') as full:
            self.assertTrue(g._wait_one_cycle_turn2(refresh_rule=rule))
        self.assertGreaterEqual(now[0], 10)
        reload.assert_called_once()
        full.assert_not_called()


if __name__ == '__main__':
    unittest.main()
