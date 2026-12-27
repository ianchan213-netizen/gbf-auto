import queue
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from cdp_engine.panel import Current
from cdp_engine.session import Config
from desk_rules import idle_line, observation_lines, protection_rules, run_rules
from cdp_engine.idle import IdleWatch
from gbf_runtime import Runtime, StopRequested
from raid_desk import Desk, SimulatedVerification
from raid_vision import VerificationRequired


class DeskRulesTests(unittest.TestCase):
    def test_protection_values_by_mode(self):
        def rows(mode):
            return dict(protection_rules("preset", {}, backend="cdp", minutes=45,
                                         preset={"mode": mode}))
        self.assertIn("45 秒", rows("loop")["TURN 2 重新整理後"])
        self.assertIn("1 次", rows("loop")["卡死恢復"])
        self.assertNotIn("連續異常", rows("loop"))
        self.assertIn("8 次", rows("presets")["連續異常"])
        self.assertIn("60–100", rows("presets")["靜止刷新"])

    def test_preset_limit_requests_safe_stop(self):
        from unittest.mock import Mock
        desk = Mock(preset_running=True, runtime=Runtime())
        desk.runtime.session_start({})
        desk.stop.is_set.return_value = False
        desk.clock.due.return_value = True
        Desk.check_preset_limit(desk)
        desk.safe_stop.assert_called_once()

    def test_idle_sample_display_and_reset(self):
        clock = [10.0]
        observations = []
        watch = IdleWatch(now=lambda: clock[0], choose=lambda lo, hi: 75,
                          observe=observations.append)
        self.assertFalse(watch.due({"text": "TURN 1"}))
        self.assertEqual(observations[-1], {"since": 10.0, "limit": 75})
        self.assertIn("剩餘 60.0 秒", idle_line(
            {"idle_observation": observations[-1]}, running=True, now=25))
        clock[0] = 85
        self.assertTrue(watch.due({"text": "TURN 1"}))
        self.assertIsNone(observations[-1])
        self.assertIn("未計時", idle_line({"idle_observation": observations[0]}, running=False))

    def test_protections_reflect_current_settings(self):
        config = Config(Current(), maximum=3, cleanup=True, unclaimed_every=4, unclaimed_max=12)
        rows = dict(protection_rules("join", config, backend="cdp", minutes=45))
        self.assertEqual(rows["場數上限"], "3")
        self.assertIn("每 4 場", rows["未確認戰鬥處理"])
        self.assertEqual(protection_rules("file", None, backend="cdp", minutes=45), [])
        preset = dict(protection_rules("preset", {}, backend="cdp", minutes=20,
                                       preset={"_maximum": 0}))
        self.assertEqual(preset["場數上限"], "不限")

    def test_wait_and_click_observations(self):
        runtime = Runtime()
        runtime.session_start({})
        with patch("gbf_runtime.time.monotonic", return_value=100):
            with runtime.observe_wait(1.25):
                stats = runtime.snapshot()["stats"]
                delay, click = observation_lines(stats, now=100.5)
                self.assertIn("0.750", delay)
                self.assertIn("尚無", click)
            runtime.observe_click(-2, 1, 4)
        stats = runtime.snapshot()["stats"]
        self.assertEqual(stats["wait_observation"]["status"], "ended")
        self.assertIn("X -2", observation_lines(stats)[1])
        runtime.session_start({})
        self.assertIsNone(runtime.snapshot()["stats"]["click_observation"])

    def test_current_panel_rules(self):
        config = Config(Current(tiered=True, water=True), full=True, maximum=7)
        rows = dict(run_rules("join", config, minutes=45, backend="cdp"))
        self.assertEqual(rows["場數上限"], "7")
        self.assertIn("50%", rows["人數／HP 門檻"])
        self.assertEqual(rows["水隊檢查"], "開啟")
        plain = dict(run_rules("join", Config(Current(tiered=False)), minutes=10, backend="cdp"))
        self.assertNotIn("人數／HP 門檻", plain)

    def test_preset_rules(self):
        preset = {"mode": "presets", "preset": 2, "raid_2": "Example",
                  "hp_thresholds_2": [[2, 50], [4, 70]], "list_scroll_max": 8}
        rows = dict(run_rules("preset", preset, minutes=30, backend="cdp", preset=preset))
        self.assertEqual(rows["救援目標"], "Example")
        self.assertIn("4 人基準", rows["人數／HP 門檻"])

    def test_simulation_requests_immediate_stop_and_alert(self):
        runtime = Runtime()
        runtime.session_start({})
        desk = SimpleNamespace(runtime=runtime, thread=object(), bus=queue.Queue())
        animations = []
        desk.mascot_panel = SimpleNamespace(play_stop_effect=lambda: animations.append("fired"))
        desk.request_animated_stop = lambda: Desk.request_animated_stop(desk)
        Desk.simulate_verification(desk)
        self.assertTrue(runtime.stop_event.is_set())
        with self.assertRaises(StopRequested):
            runtime.check_stop()
        self.assertIsInstance(desk.bus.get_nowait(), VerificationRequired)
        self.assertIsInstance(SimulatedVerification(), SimulatedVerification)
        Desk.simulate_verification(desk)
        self.assertTrue(desk.bus.empty())
        self.assertEqual(animations, ["fired"])
        runtime.session_finish()
        Desk.simulate_verification(desk)
        self.assertTrue(desk.bus.empty())
