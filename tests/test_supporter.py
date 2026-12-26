"""English CDP confirmation without relying on the text of image-backed buttons."""

import base64
import os
import unittest
from unittest.mock import Mock

from PIL import Image
from test_cdp_desk import BATTLE, PARTY, listing, state, stub_page

from cdp_engine import water
from cdp_engine.entry import confirm_entry
from cdp_engine.page import ASSIST, supporter
from raid_session import Stalled, is_party
from raid_vision import PartyNotReady, Unsafe, VerificationRequired

URL = ASSIST.split("#")[0] + "#quest/supporter_raid/123456/301061/1/2/0/7"
PARTIAL = "Chat Settings Help\nLvl 250 Varuna\nDrop Items\nEP: 10 >> 8"


def panel(**kw):
    return state(url=URL, text=PARTIAL, turn=None, full=None) | kw


class SupporterTests(unittest.TestCase):
    def setUp(self):
        self.tab = stub_page()
        self.tab.tab.evaluate.return_value = panel()
        self.tab.frame = Mock(return_value=Image.new("RGB", (600, 1050)))
        self.tab.last_frame = (URL, 1, 600, 1050)
        self.verify = Mock(return_value=((350, 750), []))
        self.emit = Mock()
        self.elapsed = 0

        def sleep(seconds):
            self.tab.check()
            self.elapsed += seconds

        self.tab.sleep.side_effect = sleep

    def run_confirm(self):
        confirm_entry(
            self.tab, self.verify, self.emit, lambda: self.elapsed, "核对完成"
        )

    def test_exact_route_only(self):
        for url in (URL, PARTY):
            self.assertTrue(supporter(panel(url=url)))
        for url in [
            URL + "other",
            URL.replace(".jp/", ".jp.example/"),
            BATTLE,
            ASSIST,
            URL + "?x=1",
        ]:
            self.assertFalse(supporter(panel(url=url)))

    def test_slow_buttons_and_incomplete_text_still_confirm_once(self):
        self.assertFalse(is_party(PARTIAL))
        self.tab.tab.evaluate.side_effect = [
            listing(text="Backup Requests Finder"),
            panel(text=""),
            panel(),
            panel(),
            panel(),
            panel(),
            panel(),  # Final verification check just before the press.
        ]
        result = ((350, 750), [])
        self.verify.side_effect = [
            PartyNotReady("no panel"),
            PartyNotReady("no controls"),
            result,
            result,
            result,
        ]
        self.run_confirm()
        self.assertTrue(self.tab.pending_entry)
        self.assertEqual(self.verify.call_count, 5)
        self.assertEqual(
            [c.args[1]["type"] for c in self.tab.tab.send.call_args_list],
            ["mousePressed", "mouseReleased"],
        )
        self.assertIn("网页按钮文字不全", str(self.emit.call_args_list))

    def test_incomplete_assist_page_during_navigation(self):
        self.tab.tab.evaluate.side_effect = [
            listing(text="Chat Settings Help"),
            panel(),
            panel(),
            panel(),
            panel(),  # Final verification check just before the press.
        ]
        self.run_confirm()
        self.assertTrue(self.tab.pending_entry)
        self.assertEqual(self.tab.tab.send.call_count, 2)

    def test_no_action_when_assist_remains_unknown(self):
        self.tab.tab.evaluate.return_value = listing(text="Chat Settings Help")
        with self.assertRaises(Unsafe) as raised:
            self.run_confirm()
        self.assertNotIsInstance(raised.exception, Stalled)
        self.tab.tab.send.assert_not_called()

    def test_missing_controls_timeout_without_click_or_recovery(self):
        self.verify.side_effect = PartyNotReady("missing OK")
        with self.assertRaisesRegex(Unsafe, "18 秒") as raised:
            self.run_confirm()
        self.assertNotIsInstance(raised.exception, Stalled)
        self.tab.tab.send.assert_not_called()

    def test_confirmation_page_not_reached(self):
        self.tab.tab.evaluate.return_value = listing(text="Backup Requests Finder")
        with self.assertRaises(Stalled):
            self.run_confirm()
        self.tab.tab.send.assert_not_called()

    def test_complete_dom_text_alone_is_insufficient(self):
        self.tab.tab.evaluate.return_value = panel(text="Auto Select Cancel OK")
        self.verify.side_effect = PartyNotReady("buttons hidden")
        with self.assertRaises(Unsafe):
            self.run_confirm()
        self.tab.tab.send.assert_not_called()

    def test_room_or_document_changed(self):
        for changed in [
            panel(epoch=2),
            panel(url=URL + "9"),
            listing(),
            panel(width=640),
        ]:
            with self.subTest(changed=changed):
                self.tab.tab.evaluate.side_effect = [panel(), changed]
                with self.assertRaises(Unsafe):
                    self.run_confirm()
                self.tab.tab.send.assert_not_called()

    def test_partial_with_verification_never_gets_a_second_click(self):
        self.tab.tab.evaluate.side_effect = [panel(), panel(), {"verification": True}]
        with self.assertRaises(VerificationRequired):
            self.run_confirm()
        self.tab.tab.send.assert_not_called()

    def test_changed_team_or_button_fails_final_recheck(self):
        stable = ((350, 750), [])
        for changed in [((350, 750), ["主召"]), ((351, 750), [])]:
            self.verify.side_effect = [stable, stable, changed]
            with self.assertRaises(Unsafe):
                self.run_confirm()
            self.tab.tab.send.assert_not_called()

    def test_wrong_ok_dialog_or_ep_request_stops(self):
        for wrong in [
            panel(ok=[350, 460]),
            panel(text="Not enough EP"),
            panel(url=BATTLE),
            panel(text="Access Verification"),
            panel(text="Log In"),
        ]:
            self.tab.tab.evaluate.return_value = wrong
            with self.assertRaises(Unsafe):
                self.run_confirm()
            self.tab.tab.send.assert_not_called()

    def test_already_pending_never_reconfirms(self):
        self.tab.pending_entry = True
        self.assertEqual(self.tab.read(), "Loading")
        with self.assertRaises(Unsafe):
            self.run_confirm()
        self.tab.tab.send.assert_not_called()

    def test_do_not_use_finder_click_on_supporter_route(self):
        self.tab.tab.evaluate.return_value = panel(text="Backup Requests Finder")
        with self.assertRaises(Unsafe):
            self.tab.click((300, 700), self.tab.frame())
        self.tab.tab.send.assert_not_called()

    @unittest.skipUnless(
        os.environ.get("SUPPORTER_IMAGE") and water.FILE.exists(),
        "private window sample",
    )
    def test_real_window_and_cropped_content_with_missing_button_text(self):
        with Image.open(os.environ["SUPPORTER_IMAGE"]) as source:
            window = source.convert("RGB")
        self.assertEqual(water.party(window), ((416, 842), []))
        for width in (1064, 1080):
            with self.subTest(width=width):
                from io import BytesIO

                content = window.crop((0, 87, width, 1236))
                buffer = BytesIO()
                content.save(buffer, format="PNG")
                page = stub_page()
                page.tab.evaluate.return_value = panel(
                    width=width, height=1149, ok=[416, 755]
                )
                page.tab.send.return_value = {
                    "data": base64.b64encode(buffer.getvalue()).decode()
                }
                confirm_entry(
                    page,
                    water.party,
                    self.emit,
                    lambda page=page: page.sleep.call_count * 0.3,
                    "水大巴核对通过",
                )
                actions = [
                    c.args[1]
                    for c in page.tab.send.call_args_list
                    if c.args[0] == "Input.dispatchMouseEvent"
                ]
                self.assertEqual(
                    [(a["type"], a["x"], a["y"]) for a in actions],
                    [("mousePressed", 416, 755), ("mouseReleased", 416, 755)],
                )
                self.assertTrue(page.pending_entry)
