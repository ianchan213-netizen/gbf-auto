"""No game, browser or network. Verify cross-page search, limits and stale controls."""

import os
import unittest
from refresh_fixture import disabled_refresh
from unittest.mock import patch as refresh_patch
from unittest.mock import Mock, call, patch

from PIL import Image
from test_cdp_desk import EN, JP, PARTY, listing, row, state, stub_page

from cdp_engine import finder, limits, notice, siete
from cdp_engine.battle import full_turn
from cdp_engine.page import TargetChanged
from cdp_engine.session import Config, Controller
from raid_session import Resting, Stalled
from raid_vision import Unsafe, VerificationRequired

EN_LIMIT = (
    "Raids\nYou can only provide backup in up to three\nraid battles at once.\nOK"
)
JP_LIMIT = "マルチバトル\n救援できるマルチバトルは最大３つまでです。\nOK"


def bus(n, hp, idx=0):
    return row(name=finder.PBHL, capacity=30, count=n, hp=hp, i=idx, key=str(idx))


def rooms(*cards, more=False):
    return listing(
        text="Backup Requests Finder " + finder.PBHL, cards=list(cards), more=more
    )


@refresh_patch("cdp_engine.battle.BattleRefresh", new=disabled_refresh)
class FinderTests(unittest.TestCase):
    def test_exact_thresholds(self):
        for n in range(1, 30):
            minimum = 50 if n <= 2 else 70 if n <= 4 else 90
            self.assertTrue(finder.eligible(bus(n, minimum), True))
            self.assertFalse(finder.eligible(bus(n, minimum - 0.01), True))
        for item in [
            bus(0, 100),
            bus(30, 100),
            bus(31, 100),
            bus(1, None),
            bus(None, 95),
            bus(2, 101),
            row(),
            dict(bus(1, 95), capacity=6),
            dict(bus(1, 95), key=""),
        ]:
            self.assertFalse(finder.eligible(item, True))
        self.assertFalse(finder.eligible(bus(1, 95), False))

    def test_later_priority_beats_first_eligible(self):
        page = Mock()
        top = rooms(bus(2, 99), bus(1, 85, 1), more=True)
        second = rooms(bus(1, 90, 2))
        page.state.side_effect = [None, top, None, second]
        self.assertTrue(finder.select(page, Mock(), pbhl=True))
        page.select_row.assert_called_once_with(bus(1, 90, 2), pbhl=True)

    def test_no_priority_returns_first_not_highest(self):
        page = Mock()
        page.state.side_effect = [
            None,
            rooms(bus(3, 70), bus(5, 100, 1), more=True),
            None,
            rooms(bus(2, 99, 2)),
            None,
        ]
        self.assertTrue(finder.select(page, Mock(), pbhl=True))
        page.select_row.assert_called_once_with(bus(3, 70), pbhl=True)
        self.assertEqual(page.state.call_args_list[-1], call("top"))

    def test_scroll_stops_on_repeated_page_without_candidates(self):
        page = Mock()
        top = rooms(bus(30, 100), bus(2, 49, 1), more=True)
        page.state.side_effect = [None, top, None, top]
        self.assertFalse(finder.select(page, Mock(), pbhl=True))
        page.select_row.assert_not_called()
        page.sleep.assert_called_with(6)

    def test_refresh_then_scan_new_cards(self):
        page = Mock()
        before = rooms(bus(1, 100))
        after = rooms(bus(2, 90))
        page.state.side_effect = [before, before, after, None, after]
        self.assertTrue(finder.find_pbhl(page, Mock()))
        page.press.assert_called_once_with(before, "refresh")
        page.select_row.assert_called_once_with(bus(2, 90), pbhl=True)

    def test_unchanged_list_never_clicks(self):
        page = Mock()
        page.state.return_value = rooms(bus(1, 90))
        with self.assertRaises(Stalled):
            finder.find_pbhl(page, Mock())
        page.select_row.assert_not_called()

    def test_revalidate_immediately_before_click(self):
        page = stub_page()
        page.tab.evaluate.return_value = rooms(bus(2, 49))
        with self.assertRaises(TargetChanged):
            page.select_row(bus(2, 65), pbhl=True)
        page.tab.send.assert_not_called()

    def test_no_mixed_raid_clicks(self):
        seofon = listing(
            text="Backup Requests Finder Seofon (Impossible)",
            cards=[row(name=finder.SEOFON, capacity=6)],
        )
        self.assertTrue(siete.is_list(seofon))
        self.assertFalse(finder.on_list(seofon, True))
        self.assertFalse(siete.is_list(rooms(bus(3, 71))))
        self.assertTrue(siete.is_list(listing()))
        with self.assertRaises(ValueError):
            Config(JP.game, tiered_pbhl=True)

    @patch("cdp_engine.siete.confirm_entry")
    def test_english_seofon_confirms_once_and_starts_full(self, confirm):
        page = Mock()
        card = row(name=finder.SEOFON, capacity=6)
        screen = listing(
            text="Backup Requests Finder Seofon (Impossible)", cards=[card]
        )
        page.state.side_effect = [
            screen,
            screen,
            screen,
            state(url=PARTY, text="Drop Items"),
            state(),
            state(turn=2),
        ]
        self.assertTrue(siete.Siete(page, JP, Mock()).one())
        page.select_row.assert_called_once_with(card)
        confirm.assert_called_once()
        self.assertEqual(
            page.press.call_args_list, [call(screen, "refresh"), call(state(), "full")]
        )


