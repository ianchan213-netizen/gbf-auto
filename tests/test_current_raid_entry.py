"""Direct raid entry and missed READY transitions. No live browser or input."""

import os
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from refresh_fixture import disabled_refresh
from test_cdp_desk import JP, state, stub_page
from test_seofon_confirmation import entry, inputs

from cdp_engine import battle, siete, water
from cdp_engine.entry import confirm_entry
from cdp_engine.page import ASSIST, current_raid_ok
from raid_vision import PartyNotReady, Unsafe, VerificationRequired, party_check


def compact(**overrides):
    return (
        entry(
            width=1077,
            height=1176,
            url=ASSIST.split("#")[0] + "#quest/supporter_raid/123/999/1/2/0/7",
            text="Set A  Auto Select  EP: 10 >> 8  Drop Items",
            ok=[411, 701],
            cancel=[177, 701],
        )
        | overrides
    )


class DirectEntryTests(unittest.TestCase):
    def setUp(self):
        self.p = stub_page(siete=True)
        self.p._capture = Mock(return_value=Image.new("RGB", (1077, 1176)))
        self.p.tab.evaluate.return_value = compact()
        self.verifier = Mock(
            side_effect=AssertionError("fixed image row should not be used")
        )

    def confirm(self):
        confirm_entry(
            self.p,
            self.verifier,
            Mock(),
            lambda: self.p.sleep.call_count * 0.3,
            "沿用当前队伍",
            current_team=True,
        )

    def test_compact_ok_no_fixed_coordinates_or_party_check_and_no_repeat(self):
        self.p.tab.evaluate.return_value = compact(
            cancel=None, ok=[329, 580], text="Drop Items"
        )
        self.confirm()
        self.assertTrue(self.p.pending_entry)
        with self.assertRaises(Unsafe):
            self.confirm()
        self.assertEqual(
            inputs(self.p.tab),
            [("mousePressed", 329, 580), ("mouseReleased", 329, 580)],
        )
        self.verifier.assert_not_called()

    def test_route_dialog_and_resource_protection(self):
        self.assertTrue(current_raid_ok(compact(dialog=True, partyDialog=True)))
        for invalid in (
            compact(dialog=True),
            compact(okDialog="Buy item?"),
            compact(done=True),
            compact(url=ASSIST),
            compact(url=ASSIST.split("#")[0] + "#quest/supporter/123"),
            compact(controlsBlocked=True),
            compact(ok=None),
            compact(problem=True),
        ):
            self.assertFalse(current_raid_ok(invalid))
        for invalid in (
            compact(dialog=True),
            compact(text="Use a Soul Berry?"),
            compact(text="Not enough EP"),
        ):
            self.p.tab.evaluate.return_value = invalid
            with self.assertRaises(Unsafe):
                self.confirm()
            self.assertFalse(self.p.pending_entry)
            self.p.tab.send.assert_not_called()

    def test_guard_rechecks_ok_before_mouse_down(self):
        for fresh in [
            compact(url=compact()["url"] + "9"),
            compact(epoch=2),
            compact(ok=[411, 699]),
            compact(controlsBlocked=True),
            compact(dialog=True),
            {"verification": True},
        ]:
            self.p.tab.evaluate.side_effect = [compact()] + [fresh] * 5
            with self.assertRaises(
                VerificationRequired if fresh.get("verification") else Unsafe
            ):
                self.confirm()
            self.assertFalse(self.p.pending_entry)
            self.p.tab.send.assert_not_called()

    def test_read_only_and_header_stop(self):
        with self.assertRaises(Unsafe):
            stub_page(readonly=True).confirm_current_raid(compact())
        self.p._capture.side_effect = VerificationRequired()
        with self.assertRaises(VerificationRequired):
            self.confirm()
        self.p.tab.send.assert_not_called()

    def test_japanese_entry_ignores_background_updates_and_presses_once(self):
        first = compact(
            text="サポーター\nBP: 2 → 0\nアイテム情報\nLoading friend list",
            partyBp=[2, 0], dialog=True, partyDialog=True,
        )
        fresh = first | {"text": "サポーター\nBP: 2 → 0\nアイテム情報\nFriend list loaded"}
        self.p.tab.evaluate.side_effect = [first, fresh, fresh, state()]
        with patch("cdp_engine.siete.full_turn") as full:
            self.assertTrue(siete.CurrentFinder(self.p, JP, Mock()).enter(
                False, seofon=False, name="黒銀の翼HL"
            ))
        full.assert_called_once()
        self.assertEqual(inputs(self.p.tab), [
            ("mousePressed", 411, 701), ("mouseReleased", 411, 701),
        ])

    def test_sprite_deck_waits_for_readable_bp_before_confirming(self):
        first = compact(
            text="サポーター\nBP: 2 → 0\nこのクエストではエリクシールは使用できません",
            partyBp=[2, 0], raidDeck=True,
        )
        incomplete = first | {"text": "サポーター", "partyBp": None}
        fresh = first | {"text": first["text"] + "\n召喚石一覧"}
        self.p.tab.evaluate.side_effect = [incomplete, first, fresh, state()]
        with patch("cdp_engine.siete.full_turn") as full:
            self.assertTrue(siete.CurrentFinder(self.p, JP, Mock()).enter(
                False, seofon=False, name="黒銀の翼HL"
            ))
        full.assert_called_once()
        self.assertEqual(inputs(self.p.tab), [
            ("mousePressed", 411, 701), ("mouseReleased", 411, 701),
        ])

    def test_support_summon_exp_bonus_is_not_a_battle_result(self):
        self.p.tab.evaluate.return_value = compact(
            raidDeck=True, partyBp=[2, 0],
            text="サポーター\nアイテムドロップ率と獲得経験値が30%UP\nBP: 2 → 0",
        )
        party = self.p.state()
        self.assertFalse(party["done"])
        self.assertTrue(current_raid_ok(party))

    def test_japanese_entry_stops_when_raid_cost_or_foreground_changes(self):
        first = compact(
            text="サポーター\nBP: 2 → 0\nアイテム情報",
            partyBp=[2, 0], dialog=True, partyDialog=True,
        )
        for fresh in (
            first | {"url": first["url"] + "9"},
            first | {"partyBp": [2, 1]},
            first | {"partyBp": None},
            first | {"partyDialog": False, "okDialog": "別の確認"},
            {"verification": True},
        ):
            with self.subTest(fresh=fresh):
                self.p.tab.evaluate.side_effect = [first] + [fresh] * 5
                with self.assertRaises(Unsafe):
                    siete.CurrentFinder(self.p, JP, Mock()).enter(
                        False, seofon=False, name="黒銀の翼HL"
                    )
                self.assertFalse(self.p.pending_entry)
                self.p.tab.send.assert_not_called()

    @unittest.skipUnless(os.environ.get("WAMDUS_IMAGE"), "compact Wamdus screenshot")
    def test_wamdus_replay_at_reported_size(self):
        with Image.open(os.environ["WAMDUS_IMAGE"]) as src:
            image = Image.new("RGB", (1077, 1176))
            image.paste(src.convert("RGB"), (65, 0))
        with self.assertRaisesRegex(PartyNotReady, "未在同一行"):
            party_check(image, False)
        self.p._capture.return_value = image
        self.p.tab.evaluate.side_effect = [compact(), compact(), state()]
        with patch("cdp_engine.siete.full_turn") as full_turn:
            self.assertTrue(
                siete.CurrentFinder(self.p, JP, Mock()).enter(
                    True, seofon=False, name="Wamdus (Impossible)"
                )
            )
        self.assertEqual(
            inputs(self.p.tab),
            [("mousePressed", 411, 701), ("mouseReleased", 411, 701)],
        )
        full_turn.assert_called_once()


