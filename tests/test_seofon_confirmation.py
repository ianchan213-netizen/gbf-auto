"""English Seofon confirmation with no live browser or account."""

import base64
import os
import threading
import unittest
from io import BytesIO
from unittest.mock import Mock, patch

from PIL import Image, ImageEnhance
from refresh_fixture import disabled_refresh
from test_cdp_desk import JP, listing, row, state, stub_page
from test_supporter import URL, panel

from cdp_engine import finder, session, siete
from cdp_engine.entry import confirm_entry, inspect_entry
from raid_desk import inspect_image
from raid_vision import (
    CANCEL,
    OK,
    PartyNotReady,
    Unsafe,
    VerificationRequired,
    decode,
    party_check,
    references,
)

SEOFON = URL.replace("/301061/", "/305411/")
COST = "Drop Items\nEP: 2 >> 0\nElixir uses allowed: 1"


def current_party(image):
    return party_check(image, False)


def entry(**changes):
    return (
        panel(
            url=SEOFON,
            text=COST,
            width=600,
            height=920,
            cancel=[181, 753],
            ok=[416, 753],
        )
        | changes
    )


def example(*, frame=False, dy=0, missing=None):
    """Build button samples from the public low-resolution colour references."""
    im = Image.new("RGB", (600, 920))
    if frame:
        im.paste("#33ddff", (90, 190, 516, 196))
        im.paste("#222222", (90, 191, 516, 192))
        im.paste("#33ddff", (90, 404, 516, 407))
    ref = references()
    for name, (l, t, r, b) in (("ok", OK), ("cancel", CANCEL)):
        if name != missing:
            button = Image.fromarray(decode(ref[name]).astype("uint8"))
            im.paste(
                button.resize((r - l, b - t), Image.Resampling.NEAREST),
                (l + 70, t + 190 + dy),
            )
    return im


def png_reply(image):
    data = BytesIO()
    image.save(data, format="PNG")
    return {"data": base64.b64encode(data.getvalue()).decode()}


def inputs(tab):
    return [
        (a["type"], a["x"], a["y"])
        for method, a in (call.args for call in tab.send.call_args_list)
        if method == "Input.dispatchMouseEvent"
    ]


class SeofonTests(unittest.TestCase):
    def setUp(self):
        self.page = stub_page(siete=True)
        self.page.tab.evaluate.return_value = entry()
        self.page._capture = Mock(return_value=example())
        self.emit = Mock()

    def run_entry(self, tick=0.3):
        confirm_entry(
            self.page,
            current_party,
            self.emit,
            lambda: self.page.sleep.call_count * tick,
            "七剑",
            seofon=True,
        )

    def test_split_edge_and_shifted_button_row(self):
        for dy in (-16, 0, 4, 16):
            image = example(frame=True, dy=dy)
            self.assertEqual(current_party(image), ((415, 755 + dy), []))
        with self.assertRaises(PartyNotReady):
            current_party(example(frame=True, dy=34))

    def test_missing_one_button_or_different_rows(self):
        for name in ("ok", "cancel"):
            with self.assertRaises(PartyNotReady):
                current_party(example(frame=True, missing=name))
        different = example(frame=True, missing="ok")
        different.paste(example(dy=12).crop((310, 732, 530, 797)), (310, 732))
        with self.assertRaises(PartyNotReady):
            current_party(different)

    def test_paired_controls_verified_twice_then_rechecked(self):
        self.run_entry()
        self.assertTrue(self.page.pending_entry)
        self.assertEqual(self.page._capture.call_count, 3)
        self.assertEqual(
            inputs(self.page.tab),
            [("mousePressed", 416, 753), ("mouseReleased", 416, 753)],
        )
        self.assertIn("网页上的 EP", str(self.emit.call_args_list))

    def test_css_and_image_coordinates_are_distinct(self):
        self.page._capture.return_value = example().resize((900, 1380))
        self.run_entry()
        self.assertEqual(inputs(self.page.tab)[0], ("mousePressed", 416, 753))

    def test_no_paired_fallback_outside_verified_seofon(self):
        for change in [
            dict(url=URL),
            dict(url=SEOFON + "1", text="Cancel OK"),
            dict(text="EP: 2"),
            dict(url=SEOFON.replace("305411", "3054110")),
            dict(ok=None),
            dict(cancel=None),
            dict(dialog=True),
            dict(controlsBlocked=True),
            dict(cancel=[181, 301]),
            dict(ok=[755, 753]),
            dict(ok=[181, 753]),
        ]:
            with self.subTest(change=change), self.assertRaises(PartyNotReady):
                inspect_entry(entry(**change), example(), current_party, seofon=True)
        with self.assertRaises(PartyNotReady):
            inspect_entry(entry(), example(), current_party)
        for image in [
            example(missing="cancel"),
            example(missing="ok"),
            Image.new("RGB", (600, 920)),
        ]:
            with self.assertRaises(PartyNotReady):
                inspect_entry(entry(), image, current_party, seofon=True)

    def test_controls_change_immediately_before_click(self):
        for changed in (
            entry(cancel=None),
            entry(ok=[416, 540]),
            entry(controlsBlocked=True),
            entry(text="Drop Items"),
            entry(dialog=True),
            entry(url=URL),
        ):
            self.page.tab.evaluate.side_effect = [entry()] * 5 + [changed]
            with self.assertRaises(Unsafe):
                self.run_entry()
            self.page.tab.send.assert_not_called()

    def test_verification_before_dispatch_cancels(self):
        self.page.tab.evaluate.side_effect = [entry()] * 5 + [{"verification": True}]
        with self.assertRaises(VerificationRequired):
            self.run_entry()
        self.page.tab.send.assert_not_called()

    def test_missing_last_button_never_clicks(self):
        self.page._capture.side_effect = [
            example(),
            example(),
            example(missing="cancel"),
        ]
        with self.assertRaises(Unsafe):
            self.run_entry()
        self.page.tab.send.assert_not_called()

    def test_arrival_gets_full_confirmation_time(self):
        self.page.tab.evaluate.side_effect = [
            listing(text="Backup Requests Finder")
        ] * 3 + [entry()] * 7
        self.run_entry(tick=4)
        self.assertTrue(self.page.pending_entry)

    def test_timeout_reports_reason_not_generic_message(self):
        self.page._capture.return_value = example(frame=True).crop((0, 0, 600, 680))
        self.page.tab.evaluate.return_value = entry(ok=None, height=680)
        with self.assertRaisesRegex(Unsafe, "增大窗口高度"):
            self.run_entry(tick=5)
        self.assertIn("600×680", str(self.emit.call_args_list))
        self.page.tab.send.assert_not_called()

    @patch("cdp_engine.browser.connect")
    def test_live_preview_never_dispatches_input(self, connect):
        tab = connect.return_value
        tab.closed = False
        tab.evaluate.return_value = entry()
        tab.send.return_value = png_reply(example())
        session.work("preview", JP, self.emit, threading.Event(), Mock(), Mock())
        self.assertIn("核对通过", str(self.emit.call_args_list))
        self.assertEqual(
            [c.args[0] for c in tab.send.call_args_list], ["Page.captureScreenshot"]
        )


