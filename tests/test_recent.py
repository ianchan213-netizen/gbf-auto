"""In-process Recent tab and timer simulations. All CDP input is mocked."""

import os
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from test_cdp_desk import listing, stub_page
from test_current_panel import screen

from cdp_engine import limits, panel, recent, session
from cdp_engine.page import Page
from raid_session import BreakClock, Resting
from raid_vision import Unsafe, VerificationRequired


def card(i, joined=True):
    return {
        "name": "Seofon (Impossible)",
        "key": str(i),
        "rect": [18, 401 + 129 * i, 441, 108],
        "joined": joined,
    }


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


def actions(page):
    return [
        "reload" if c.args[0] == "Page.reload" else c.args[1]["x"]
        for c in page.tab.send.call_args_list
        if c.args[1].get("type") != "mouseReleased"
    ]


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

    def test_after_30_seconds_already_on_finder_reopen_recent_before_counting(self):
        for epoch in (1, 2):
            page = stub_page()
            page.tab.evaluate.side_effect = (
                [view(3)] * 2
                + [finder(epoch)] * 4
                + [view(1, epoch)] * 4
                + [finder(epoch)] * 2
            )
            emit = Mock()
            recent.wait_for_space(page, emit)
            self.assertIn("Joined 1/3", emit.call_args.args[0])
            self.assertEqual(actions(page), [120, 360])

    def test_changed_recent_after_wait_is_counted_without_another_reload(self):
        page = stub_page()
        page.tab.evaluate.side_effect = [view(3)] * 2 + [view(2)] * 4 + [finder()] * 2
        emit = Mock()
        recent.wait_for_space(page, emit)
        self.assertIn("Joined 2/3", emit.call_args.args[0])
        self.assertEqual(actions(page), [360])

    def test_slow_reload_finder_still_three_then_one_rechecks_before_release(self):
        page = stub_page()
        page.tab.evaluate.side_effect = (
            [view(3)] * 5
            + [finder(2) | {"busy": True}] * 35
            + [finder(2)] * 4
            + [view(3, 2)] * 2
            + [view(1, 2)] * 4
            + [finder(2)] * 2
        )
        emit = Mock()
        recent.wait_for_space(page, emit)
        self.assertEqual(actions(page), ["reload", 120, 360])
        self.assertEqual(sum(c.args == (30,) for c in page.sleep.call_args_list), 2)
        self.assertIn("Joined 1/3", emit.call_args.args[0])
        self.assertTrue(any("加载标记" in c.args[0] for c in emit.call_args_list))

    def test_missed_tab_click_reacquires_new_position_once(self):
        page = stub_page()
        moved = finder(2) | {"recentTab": [134, 220]}
        page.tab.evaluate.side_effect = (
            [view(3)] * 5
            + [finder(2)] * 4
            + [moved] * 32
            + [view(2, 2)] * 4
            + [finder(2)] * 2
        )
        recent.wait_for_space(page, Mock())
        self.assertEqual(actions(page), ["reload", 120, 134, 360])

    def test_still_finder_never_assumes_zero_or_repeatedly_clicks(self):
        page = stub_page()
        page.tab.evaluate.return_value = finder()
        with self.assertRaisesRegex(Unsafe, "当前仍在 Finder"):
            recent.wait_for_space(page, Mock())
        self.assertEqual(actions(page), [120, 120])

    def test_old_document_cannot_release_wait_or_trigger_second_reload(self):
        page = stub_page()
        page.tab.evaluate.side_effect = [view(3)] * 5 + [finder()] * 90
        with self.assertRaisesRegex(Unsafe, "尚未读到刷新后的新页面"):
            recent.wait_for_space(page, Mock())
        self.assertEqual(actions(page), ["reload"])

    def test_verification_or_dialog_during_extended_wait_prevents_tab_retry(self):
        for invalid, error in [
            ({"verification": True}, VerificationRequired),
            (view(1, 2, dialog=True), Unsafe),
            (view(1, 2, done=True), Unsafe),
        ]:
            page = stub_page()
            page._capture = Mock(return_value=Image.new("RGB", (479, 1118)))
            page.tab.evaluate.side_effect = (
                [view(3)] * 5 + [view(2, 2, view=None)] * 32 + [invalid]
            )
            with self.assertRaises(error):
                recent.wait_for_space(page, Mock())
            self.assertEqual(actions(page), ["reload"])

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
        emit = Mock()

        def stop(delay):
            if delay == recent.POLL:
                page.stop.set()
            page.check()

        page.sleep.side_effect = stop
        with self.assertRaisesRegex(Unsafe, "用户已停止"):
            recent.wait_for_space(page, emit)
        self.assertIn("第 1 行未读清", emit.call_args.args[0])
        page.sleep.assert_any_call(30)
        page.tab.send.assert_not_called()

    def test_two_joined_and_one_unknown_wait_for_fresh_badges(self):
        page = stub_page()
        uncertain = view(3, recentRows=[card(0), card(1), card(2, False)])
        page.frame = Mock(return_value=Image.new("RGB", (479, 1118)))
        page.tab.evaluate.side_effect = (
            [uncertain] * 6 + [view(2, 2)] * 4 + [finder(2)] * 2
        )
        emit = Mock()
        recent.wait_for_space(page, emit)
        page.sleep.assert_any_call(30)
        self.assertIn("最多 3 场", emit.call_args_list[0].args[0])
        self.assertIn("Joined 2/3", emit.call_args.args[0])
        self.assertEqual(
            [c.args[0] for c in page.tab.send.call_args_list],
            ["Page.reload", "Input.dispatchMouseEvent", "Input.dispatchMouseEvent"],
        )

    def test_one_joined_and_one_unknown_can_return_without_calling_it_empty(self):
        page = stub_page()
        uncertain = view(2, recentRows=[card(0), card(1, False)])
        page.frame = Mock(return_value=Image.new("RGB", (479, 1118)))
        page.tab.evaluate.side_effect = [uncertain] * 5 + [finder()] * 2
        emit = Mock()
        recent.wait_for_space(page, emit)
        self.assertIn("最多 2 场", emit.call_args.args[0])
        self.assertEqual(page.tab.send.call_count, 2)
        self.assertEqual(page.tab.send.call_args.args[1]["x"], 360)

    def test_scroll_back_before_finder_after_last_badge(self):
        first = view(2, more=True, recentRows=[card(0), card(1, False)])
        bottom = view(2, scroll=850, finderTab=None, recentRows=first["recentRows"])
        page = stub_page()
        page.frame = Mock()
        page.tab.evaluate.side_effect = (
            [first] * 5 + [bottom] * 5 + [first] * 4 + [finder()] * 2
        )
        with patch.object(recent, "badge", side_effect=[None, False]):
            recent.wait_for_space(page, Mock())
        requests = [
            c.args[0].rsplit(")(", 1)[-1] for c in page.tab.evaluate.call_args_list
        ]
        self.assertLess(requests.index('"recentMore")'), requests.index('"recentTop")'))
        self.assertEqual(page.tab.send.call_count, 2)
        self.assertEqual(page.tab.send.call_args.args[1]["x"], 360)

    def test_uniform_dark_or_flat_red_stripe_is_not_ep(self):
        for colour in ((62, 61, 61), (180, 49, 35)):
            im = Image.new("RGB", (478, 1143), colour)
            self.assertIsNone(
                recent.badge(im, (19, 227, 441, 108), (212, 1104), im.size)
            )

    @unittest.skipUnless(os.environ.get("MIXED_RECENT_IMAGE"), "private mixed EP image")
    def test_mixed_ep_crew_friend_chat_and_one_joined(self):
        with Image.open(os.environ["MIXED_RECENT_IMAGE"]) as src:
            original = src.convert("RGB")
        for scale in (0.65, 0.8, 1, 1.25, 1.5, 2):
            im = original.resize(tuple(round(v * scale) for v in original.size))
            for x, y, w, h in [
                (19, 227, 441, 108),
                (15, 224, 449, 112),
                (0, 219, 478, 129),
                (19, 227, 417, 108),
                (19, 227, 429, 108),
            ]:
                rows = [
                    card(i, False) | {"rect": [x, y + i * 129, w, h]} for i in range(7)
                ]
                s = view(
                    7, recentRows=rows, width=478, height=1143, viewport=[212, 1104]
                )
                self.assertEqual(
                    [
                        recent.badge(im, r["rect"], s["viewport"], original.size)
                        for r in rows
                    ],
                    [False, False, False, True, False, False, False],
                )
                page = stub_page()
                page.frame = Mock(return_value=im)
                page.tab.evaluate.side_effect = [s] * 5 + [finder()] * 2
                emit = Mock()
                recent.wait_for_space(page, emit)
                self.assertIn("Joined 1/3", emit.call_args.args[0])
                self.assertEqual(page.tab.send.call_count, 2)
                self.assertEqual(page.tab.send.call_args.args[1]["x"], 360)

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
                    card(i, False) | {"rect": [x, y + i * 129, w, h]} for i in range(5)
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
