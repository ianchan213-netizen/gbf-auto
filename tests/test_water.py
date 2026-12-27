"""Water PBHL. The state-machine tests use no sample images or live Chrome."""

import os
import unittest
from refresh_fixture import disabled_refresh
from unittest.mock import patch as refresh_patch
from unittest.mock import Mock, call, patch

from PIL import Image
from test_cdp_desk import EN, JP, PARTY, listing, state, stub_page

from cdp_engine import water
from cdp_engine.battle import water_turn
from cdp_engine.session import Config, Controller
from raid_vision import Unsafe, VerificationRequired

ON = water.Ready(True, (235, 366))
OFF = water.Ready(False, (235, 366))
PAIR = water.Summon(True, True)
EMPTY = water.Summon(False, False)
SAMPLES = all(os.environ.get(k + "_IMAGE") for k in ("WATER", "READY", "OFF", "SUMMON"))


@refresh_patch("cdp_engine.battle.BattleRefresh", new=disabled_refresh)
class WaterFlow(unittest.TestCase):
    def setUp(self):
        self.page = Mock()
        self.page.enable_ready.return_value = True
        self.log = Mock()
        for name in ("ready", "summon"):
            patcher = patch.object(water, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def test_initially_enabled_refresh_once_and_enable_after_loading(self):
        old = state()
        new = state(epoch=2)
        self.page.state.side_effect = [old, old, old, new, new, new]
        self.ready.side_effect = [ON, OFF, OFF, ON]
        self.summon.return_value = PAIR
        water_turn(self.page, self.log)
        self.page.reload.assert_called_once_with(old)
        self.page.enable_ready.assert_called_once_with(new, OFF)
        self.page.press.assert_not_called()
        self.assertIn("刷新后已确认", str(self.log.call_args))

    def test_already_enabled_never_toggles(self):
        self.page.state.side_effect = [state(), state(), state(epoch=2)]
        self.ready.side_effect = [ON, ON]
        self.summon.return_value = PAIR
        water_turn(self.page, self.log)
        self.page.reload.assert_called_once()
        self.page.enable_ready.assert_not_called()

    def test_one_tap_per_document_not_per_frame(self):
        self.page.state.side_effect = [state()] * 4 + [state(epoch=2)] * 3
        self.ready.side_effect = [OFF, OFF, ON, OFF, OFF, ON]
        self.summon.return_value = PAIR
        water_turn(self.page, self.log)
        self.assertEqual(
            self.page.enable_ready.call_args_list,
            [call(state(), OFF), call(state(epoch=2), OFF)],
        )

    def test_different_frames_never_combine_into_a_cue(self):
        self.page.state.side_effect = [state(), state(), state(turn=2)]
        self.ready.return_value = ON
        self.summon.side_effect = [water.Summon(True, False), water.Summon(False, True)]
        water_turn(self.page, self.log)
        self.page.reload.assert_not_called()

    def test_transient_effect_not_reloaded(self):
        self.page.state.side_effect = [state(), state(), state(turn=2)]
        self.ready.return_value = ON
        self.summon.side_effect = [PAIR, EMPTY, EMPTY]
        water_turn(self.page, self.log)
        self.page.reload.assert_not_called()

    def test_never_assume_missing_ready_is_enabled(self):
        self.page.state.return_value = state()
        self.ready.return_value = None
        with self.assertRaisesRegex(Unsafe, "Enabled"):
            water_turn(self.page, self.log)
        self.page.enable_ready.assert_not_called()
        self.page.reload.assert_not_called()

    def test_never_assume_click_succeeded(self):
        self.page.state.return_value = state()
        self.ready.side_effect = [OFF] + [None] * 6
        with self.assertRaisesRegex(Unsafe, "Enabled"):
            water_turn(self.page, self.log)
        self.page.enable_ready.assert_called_once()
        self.summon.assert_not_called()

    def test_changed_raid_after_reload_is_not_tapped(self):
        self.page.state.side_effect = [
            state(),
            state(),
            state(url=state()["url"] + "4", epoch=2),
        ]
        self.ready.side_effect = [ON, OFF]
        self.summon.return_value = PAIR
        with self.assertRaisesRegex(Unsafe, "战斗已切换"):
            water_turn(self.page, self.log)
        self.page.enable_ready.assert_not_called()

    def test_verification_during_cue_recheck_stops(self):
        self.page.state.return_value = state()
        self.page.frame.side_effect = [Mock(), Mock(), VerificationRequired()]
        self.ready.return_value = ON
        self.summon.return_value = PAIR
        with self.assertRaises(VerificationRequired):
            water_turn(self.page, self.log)
        self.page.reload.assert_not_called()

    def test_enabled_appears_just_before_tap(self):
        page = stub_page()
        page.frame = Mock(return_value=Image.new("RGB", (600, 1050)))
        frame = state()
        page.last_frame = (frame["url"], 1, 600, 1050)
        page.tab.evaluate.return_value = frame
        self.ready.return_value = ON
        self.assertFalse(page.enable_ready(frame, OFF))
        page.tab.send.assert_not_called()

    def test_readonly_and_wrong_url_never_tap_ready(self):
        for readonly, frame in [(True, state()), (False, listing())]:
            page = stub_page(readonly=readonly)
            with self.assertRaises(Unsafe):
                page.enable_ready(frame, OFF)
            page.tab.send.assert_not_called()

    def test_incompatible_configuration(self):
        with self.assertRaises(ValueError):
            Config(JP.game, water_pbhl=True)


@unittest.skipUnless(SAMPLES, "private water screenshots")
class WaterReference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for tag in ("READY", "OFF", "WATER", "SUMMON"):
            with Image.open(os.environ[tag + "_IMAGE"]) as original:
                setattr(cls, tag.lower(), original.convert("RGB"))

    def test_ready_on_off_and_battle_at_multiple_scales(self):
        for k in (0.67, 0.8, 1, 1.25, 1.5, 2):

            def scaled(image, k=k):
                resized = image.resize(
                    (round(image.width * k), round(image.height * k))
                )
                canvas = Image.new(
                    "RGB", (resized.width + 94, resized.height + 58), (33, 33, 35)
                )
                canvas.paste(resized, (37, 17))
                return canvas

            with self.subTest(scale=k):
                self.assertTrue(water.ready(scaled(self.ready)).enabled)
                self.assertFalse(water.ready(scaled(self.off)).enabled)
                self.assertTrue(water.summon(scaled(self.summon)).matched)
                self.assertFalse(water.party(scaled(self.water))[1])

    def test_missing_marker_and_missing_call(self):
        only_call = self.summon.copy()
        only_call.paste((0, 0, 0), (8, 146, 45, 186))
        only_icon = self.summon.copy()
        only_icon.paste((0, 0, 0), (343, 627, 472, 658))
        self.assertEqual(water.summon(only_call), water.Summon(False, True))
        self.assertEqual(water.summon(only_icon), water.Summon(True, False))
        self.assertIsNone(water.ready(self.summon))
        self.assertIsNone(water.ready(self.off.crop((0, 0, 468, 421))))

    @unittest.skipUnless(os.environ.get("PARTY_IMAGE"), "private fire profile")
    def test_never_match_old_fire_team(self):
        with Image.open(os.environ["PARTY_IMAGE"]) as fire:
            self.assertIn("Set A", water.party(fire.convert("RGB"))[1])

    @unittest.skipUnless(os.environ.get("LIST_IMAGE"), "private Finder image")
    @refresh_patch("cdp_engine.battle.BattleRefresh", new=disabled_refresh)
    @patch("cdp_engine.session.full_turn")
    def test_full_finder_to_ready_cycle(self, common_full):
        with Image.open(os.environ["LIST_IMAGE"]) as image:
            cards = image.convert("RGB")
        page = Mock(pending_entry=False)
        text = "Backup Requests\nFinder\n" + "\n".join(
            f"{EN.game.profile['title']}\nHP EP {n}/30 01:15:11 EP 1/2 Quest Host: Test"
            for n in [4, 1, 2, 2, 2]
        )
        page.read.side_effect = [
            text,
            text,
        ]
        page.state.side_effect = [
            listing(text=text),
            state(url=PARTY, text="Set A Auto Select Cancel OK"),
            state(url=PARTY, text="Set A Auto Select Cancel OK"),
            state(url=PARTY, text="Drop Items"),
            state(),
            state(),
            state(epoch=2),
            state(epoch=2),
        ]
        page.frame.side_effect = [
            cards,
            cards,
            self.water,
            self.water,
            self.ready,
            self.summon,
            self.summon,
            self.off,
            self.ready,
        ]
        page.enable_ready.return_value = True
        ctrl = Controller(
            page, Config(EN.game, full=True, water_pbhl=True, maximum=1), Mock()
        )
        ctrl.run()
        self.assertEqual(ctrl.count, 1)
        self.assertEqual(page.click.call_count, 2)
        page.reload.assert_called_once()
        page.enable_ready.assert_called_once()
        common_full.assert_not_called()