class ThreeRaidTests(unittest.TestCase):
    def test_localized_messages(self):
        for text in [
            JP_LIMIT,
            JP_LIMIT.replace("３", "3"),
            EN_LIMIT,
            EN_LIMIT.replace("three", "3"),
            EN_LIMIT.upper(),
        ]:
            self.assertTrue(limits.is_limit(text))
        for text in [
            "Raids OK",
            "Pending Battles",
            "Three raid battles",
            "最大30人",
            "3/30",
        ]:
            self.assertFalse(limits.is_limit(text))

    def test_two_languages_across_both_modes(self):
        for msg in [JP_LIMIT, EN_LIMIT]:
            for jp in [False, True]:
                page = stub_page(siete=jp)
                page.tab.evaluate.return_value = listing(text=msg, ok=[239, 639])
                with self.assertRaises(limits.BackupLimit):
                    page.state()
                page.tab.send.assert_not_called()

    @patch("cdp_engine.recent.wait_for_space")
    def test_exactly_one_ok_despite_changing_counts_and_one_wait(self, gate):
        page = stub_page()
        page.pending_entry = True
        first = listing(text=EN_LIMIT + "\n2/6", ok=[239, 639])
        next_count = listing(text=EN_LIMIT + "\n3/6", ok=[239, 639])
        page.tab.evaluate.side_effect = [first, first, next_count, next_count, listing()]
        limits.handle_limit(page, (175, 175), Mock())
        gate.assert_called_once()
        self.assertEqual(
            [c.args[1]["type"] for c in page.tab.send.call_args_list],
            ["mousePressed", "mouseReleased"],
        )
        page.sleep.assert_called_once_with(175)
        self.assertFalse(page.pending_entry)

    @patch("cdp_engine.recent.wait_for_space")
    def test_stuck_notice_refreshes_once_and_does_not_confirm_twice(self, gate):
        page = stub_page(siete=True)
        dialog = listing(text=JP_LIMIT, ok=[240, 635])
        page.tab.evaluate.side_effect = [dialog] * 6 + [listing(epoch=2)]
        limits.handle_limit(page, (175, 175), Mock())
        gate.assert_called_once()
        self.assertEqual(
            [c.args[0] for c in page.tab.send.call_args_list],
            ["Input.dispatchMouseEvent", "Input.dispatchMouseEvent", "Page.reload"],
        )

    def test_unresolved_after_reload_does_not_loop(self):
        page = stub_page(siete=True)
        dialog = listing(text=JP_LIMIT, ok=[240, 635])
        page.tab.evaluate.side_effect = [dialog] * 6 + [dict(dialog, epoch=2)]
        with self.assertRaisesRegex(Unsafe, "仍显示"):
            limits.handle_limit(page, (1, 1), Mock())
        self.assertEqual(page.tab.send.call_count, 3)

    def test_verification_overrides_known_limit(self):
        page = stub_page()
        page.tab.evaluate.return_value = listing(text=EN_LIMIT + " Access Verification")
        with self.assertRaises(VerificationRequired):
            page.state()
        page.tab.send.assert_not_called()

    def test_stop_during_wait_never_refreshes(self):
        page = stub_page(siete=True)
        page.tab.evaluate.return_value = listing(text=JP_LIMIT, ok=[240, 635])
        page.sleep.side_effect = Resting("break")
        with self.assertRaises(Resting):
            limits.handle_limit(page, (1, 1), Mock())
        self.assertEqual(page.tab.send.call_count, 2)

    @patch("cdp_engine.recent.wait_for_space")
    @patch("cdp_engine.session.run_session")
    def test_english_controller_resumes_after_limit(self, run, gate):
        page = stub_page()
        dialog = listing(text=EN_LIMIT, ok=[239, 639])
        page.tab.evaluate.side_effect = [dialog] * 5 + [rooms(bus(2, 80))] * 2
        Controller(page, EN, Mock()).run()
        gate.assert_called_once()
        run.assert_called_once()
        self.assertEqual(page.tab.send.call_count, 2)

    @unittest.skipUnless(
        os.environ.get("EN_LIMIT_IMAGE")
        and os.environ.get("JP_LIMIT_IMAGE")
        and notice.FILE.is_file(),
        "private notice images",
    )
    def test_private_screens_at_four_scales_and_no_text(self):
        for lang in ("en", "jp"):
            with Image.open(os.environ[lang.upper() + "_LIMIT_IMAGE"]) as src:
                im = src.convert("RGB")
            for k in (0.8, 1, 1.25, 1.5):
                scaled = im.resize((round(im.width * k), round(im.height * k)))
                self.assertEqual(notice.match(scaled)[0], lang)
            page = stub_page()
            page.tab.evaluate.return_value = listing(
                dialog=True, ok=None, width=im.width, height=im.height
            )
            page._capture = Mock(return_value=im)
            with self.assertRaises(limits.BackupLimit):
                page.state()
            self.assertTrue(page.dismiss_limit(page.state(allow_limit=True)))
            self.assertEqual(page.tab.send.call_count, 2)


