"""Scheduled rests run inside the CDP loop. Use virtual time and no browser."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import gbf_cdp as g
import gbf_runtime
from desk_rules import run_rules
from raid_desk import Desk
from raid_session import BreakClock

TARGET = "https://game.granbluefantasy.jp/#quest/supporter/104061/3"
RESULT = "https://game.granbluefantasy.jp/#result/empty/1234567890"
TEXT = "There isn't any loot you can collect from this battle.\nQuests"
SUCCESS = "單次流程完成：進場 → FULL AUTO → TURN 2 → 撤退 → Next"


class CycleRestTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.clock = BreakClock(minutes=45, now=lambda: self.t, choose=lambda lo, hi: 32)
        self.clock.start()
        self.rt = gbf_runtime.Runtime(now=lambda: self.t)
        self.rt.session_start({"record_history": True})
        self.enterContext(patch.object(gbf_runtime, "RT", self.rt))
        self.enterContext(patch.object(g, "RT", self.rt))
        self.enterContext(patch.object(g, "BATTLES_DONE", 0))
        self.enterContext(patch.object(g, "MAX_BATTLES", 12))
        self.enterContext(patch.object(g, "_wait_for_gbf_page", return_value=True))
        self.enterContext(patch.object(g, "is_gbf_page", return_value=True))
        self.enterContext(patch.object(g, "log"))
        self.enterContext(patch.object(g, "rnd", return_value=0.5))
        self.state = {"url": RESULT}
        self.enterContext(patch.object(g, "_battle_state_raw", lambda: self.state))
        self.enterContext(patch.object(g, "page_url", lambda: self.state["url"]))
        self.text = self.enterContext(patch.object(g, "read_text", return_value=TEXT))
        self.enterContext(patch.object(g, "sleep_i", self.advance))
        self.enterContext(patch.object(g, "_run_one_cycle_round", self.round))
        self.starts = []
        self.on_rest = None
        self.rest_started = None

    def advance(self, seconds):
        if self.rt.phase == "rest" and self.rest_started is None:
            self.rest_started = self.t
            self.assertEqual(self.rt.stats_get("rest_total"), 32 * 60)
            self.assertEqual(self.rt.stats_get("battles_done"), 11)
            self.assertFalse(self.rt.stop_requested)
            if self.on_rest:
                self.on_rest()
        self.t += seconds
        return True

    def round(self, target, *, method):
        self.assertEqual(method, "full")
        self.assertEqual(target, TARGET)
        self.assertEqual(self.rt.phase, "one_cycle")
        self.starts.append(self.t)
        if len(self.starts) == 11:
            self.t = 45 * 60
            desk = SimpleNamespace(runtime=self.rt, stop=self.rt.stop_event,
                                   preset_running=True, preset_mode="loop", thread=True,
                                   clock=self.clock, safe_stop=Mock())
            Desk.check_preset_limit(desk)
            desk.safe_stop.assert_not_called()
        return SUCCESS

    def repeat(self, auto=True):
        return g.run_one_cycle(url=TARGET, loop=True, cycle_clock=self.clock, auto_resume=auto)

    def test_resume_twelfth_round_after_32_minute_break(self):
        self.assertEqual(self.repeat(), SUCCESS)
        self.assertEqual(len(self.starts), 12)
        self.assertEqual(self.starts[11] - self.rest_started, 32 * 60)
        self.assertEqual(self.rt.stats_get("total_run_seconds"), self.rest_started)
        self.assertEqual(self.rt.stats_get("battles_done"), 12)
        self.assertEqual(self.rt.stats_get("total_battles"), 12)
        self.assertIsNone(self.rt.stats_get("rest_remaining"))
        self.assertEqual(self.clock.elapsed(), 0)
        self.assertIsNone(self.clock.until)

    def test_unchecked_does_not_request_a_user_stop_or_restart(self):
        self.assertIn("手動繼續", self.repeat(auto=False))
        self.assertFalse(self.rt.stop_requested)
        self.assertEqual(len(self.starts), 11)
        self.assertEqual(self.clock.left(), 32 * 60)

    def test_single_round_and_battle_limit_take_precedence(self):
        self.assertEqual(g.run_one_cycle(TARGET, loop=False, cycle_clock=self.clock,
                                         auto_resume=True), SUCCESS)
        self.assertEqual(len(self.starts), 1)
        self.starts.clear()
        with patch.object(g, "MAX_BATTLES", 11):
            self.assertEqual(self.repeat(), SUCCESS)
        self.assertEqual(len(self.starts), 11)
        self.assertIsNone(self.rest_started)

    def test_stop_during_rest_never_starts_another_round(self):
        self.on_rest = lambda: self.rt.request_stop("safe")
        self.assertIn("安全停止", self.repeat())
        self.assertEqual(len(self.starts), 11)
        self.assertIsNone(self.rt.stats_get("rest_remaining"))

    def test_f8_during_rest(self):
        self.on_rest = lambda: self.rt.request_stop("now")
        with self.assertRaises(g.StopRequested):
            self.repeat()
        self.assertEqual(len(self.starts), 11)
        self.assertIsNone(self.rt.stats_get("rest_remaining"))

    def test_other_result_after_break_is_not_resumed(self):
        self.on_rest = lambda: self.state.update(url=RESULT[:-1] + "1")
        self.assertIn("無法核對", self.repeat())
        self.assertEqual(len(self.starts), 11)

    def test_dialog_after_break_is_not_dismissed(self):
        self.on_rest = lambda: self.state.update(dialog=True)
        self.assertIn("無法核對", self.repeat())
        self.assertEqual(len(self.starts), 11)

    def test_verification_after_break_stops(self):
        self.on_rest = lambda: self.state.update(verification_form=True)
        with self.assertRaises(g.CaptchaDetected):
            self.repeat()
        self.assertEqual(len(self.starts), 11)

    def test_login_after_break_stops(self):
        self.on_rest = lambda: setattr(self.text, "return_value", "Select an account to log in")
        with self.assertRaises(g.NeedsLogin):
            self.repeat()
        self.assertEqual(len(self.starts), 11)

    def test_rules_show_captured_choice(self):
        for auto in (False, True):
            rules = run_rules("preset", {}, backend="cdp", minutes=45,
                              preset={"mode": "loop", "_auto_resume": auto})
            self.assertEqual("原關卡" in dict(rules)["定時休息後續行"], auto)