@unittest.skipUnless(os.environ.get("SEOFON_IMAGE"), "private English Seofon window")
class WindowReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Image.open(os.environ["SEOFON_IMAGE"]) as src:
            cls.window = src.convert("RGB")
        cls.content = cls.window.crop((0, 87, 1064, cls.window.height))

    def test_desktop_and_cdp_with_interrupted_edge_and_offsets(self):
        self.assertIn("核对通过", inspect_image(self.window, JP.game)[0])
        for k in (0.8, 1, 1.25, 1.5):
            im = self.content.resize(tuple(round(k * x) for x in self.content.size))
            (x, y), errors = current_party(im)
            self.assertFalse(errors)
            self.assertAlmostEqual(x / k, 416, delta=4)
            self.assertAlmostEqual(y / k, 755, delta=4)
        for im in [
            ImageEnhance.Brightness(self.content).enhance(1.05),
            ImageEnhance.Contrast(self.content).enhance(1.06),
        ]:
            self.assertEqual(current_party(im)[1], [])

    def test_no_frame_still_requires_real_button_images(self):
        im = self.content.copy()
        im.paste((0, 0, 0), (0, 188, 540, 199))
        with self.assertRaises(PartyNotReady):
            current_party(im)
        state = entry(
            width=im.width, height=im.height, cancel=[182, 755], ok=[416, 755]
        )
        result, _, controls = inspect_entry(state, im, current_party, seofon=True)
        self.assertEqual(result, ((416, 755), []))
        self.assertIsNotNone(controls)

    @patch("cdp_engine.battle.BattleRefresh", new=disabled_refresh)
    def test_fifth_of_six_at_95_percent_through_full_once(self):
        page = stub_page(siete=True)
        card = row(name=finder.SEOFON, capacity=6, count=5, hp=95, i=3)
        before = listing(text="Backup Requests Finder " + finder.SEOFON, cards=[card])
        window = entry(
            width=self.content.width,
            height=self.content.height,
            cancel=[182, 755],
            ok=[416, 755],
        )
        page.tab.evaluate.side_effect = (
            [before] * 8 + [window] * 7 + [state(), state(), state(), state(turn=2)]
        )
        page.tab.send.return_value = png_reply(self.content)
        self.assertTrue(siete.Siete(page, JP, Mock()).one())
        actions = inputs(page.tab)
        self.assertEqual([x[0] for x in actions], ["mousePressed", "mouseReleased"] * 4)
        self.assertEqual(actions[2][1:], tuple(card["point"]))
        self.assertAlmostEqual(actions[4][1], 416, delta=3)
        self.assertAlmostEqual(actions[4][2], 755, delta=3)
        self.assertEqual(actions[6][1:], tuple(state()["full"]))
        self.assertFalse(page.pending_entry)
