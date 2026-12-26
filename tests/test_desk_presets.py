import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import desk_presets as presets


class PresetTests(unittest.TestCase):
    def test_independent_rules_round_trip(self):
        data = presets.defaults()
        data["raid_3"] = "Test raid"
        data["hp_thresholds_3"] = [[2, 65], [5, 90]]
        with tempfile.TemporaryDirectory() as root:
            with patch.object(presets, "path", return_value=Path(root) / "settings.json"):
                presets.save(data)
                self.assertEqual(presets.load(), data)
        self.assertNotEqual(data["hp_thresholds_2"], data["hp_thresholds_3"])

    def test_invalid_tiers_and_url(self):
        data = presets.defaults()
        data["hp_thresholds_2"] = [[4, 70], [2, 50]]
        with self.assertRaises(ValueError):
            presets.validate(data)
        data = presets.defaults()
        data["mode"] = "loop"
        data["one_cycle_url"] = "https://example.com/"
        with self.assertRaises(ValueError):
            presets.validate(data)

    def test_cycle_url(self):
        data = presets.defaults()
        data["mode"] = "once"
        data["one_cycle_url"] = "https://game.granbluefantasy.jp/#quest/supporter/104061/3"
        self.assertIs(presets.validate(data), data)
