import unittest
from unittest.mock import patch
import gbf_cdp as g
import gbf_config


class IndependentPresets(unittest.TestCase):
    def test_each_preset_uses_its_own_name_and_thresholds(self):
        cfg = {
            "filter_1": True, "raid_1": "A", "raid_2": "B",
            "raid_3": "C", "raid_4": "D",
            **{f"hp_thresholds_{n}": ((6, n * 10),) for n in range(1, 5)},
        }
        with patch.dict(g.CFG, cfg), patch.object(g, "ASSIST_PRESET", 1):
            for n, name in enumerate("ABCD", 1):
                g.ASSIST_PRESET = n
                self.assertEqual(g.assist_raid_name(), name)
                self.assertTrue(g.ok_cand({"count": 1, "hp": n * 10, "cap": 6}))
                self.assertFalse(g.ok_cand({"count": 1, "hp": n * 10 - 1, "cap": 6}))

    def test_legacy_thresholds_are_copied(self):
        tiers = [[2, 60], [4, 80], [99, 95]]
        with patch.dict(g.CFG), patch.object(g.RT, "config_changed"):
            _, errors, _ = g.apply_config({"hp_thresholds": tiers})
            self.assertFalse(errors)
            for n in range(1, 5):
                self.assertEqual(g.preset_thresholds(n), tuple(map(tuple, tiers)))

    def test_first_preset_can_keep_fast_mode(self):
        with patch.dict(g.CFG, {"filter_1": False, "raid_1": "A"}):
            self.assertEqual(g.assist_raid_name(1), "")

    def test_cycle_options_are_available(self):
        opts = g.session_options({"one_cycle": True, "one_cycle_loop": True})
        self.assertTrue(opts["one_cycle"])
        self.assertTrue(opts["one_cycle_loop"])
        for n in range(1, 5):
            self.assertIn(f"hp_thresholds_{n}", gbf_config.defaults())
