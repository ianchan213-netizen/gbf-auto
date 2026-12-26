import queue
import unittest
from types import SimpleNamespace

from cdp_engine.panel import Current
from cdp_engine.session import Config
from desk_rules import run_rules
from gbf_runtime import Runtime, StopRequested
from raid_desk import Desk, SimulatedVerification
from raid_vision import VerificationRequired


class DeskRulesTests(unittest.TestCase):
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
        Desk.simulate_verification(desk)
        self.assertTrue(runtime.stop_event.is_set())
        with self.assertRaises(StopRequested):
            runtime.check_stop()
        self.assertIsInstance(desk.bus.get_nowait(), VerificationRequired)
        self.assertIsInstance(SimulatedVerification(), SimulatedVerification)
        Desk.simulate_verification(desk)
        self.assertTrue(desk.bus.empty())
        runtime.session_finish()
        Desk.simulate_verification(desk)
        self.assertTrue(desk.bus.empty())
