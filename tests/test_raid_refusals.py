"""Offline reproductions of the two distinct English raid refusals."""

import os
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from test_cdp_desk import PARTY, listing, state, stub_page
from test_current_panel import screen

from cdp_engine import limits, notice, panel, session, siete
from cdp_engine.page import ASSIST, SupporterProblem
from raid_vision import Unsafe, VerificationRequired

FULL = "This raid battle is full. You can't participate."
LIMIT = "You can only provide backup in up to three raid battles at once."


def popup(**kw):
    return (
        listing(
            url=PARTY,
            dialog=True,
            okDialog=f"Battle\n{FULL}\nOK",
            text=f"EP: 2 >> 0\nBattle\n{FULL}\nOK",
            ok=[345, 1032],
            width=696,
            height=1876,
            refresh=None,
        )
        | kw
    )


def cap(**kw):
    return listing(text=LIMIT, ok=[234, 648], dialog=True) | kw


def actions(page):
    return [c.args[1].get("type", c.args[0]) for c in page.tab.send.call_args_list]


CLICK = ["mousePressed", "mouseReleased"]


class FullRefusalTests(unittest.TestCase):
    def test_full_after_selection_ok_once_and_search_original_panel(self):
        page = stub_page()
        cfg = session.Config(panel.Current(), maximum=1)
        ctrl = session.Controller(page, cfg, Mock())
        page.tab.evaluate.side_effect = (
            [screen(), screen()] + [popup()] * 5 + [screen()] * 3
        )

        def one(script):
            if not page.tab.send.called:
                page.pending_entry = True
                page.state()
                self.fail("full must interrupt pending entry")
            self.assertFalse(page.pending_entry)
            script.wait_list()
            return True

        with patch.object(siete.CurrentFinder, "one", one):
            ctrl.run()
        self.assertEqual(ctrl.count, 1)
        self.assertEqual(actions(page), CLICK)
        self.assertEqual(page.tab.send.call_args.args[1]["y"], 1032)
        self.assertFalse(ctrl.recovered)

    def test_go_back_if_original_supporter_is_still_visible(self):
        page = stub_page()
        first = page_state(page, popup())
        party = listing(url=PARTY, text="EP: 2 >> 0", cancel=[178, 766], ok=[440, 766])
        page.tab.evaluate.side_effect = [popup()] * 2 + [party] * 7
        limits.handle_full(page, first, Mock())
        self.assertEqual(actions(page), CLICK + ["Page.navigate"])
        self.assertEqual(page.tab.send.call_args.args[1]["url"], ASSIST)

    def test_stuck_notice_no_double_press_or_reload(self):
        page = stub_page()
        first = page_state(page, popup())
        with self.assertRaisesRegex(Unsafe, "超时"):
            limits.handle_full(page, first, Mock())
        self.assertEqual(actions(page), CLICK)

    def test_only_the_scoped_full_modal_is_actionable(self):
        for s in [
            popup(okDialog=None),
            popup(okDialog="Use a soul berry? OK"),
            popup(okDialog="Confirm OK"),
            popup(dialog=False),
            popup(ok=None),
        ]:
            page = stub_page()
            first = page_state(page, s)
            with self.assertRaisesRegex(Unsafe, "独立 OK"):
                limits.handle_full(page, first, Mock())
            page.tab.send.assert_not_called()

    def test_full_ok_still_appearing(self):
        page = stub_page()
        first = page_state(page, popup(ok=None, okDialog=None))
        page.tab.evaluate.side_effect = [popup()] * 3 + [screen()]
        limits.handle_full(page, first, Mock())
        self.assertEqual(actions(page), CLICK)

    def test_changed_party_or_confirmation_never_receives_old_ok(self):
        for stale in [
            popup(epoch=2),
            popup(url=ASSIST),
            popup(ok=[110, 150]),
            listing(url=PARTY, ok=[345, 1032]),
        ]:
            page = stub_page()
            first = page_state(page, popup())
            page.tab.evaluate.side_effect = [popup(), stale]
            self.assertFalse(page.dismiss_full(first))
            page.tab.send.assert_not_called()

    def test_verification_and_other_warnings_have_priority(self):
        for msg in (
            "Access Verification",
            "Maintenance",
            "Not enough EP",
            "Use a Soul Berry?",
            LIMIT,
        ):
            page = stub_page()
            page.tab.evaluate.return_value = popup(text=FULL + "\n" + msg)
            with self.assertRaises(Unsafe) as caught:
                page.state()
            self.assertNotIsInstance(
                caught.exception, (limits.RoomFull, SupporterProblem)
            )
            page.tab.send.assert_not_called()
        page = stub_page(readonly=True)
        page.tab.evaluate.return_value = popup()
        with self.assertRaises(Unsafe):
            page.state()
        page.tab.send.assert_not_called()

    @unittest.skipUnless(os.environ.get("FULL_RAID_IMAGE"), "private room-full popup")
    def test_original_english_full_dialog_and_deliberately_wrong_button(self):
        with Image.open(os.environ["FULL_RAID_IMAGE"]) as src:
            original = src.convert("RGB")
        for factor in (0.55, 0.65, 0.8, 1, 1.25, 1.5):
            im = original.resize(tuple(round(v * factor) for v in original.size))
            page = stub_page()
            page._capture = Mock(return_value=im)
            first = page_state(page, popup(text="Drop Items", okDialog="Battle\nOK"))
            self.assertTrue(first["roomFull"])
            self.assertFalse(notice.full_image(im, (80, 168)))
            self.assertIsNone(notice.match(im))


