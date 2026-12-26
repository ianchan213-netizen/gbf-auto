import unittest

from cdp_engine.idle import IdleWatch
from desk_status import status_values
from desk_presets import defaults, validate


class IdleTests(unittest.TestCase):
    def test_countdown_does_not_restart_interval(self):
        clock = [0]
        watch = IdleWatch(now=lambda: clock[0], choose=lambda a, b: 75)
        self.assertFalse(watch.due({"url": "game", "text": "01:29"}))
        clock[0] = 74
        self.assertFalse(watch.due({"url": "game", "text": "00:15"}))
        clock[0] = 75
        self.assertTrue(watch.due({"url": "game", "text": "00:14"}))
        self.assertFalse(watch.due({"url": "game", "text": "00:14"}))

    def test_navigation_and_reset_restart_interval(self):
        clock = [0]
        watch = IdleWatch(now=lambda: clock[0], choose=lambda a, b: 60)
        watch.due({"url": "one"})
        clock[0] = 59
        watch.due({"url": "two"})
        clock[0] = 100
        self.assertFalse(watch.due({"url": "two"}))
        watch.reset()
        clock[0] = 200
        self.assertFalse(watch.due({"url": "two"}))


class DeskStatusTests(unittest.TestCase):
    def test_status_fields(self):
        values = status_values({"now": 100, "session": {"running": True, "phase_since": 90, "started_at": 80},
            "options": {"assist_preset": 3}, "stats": {"battles_done": 2, "max_battles": 5,
            "candidate": {"i": 2, "hp": 70}, "rest_until": 110}})
        self.assertEqual(len(values), 14)
        self.assertEqual(values[3], "2 / 5")
        self.assertIn("70%", values[5])
        self.assertIn("10", values[9])

    def test_preset_defaults_and_scroll_limit(self):
        data = defaults()
        validate(data)
        data["list_scroll_max"] = 51
        with self.assertRaises(ValueError):
            validate(data)


if __name__ == "__main__":
    unittest.main()
