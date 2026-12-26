"""In-process Recent tab and timer simulations. All CDP input is mocked."""

import os
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from test_cdp_desk import listing, stub_page
from test_current_panel import screen

from cdp_engine import recent, limits, panel, session
from cdp_engine.page import Page
from raid_session import BreakClock, Resting
from raid_vision import Unsafe, VerificationRequired


def card(i, joined=True):
    return dict(
        name="Seofon (Impossible)",
        key=str(i),
        rect=[18, 401 + 129 * i, 441, 108],
        joined=joined,
    )


def view(n, epoch=1, **kw):
    return (
        listing(
            text="Backup Requests Recent Finder Raids Event",
            view="recent",
            recentTab=[120, 220],
            finderTab=[360, 220],
            recentRows=[card(i) for i in range(n)],
            scroll=0,
            emptyList=n == 0,
            viewport=[385, 1118],
            width=479,
            height=1118,
            epoch=epoch,
            busy=False,
            dialog=False,
        )
        | kw
    )


def finder(epoch=1):
    return view(0, epoch, view="finder", emptyList=False)


class RecentTests(unittest.TestCase):
    def test_popup_once_then_3_4_2_and_only_one_return_to_finder(self):
        page = stub_page()
        dialog = listing(
            text="You can only provide backup in up to three raid battles at once.",
            ok=[230, 620],
        )
        first = finder()
        full = view(3)
        more = view(4, epoch=2)
        free = view(2, epoch=3)
        page.tab.evaluate.side_effect = (
            [dialog] * 4
            + [first] * 5
            + [full] * 5
            + [more] * 5
            + [free] * 4
            + [finder(3)] * 2
        )
        emit = Mock()
        limits.handle_limit(page, (191, 191), emit)
        sent = page.tab.send.call_args_list
        self.assertEqual(
            [c.args[1]["x"] for c in sent if c.args[1].get("type") == "mousePressed"],
            [230, 120, 360],
        )
        self.assertEqual([c.args[0] for c in sent].count("Page.reload"), 2)
        self.assertEqual(
            [c.args[0] for c in page.sleep.call_args_list if c.args[0] >= 30],
            [191, 30, 30],
        )
        self.assertIn("Joined 2/3", emit.call_args.args[0])

    def test_full_reload_landing_on_finder_opens_recent_before_searching(self):
        page = stub_page()
        page.tab.evaluate.side_effect = (
            [view(3)] * 5 + [finder(2)] * 4 + [view(0, 2)] * 4 + [finder(2)] * 2
        )
        recent.wait_for_space(page, Mock())
        x = [
            c.args[1]["x"]
            for c in page.tab.send.call_args_list
            if c.args[1].get("type") == "mousePressed"
        ]
        self.assertEqual(x, [120, 360])

    def test_no_join_on_empty_unknown_or_loading(self):
        for s in [
            view(0, emptyList=False),
            view(0, busy=True),
            view(2, view=None),
            view(2, dialog=True),
            view(2, recentRows=[card(0) | {"name": ""}]),
        ]:
            page = stub_page()
            page.tab.evaluate.return_value = s
            page._capture = Mock(return_value=Image.new("RGB", (479, 1118)))
            with self.assertRaises(Unsafe):
                recent.wait_for_space(page, Mock())
            page.tab.send.assert_not_called()

    def test_ambiguous_badge_is_not_interpreted_as_zero(self):
        page = stub_page()
        page.frame = Mock(return_value=Image.new("RGB", (479, 1118)))
        page.tab.evaluate.return_value = view(1, recentRows=[card(0, False)])
        with self.assertRaisesRegex(Unsafe, "空位"):
            recent.wait_for_space(page, Mock())
        page.tab.send.assert_not_called()

    def test_same_raid_id_counted_once_different_ids_same_name_count_separately(self):
        state = view(3, recentRows=[card(1), card(1), card(2)])
        self.assertEqual(recent.count(Mock(), state)[0], 2)

    def test_stale_button_or_changed_count_never_dispatches(self):
        for latest in [view(2, finderTab=None), view(3), finder(), view(2, epoch=2)]:
            page = stub_page()
            page.tab.evaluate.return_value = latest
            with self.assertRaises(Unsafe):
                page.switch_assist(view(2), "finder")
            page.tab.send.assert_not_called()

    def test_verification_during_30_second_poll_wins(self):
        page = stub_page()
        page.tab.evaluate.side_effect = [view(3)] * 2 + [{"verification": True}]
        with self.assertRaises(VerificationRequired):
            recent.wait_for_space(page, Mock())
        page.sleep.assert_any_call(30)
        page.tab.send.assert_not_called()

    def test_f8_during_poll(self):
        page = stub_page()
        page.tab.evaluate.return_value = view(3)

        def wait(delay):
            if delay == 30:
                page.stop.set()
            page.check()

        page.sleep.side_effect = wait
        with self.assertRaises(Unsafe):
            recent.wait_for_space(page, Mock())
        page.tab.send.assert_not_called()

    def test_read_only_no_tab_click_or_scroll(self):
        page = stub_page(readonly=True)
        with self.assertRaises(Unsafe):
            page.switch_assist(view(1), "finder")
        with self.assertRaises(Unsafe):
            page.state("recentMore")
        page.tab.send.assert_not_called()

    def test_scroll_for_last_badge_and_never_count_a_row_twice(self):
        first = view(3, more=True, recentRows=[card(1), card(2), card(10, False)])
        last = view(
            3,
            scroll=1000,
            recentRows=[
                card(1),
                card(2),
                card(10, False) | {"rect": [18, 510, 441, 108]},
            ],
        )
        page = Mock()
        page.state.side_effect = [first, first, last, last, last]
        with patch.object(recent, "badge", side_effect=[None, True]):
            self.assertEqual(recent.count(page, first)[0], 3)
        page.state.assert_any_call("recentMore")

    @unittest.skipUnless(os.environ.get("RECENT_IMAGE"), "private Recent image")
    def test_real_joined_badges_versus_ep_with_arrow_and_duplicate_boss(self):
        with Image.open(os.environ["RECENT_IMAGE"]) as src:
            original = src.convert("RGB")
        for scale in (0.65, 0.8, 1, 1.25, 1.5, 2):
            im = original.resize(
                (round(original.width * scale), round(original.height * scale))
            )
            for x, y, w, h in [
                (18, 401, 441, 108),
                (15, 398, 449, 112),
                (0, 393, 479, 129),
            ]:
                rows = [
                    card(i, False) | dict(rect=[x, y + i * 129, w, h]) for i in range(5)
                ]
                s = view(5, recentRows=rows)
                self.assertEqual(
                    [
                        recent.badge(im, r["rect"], s["viewport"], original.size)
                        for r in rows
                    ],
                    [False, False, False, True, True],
                )
                page = Mock()
                page.frame.return_value = im
                page.state.return_value = s
                self.assertEqual(recent.count(page, s)[0], 2)


class ScheduledTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.clock = BreakClock(minutes=1, low=15, high=15, now=lambda: self.now)
        self.stop = Mock(spec=threading.Event)
        self.stop.is_set.return_value = False
        self.stop.wait.side_effect = self.wait_for_time
        self.page = Page(Mock(closed=False), self.stop, self.clock)
        self.page.break_notice = Mock()
        self.clock.start()
        self.now = 60

    def wait_for_time(self, delay):
        self.assertGreater(self.clock.left(), 0)
        self.now += self.clock.left()
        return False

    def test_same_task_rest_and_resume_once_without_input(self):
        self.page.check()
        self.assertIsNone(self.clock.until)
        self.page.scheduled_break()
        self.page.scheduled_break()
        self.assertEqual(self.now, 960)
        self.assertEqual(self.clock.elapsed(), 0)
        self.assertIsNone(self.clock.until)
        self.stop.wait.assert_called_once()
        self.page.tab.send.assert_not_called()
        self.page.tab.evaluate.assert_not_called()

    def test_manual_stop_or_disconnect_never_restart(self):
        self.stop.wait.side_effect = None
        self.stop.wait.return_value = True
        with self.assertRaises(Unsafe):
            self.page.scheduled_break()
        self.assertIsNone(self.clock.since)
        self.assertGreater(self.clock.left(), 0)
        self.page.tab.send.assert_not_called()

    def test_manual_rest_and_unchecked_setting_keep_manual_path(self):
        self.page.break_notice = None
        with self.assertRaises(Resting):
            self.page.check()
        self.page.break_notice = Mock()
        with self.assertRaises(Resting):
            self.page.check()

    def test_pending_entry_never_resumes(self):
        self.page.pending_entry = True
        with self.assertRaises(Unsafe):
            self.page.scheduled_break()
        self.stop.wait.assert_not_called()

    def test_controller_keeps_count_and_original_target(self):
        ctrl = session.Controller(
            self.page,
            session.Config(panel.Current(), maximum=2, auto_resume=True),
            Mock(),
        )
        ctrl.count = 1
        self.page.state = Mock(side_effect=[screen(), screen(), screen(slot=4)])
        with self.assertRaisesRegex(Unsafe, "切换"):
            ctrl.run()
        self.assertEqual(ctrl.count, 1)
        self.assertEqual(self.now, 960)
        self.page.tab.send.assert_not_called()