@refresh_patch("cdp_engine.battle.BattleRefresh", new=disabled_refresh)
class StaleButtonTests(unittest.TestCase):
    def test_full_turn_changes_during_click_check(self):
        page = stub_page()
        page.tab.evaluate.return_value = state(turn=2)
        full_turn(page, Mock(), skip_cutin=True, initial=state())
        page.tab.send.assert_not_called()

    @patch.object(siete.Siete, "back")
    def test_stale_refresh_after_four_then_recover_to_fifth(self, back):
        page = stub_page(siete=True)
        start = listing()
        changed = listing(refresh=None)
        later = listing(epoch=2)
        page.tab.evaluate.side_effect = [
            start,
            start,
            changed,
            changed,
            changed,
            later,
            later,
            later,
            later,
        ]
        controller = Controller(page, Config(JP.game, maximum=5), Mock())
        controller.count = 4
        first = siete.Siete.one
        attempts = []

        def play(script):
            attempts.append(True)
            return first(script) if len(attempts) == 1 else True

        with patch.object(siete.Siete, "one", play):
            controller.run()
        self.assertEqual(controller.count, 5)
        self.assertFalse(controller.recovered)
        self.assertEqual(
            [c.args[0] for c in page.tab.send.call_args_list],
            ["Page.reload", "Page.navigate"],
        )