def hud(**kw):
    return state(full=[55, 420], attack=[386, 392], width=490, height=1152) | kw


@patch("cdp_engine.battle.BattleRefresh", new=disabled_refresh)
class MissedReadyTests(unittest.TestCase):
    def setUp(self):
        self.p = Mock()
        self.emit = Mock()

    def run_frames(self, frames, cue=False):
        self.p.state.side_effect = frames
        with (
            patch.object(water, "ready", return_value=None),
            patch.object(water, "summon", return_value=water.Summon(cue, cue)),
        ):
            battle.water_turn(self.p, self.emit)

    def test_slow_battle_controls_and_turn_advance_after_full(self):
        self.run_frames(
            [hud(attack=None)] * 8 + [hud(), hud(), hud(active=True), hud(turn=2)]
        )
        self.p.press.assert_called_once_with(hud(), "full")
        self.p.reload.assert_not_called()

    def test_already_active_never_clicks(self):
        self.run_frames([hud(active=True), hud(active=True), hud(active=True, turn=2)])
        self.p.press.assert_not_called()
        self.p.enable_ready.assert_not_called()

    def test_turn_one_no_ready_confirm_full_then_recheck_after_summon(self):
        self.run_frames(
            [
                hud(),
                hud(),
                hud(),
                hud(active=True),
                hud(active=True),
                hud(epoch=2),
                hud(epoch=2),
                hud(epoch=2, active=True),
            ],
            cue=True,
        )
        self.assertEqual(
            [c.args for c in self.p.press.call_args_list],
            [(hud(), "full"), (hud(epoch=2), "full")],
        )
        self.p.reload.assert_called_once()
        self.p.enable_ready.assert_not_called()

    def test_never_click_attack_or_toggle_twice_without_acknowledgement(self):
        with self.assertRaisesRegex(Unsafe, "未重复切换"):
            self.run_frames([hud()] * 28)
        self.p.press.assert_called_once_with(hud(), "full")
        self.p.reload.assert_not_called()

    def test_popup_and_raid_change_interrupt_confirmation(self):
        for moved in (hud(dialog=True), hud(url=hud()["url"] + "1")):
            with self.assertRaises(Unsafe):
                self.run_frames([hud(), moved])
        self.p.press.assert_not_called()

    def test_full_turn_waits_for_the_old_deck_ok_to_leave_the_battle_route(self):
        before_hud = hud(turn=None, ok=[415, 758], staleEntryOk=True)
        self.p.runtime = None
        self.p.state.side_effect = [before_hud, hud(done=True)]
        battle.full_turn(self.p, self.emit, skip_cutin=False, initial=before_hud)
        self.p.press.assert_not_called()
        self.p.reload.assert_not_called()

    def test_active_during_guard_never_clicks(self):
        page = stub_page()
        page.tab.evaluate.side_effect = [
            hud(),
            hud(),
            hud(active=True),
            hud(active=True),
            hud(active=True),
            hud(active=True, turn=2),
        ]
        page.frame = Mock()
        with (
            patch.object(water, "ready", return_value=None),
            patch.object(water, "summon", return_value=water.Summon(False, False)),
        ):
            battle.water_turn(page, self.emit)
        page.tab.send.assert_not_called()

    @unittest.skipUnless(
        os.environ.get("HUD_IMAGE") and water.FILE.exists(), "private TURN 1 screenshot"
    )
    def test_live_layout_not_ready_or_used_summon(self):
        with Image.open(os.environ["HUD_IMAGE"]) as src:
            screen = src.convert("RGB")
        self.assertIsNone(water.ready(screen))
        self.assertFalse(water.summon(screen).matched)
        self.p.state.side_effect = [
            hud(),
            hud(),
            hud(active=True),
            hud(active=True),
            hud(turn=2),
        ]
        self.p.frame.return_value = screen
        battle.water_turn(self.p, self.emit)
        self.p.press.assert_called_once_with(hud(), "full")
        self.p.reload.assert_not_called()