def page_state(page, s):
    page.tab.evaluate.return_value = s
    return page.state(inspect_refusal=True)


class RaceTests(unittest.TestCase):
    @patch("cdp_engine.recent.wait_for_space")
    def test_background_refresh_or_counter_change_does_not_block_limit(self, gate):
        page = stub_page()
        page.tab.evaluate.side_effect = [cap()] * 3 + [
            cap(refresh=None, text=LIMIT + "\n3/6"),
            screen(),
        ]
        limits.handle_limit(page, (180, 180), Mock())
        gate.assert_called_once()
        self.assertEqual(actions(page), CLICK)
        page.sleep.assert_called_once_with(180)

    @patch("cdp_engine.recent.wait_for_space")
    def test_changed_ok_settles_then_only_new_button_pressed(self, gate):
        page = stub_page()
        page.tab.evaluate.side_effect = (
            [cap()] * 2 + [cap(ok=[234, 623])] * 4 + [screen()]
        )
        limits.handle_limit(page, (180, 180), Mock())
        self.assertEqual(actions(page), CLICK)
        self.assertEqual(page.tab.send.call_args.args[1]["y"], 623)

    def test_limit_text_arrives_after_refresh_button_disappears(self):
        page = stub_page()
        s = screen()
        page.tab.evaluate.side_effect = [s, screen(refresh=None), cap()]
        with self.assertRaises(limits.BackupLimit):
            page.select_row(s["cards"][0], panel=panel.Target.read(s))
        page.tab.send.assert_not_called()

    def test_stale_target_is_not_pressed_and_change_is_named(self):
        page = stub_page()
        s = screen()
        page.tab.evaluate.side_effect = [s, screen(slot=4)]
        with self.assertRaisesRegex(Unsafe, "slot"):
            page.select_row(s["cards"][0], panel=panel.Target.read(s))
        page.tab.send.assert_not_called()

    def test_verification_at_the_last_moment(self):
        for s in [popup(), cap()]:
            page = stub_page()
            page.tab.evaluate.side_effect = [s, s, {"verification": True}]
            with self.assertRaises(VerificationRequired):
                if s["url"] == ASSIST:
                    page.dismiss_limit(page.state(allow_limit=True))
                else:
                    page.dismiss_full(page.state(inspect_refusal=True))
            page.tab.send.assert_not_called()

    @unittest.skipUnless(
        os.environ.get("NEW_LIMIT_IMAGE") and notice.FILE.exists(), "private cap"
    )
    def test_english_cap_is_not_a_full_room(self):
        with Image.open(os.environ["NEW_LIMIT_IMAGE"]) as src:
            original = src.convert("RGB")
        for k in (0.8, 1, 1.25, 1.5):
            im = original.resize(tuple(round(v * k) for v in original.size))
            self.assertEqual(notice.match(im)[0], "en")
            self.assertFalse(notice.full_image(im, (234 * k, 648 * k)))


class SupporterRecoveryTests(unittest.TestCase):
    def test_ended_or_shortage_refresh_once_then_recheck_pinned_panel(self):
        for text in ["Battle has ended", "Insufficient AP", "Not enough EP"]:
            page = stub_page()
            warning = listing(url=PARTY, text=text, ok=[234, 650], dialog=True)
            new = screen(epoch=2)
            page.tab.evaluate.side_effect = [
                screen(),
                screen(),
                warning,
                warning,
                warning,
                new,
                new,
                new,
            ]
            ctrl = session.Controller(
                page, session.Config(panel.Current(), maximum=1), Mock()
            )
            with patch.object(siete.CurrentFinder, "one") as one:
                one.side_effect = lambda page=page: (
                    bool(page.tab.send.called) or page.state()
                )
                ctrl.run()
            self.assertEqual(actions(page), ["Page.reload"])
            self.assertEqual(ctrl.count, 1)

    def test_unresolved_resource_error_stops_without_paying_or_reloading_again(self):
        page = stub_page()
        s = listing(url=PARTY, text="Not enough EP", ok=[225, 620])
        page.tab.evaluate.side_effect = [s, s, dict(s, epoch=2)]
        ctrl = session.Controller(page, session.Config(panel.Current()), Mock())
        with self.assertRaisesRegex(Unsafe, "仍提示"):
            ctrl.run()
        self.assertEqual(actions(page), ["Page.reload"])

    def test_never_refresh_manual_prompts_unknown_screens_or_changed_routes(self):
        for s in [
            listing(text="Battle has ended"),
            state(text="Raid full"),
            listing(url=PARTY, text="Use a soul berry?"),
            listing(url=PARTY, text="Sign in to play"),
            listing(url=PARTY, text="Not enough EP. Restore EP?"),
            popup(text="Maintenance"),
            listing(url=PARTY, text="Access Verification"),
        ]:
            page = stub_page()
            page.tab.evaluate.return_value = s
            with self.assertRaises(Unsafe):
                session.Controller(page, session.Config(panel.Current()), Mock()).run()
            page.tab.send.assert_not_called()

    def test_changed_into_full_refusal_before_reload(self):
        page = stub_page()
        page.tab.evaluate.side_effect = [
            listing(url=PARTY, text="Battle has ended"),
            popup(),
        ]
        with self.assertRaises(SupporterProblem) as exc:
            page.state()
        with self.assertRaises(limits.RoomFull):
            page.reload(exc.exception.state, recovery=True)
        page.tab.send.assert_not_called()
