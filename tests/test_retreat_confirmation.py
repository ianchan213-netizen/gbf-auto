"""Offline state transitions for the English TURN 3 retirement failure."""
import unittest
from unittest.mock import patch

import gbf_cdp as g

BASE = 'https://game.granbluefantasy.jp/#'
RAID = BASE + 'raid/1234567890'
RESULT = BASE + 'result/empty/1234567890'
BATTLE = dict(url=RAID, turn='3', epoch=123, dialog=True)
ACTION = dict(x=410, y=353, url=RAID, epoch=123, label='Retreat', turn='3',
              message='Retreat Loot Collected If you retreat, the items, rupies, and EXP that you collected will be lost.')


class RetreatTests(unittest.TestCase):
    def setUp(self):
        self.elapsed = 0
        self.actions = []
        self.enterContext(patch.object(g.time, 'monotonic', lambda: self.elapsed))
        self.enterContext(patch.object(g, 'sleep_i', side_effect=self.advance))
        self.enterContext(patch.object(g, 'rnd', return_value=.25))
        self.enterContext(patch.object(g, 'log'))
        self.stop = self.enterContext(patch.object(g, 'check_stop'))
        self.read = self.enterContext(patch.object(g, 'battle_state', return_value=BATTLE))
        self.done = self.enterContext(patch.object(g, 'one_cycle_retired', return_value=False))
        self.confirm = self.enterContext(patch.object(g, 'retreat_confirm_point', return_value=ACTION))
        self.next = self.enterContext(patch.object(g, 'retire_next_point', return_value={'x':362, 'y':550}))
        self.enterContext(patch.object(g, 'page_url', return_value=RAID))
        self.enterContext(patch.object(g, '_open_raid_menu_and_click_retreat', return_value=True))
        self.click = self.enterContext(patch.object(g, 'click_viewport', side_effect=self.send))

    def advance(self, seconds):
        self.elapsed += seconds

    def send(self, x, y, *, jit, label, guard):
        if not guard(x, y):
            return False
        self.actions.append((label, self.elapsed))
        return True

    def wait(self, timeout=4.0):
        return g._wait_left_battle(timeout, battle_url=RAID, confirmation=ACTION)

    def test_dropped_turn_three_click_retry_then_next_and_matching_result(self):
        def state():
            if len(self.actions) >= 3:
                return dict(url=RESULT)
            return dict(BATTLE, dialog=len(self.actions) < 2)

        self.read.side_effect = state
        self.done.side_effect = lambda: len(self.actions) == 2
        reason = g._retreat_one_cycle(RAID, 'full')
        self.assertTrue(reason.startswith('單次流程完成'), reason)
        self.assertEqual([label for label, _ in self.actions],
                         ['retreat confirm Retreat'] * 2 + ['retire Next'])
        self.assertGreaterEqual(self.actions[1][1] - self.actions[0][1], 2)
        self.assertLess(self.elapsed, 5)

    def test_normal_success_direct_to_result_never_retries_or_presses_next(self):
        self.read.side_effect = lambda: dict(url=RESULT) if self.actions else BATTLE
        reason = g._retreat_one_cycle(RAID, 'attack_retreat')
        self.assertIn('ATTACK → TURN 2 → 撤退 → Next', reason)
        self.assertEqual(len(self.actions), 1)
        self.next.assert_not_called()

    def test_persistent_dialog_gets_one_retry_then_stops(self):
        result = g._retreat_one_cycle(RAID, 'full')
        self.assertTrue(result.startswith('單次流程中止'))
        self.assertEqual(len(self.actions), 2)
        self.assertGreaterEqual(self.elapsed, 20)
        self.next.assert_not_called()

    def test_slow_transition_and_reappearing_button_do_not_rearm(self):
        self.confirm.side_effect = lambda: None if .5 <= self.elapsed <= 1 else ACTION
        self.done.side_effect = lambda: self.elapsed > 3
        self.assertTrue(self.wait())
        self.click.assert_not_called()

    def test_unknown_frame_or_changed_identity_disarms_the_retry(self):
        for change in ({}, dict(BATTLE, epoch=999), dict(BATTLE, cutin='anim'),
                       dict(BATTLE, salute={'lang':'ja'})):
            with self.subTest(change=change):
                self.elapsed = 0
                self.read.side_effect = lambda: change if self.elapsed == 1 else BATTLE
                self.assertFalse(self.wait())
                self.click.assert_not_called()

    def test_turn_position_message_or_button_mismatch_cancels_retry(self):
        for key, value in [('turn', '4'), ('x', 201), ('label', 'OK'),
                           ('message', 'Use an elixir?'), ('url', RAID+'5')]:
            with self.subTest(key=key):
                self.elapsed = 0
                self.confirm.side_effect = lambda: dict(ACTION, **{key: value}) if self.elapsed == 1 else ACTION
                self.assertFalse(self.wait())
                self.click.assert_not_called()

    def test_change_on_last_hover_cancels_confirmation(self):
        def hover(x, y, **kw):
            self.confirm.return_value = dict(ACTION, url=RAID+'3')
            return self.send(x, y, **kw)
        self.click.side_effect = hover
        self.assertFalse(self.wait())
        self.click.assert_called_once()
        self.assertFalse(self.actions)

    def test_next_is_not_sent_if_the_game_advances_while_hovering(self):
        self.read.side_effect = [dict(url=RAID), dict(url=RAID), dict(url=RESULT), dict(url=RESULT)]
        with patch.object(g, 'page_url', return_value=RESULT):
            self.assertEqual(g._click_retire_next_and_wait_result(expected_raid=RAID), RESULT)
        self.assertFalse(self.actions)
        self.click.assert_called_once()

    def test_no_confirmation_or_next_for_other_raid_or_redirect(self):
        for url in [RAID+'9', RESULT+'9', BASE+'mypage', 'https://example.org/#result/empty/1234567890']:
            with self.subTest(url=url):
                self.read.return_value = dict(url=url)
                self.assertFalse(self.wait())
                self.assertIsNone(g._click_retire_next_and_wait_result(expected_raid=RAID))
                self.assertIn('中止', g._retreat_one_cycle(RAID, 'full'))
                self.confirm.assert_not_called()
                self.next.assert_not_called()
                self.click.assert_not_called()

    def test_verification_and_immediate_stop_still_take_priority(self):
        self.read.return_value = dict(BATTLE, verification_form=True)
        with self.assertRaises(g.CaptchaDetected):
            self.wait()
        self.stop.side_effect = g.StopRequested('F8')
        with self.assertRaises(g.StopRequested):
            self.wait()
        self.click.assert_not_called()
