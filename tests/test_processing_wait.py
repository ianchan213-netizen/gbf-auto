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
