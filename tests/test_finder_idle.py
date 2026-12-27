"""Exercise normal Finder misses separately from genuine stalled pages."""

import unittest
from unittest.mock import Mock, patch

from test_cdp_desk import stub_page
from test_current_panel import screen

from cdp_engine import finder, panel, session, siete
from raid_session import Stalled
from raid_vision import Unsafe, VerificationRequired


def low(**overrides):
    s = screen(finder.SEOFON, 6)
    s["cards"][0].update(count=2, hp=45)
    return s | overrides


class IdleFinderTests(unittest.TestCase):
    def test_cross_page_misses_for_100_refreshes_then_valid_room(self):
        page = Mock(pending_entry=False)
        scroll = 0
        refreshes = 0

        def read(request="state", **kwargs):
            nonlocal scroll
            if request == "top":
                scroll = 0
            elif request == "next":
                scroll = 560
            s = low(
                scroll=scroll, more=not scroll, refresh=None if scroll else [420, 292]
            )
            card = s["cards"][0]
            card.update(key=f"r{refreshes}-{scroll}")
            if scroll:
                card.update(count=6, hp=100)
                if refreshes == 101:
                    card.update(count=1, hp=97)
            return s

        def press(s, field):
            nonlocal refreshes
            self.assertEqual(field, "refresh")
            self.assertEqual(scroll, 0)
            self.assertIsNotNone(s["refresh"])
            refreshes += 1
            self.assertLessEqual(refreshes, 101)

        page.state.side_effect = read
        page.press.side_effect = press
        page.sleep.side_effect = lambda seconds: self.assertLess(
            page.sleep.call_count, 1200
        )
        cfg = session.Config(panel.Current(), maximum=1)
        ctrl = session.Controller(page, cfg, Mock())
        ctrl.recovered = True
        with patch.object(siete.CurrentFinder, "enter", return_value=True) as enter:
            ctrl.run()
        self.assertEqual((refreshes, ctrl.count), (101, 1))
        self.assertEqual(sum(c.args == (6,) for c in page.sleep.call_args_list), 100)
        enter.assert_called_once()
        page.select_row.assert_called_once()
        self.assertEqual(page.select_row.call_args.args[0]["key"], "r101-560")
        page.reload.assert_not_called()
        page.navigate.assert_not_called()

    def test_only_readable_rejected_cards_are_a_confirmed_miss(self):
        s = low()
        t = panel.Target.read(s)
        for count, hp, miss in [
            (1, 49, True),
            (2, 50, False),
            (3, 69, True),
            (4, 70, False),
            (5, 89, True),
            (5, 90, False),
            (6, 100, True),
            (2, None, False),
            (None, 5, False),
        ]:
            s["cards"][0].update(count=count, hp=hp)
            self.assertEqual(t.only_filtered(s, True), miss)
        self.assertFalse(t.only_filtered(low(), False))
        self.assertFalse(t.only_filtered(low(cards=[]), True))
        self.assertFalse(t.only_filtered(low(done=True), True))

    def test_no_refresh_and_low_hp_can_keep_trying(self):
        page = Mock(pending_entry=False)
        page.state.return_value = low(refresh=None)
        t = panel.Target.read(low())
        for _ in range(8):
            self.assertFalse(
                panel.search(page, t, panel.Current(), Mock(), lambda s: False)
            )
        self.assertEqual(sum(c.args[0] for c in page.sleep.call_args_list), 48)
        page.press.assert_not_called()
        page.reload.assert_not_called()
        page.select_row.assert_not_called()

    def test_temporary_missing_button_is_reacquired_with_fresh_position(self):
        p = Mock()
        s = low(refresh=None)
        fresh = low(refresh=[385, 200])
        p.state.side_effect = [s, s, fresh] + [fresh] * 15
        self.assertFalse(
            panel.search(
                p, panel.Target.read(s), panel.Current(), Mock(), lambda s: False
            )
        )
        p.press.assert_called_once_with(fresh, "refresh")
        p.reload.assert_not_called()

    def test_actual_unreadable_list_is_not_classified_as_a_miss(self):
        for stale in (
            low(refresh=None, cards=[]),
            screen(finder.SEOFON, 6, refresh=None),
        ):
            page = Mock()
            page.state.return_value = stale
            with self.assertRaisesRegex(Stalled, "持续不可用"):
                panel.search(
                    page,
                    panel.Target.read(stale),
                    panel.Current(),
                    Mock(),
                    lambda s: False,
                )
            page.press.assert_not_called()

    def test_switch_and_verification_interrupt_wait(self):
        for invalid, error in [
            (low(slot=2), Unsafe),
            ({"verification": True}, VerificationRequired),
        ]:
            page = stub_page()
            page.tab.evaluate.side_effect = [low(refresh=None), invalid]
            with self.assertRaises(error):
                panel.search(
                    page,
                    panel.Target.read(low()),
                    panel.Current(),
                    Mock(),
                    lambda s: False,
                )
            page.tab.send.assert_not_called()

    def test_f8_interrupts_six_second_wait(self):
        page = stub_page()
        page.tab.evaluate.return_value = low()

        def stop(seconds):
            if seconds == 6:
                page.stop.set()
            page.check()

        page.sleep.side_effect = stop
        with self.assertRaisesRegex(Unsafe, "用户已停止"):
            finder.select(page, Mock(), pbhl=False, panel=panel.Target.read(low()))
        page.tab.send.assert_not_called()

    def test_button_disappears_during_final_guard_no_stale_click(self):
        page = stub_page()
        page.tab.evaluate.side_effect = [low(), low()] + [low(refresh=None)] * 6
        self.assertFalse(
            panel.search(
                page, panel.Target.read(low()), panel.Current(), Mock(), lambda s: False
            )
        )
        page.tab.send.assert_not_called()

    def test_late_hp_drop_discards_candidate_without_f5(self):
        page = stub_page()
        good = screen(finder.SEOFON, 6)
        page.tab.evaluate.side_effect = [low()]
        self.assertFalse(
            finder.choose(
                page, good["cards"][0], False, Mock(), True, panel.Target.read(good)
            )
        )
        page.tab.send.assert_not_called()
        page.sleep.assert_called_once_with(6)

    def test_recovery_clears_on_readable_miss_without_counting_a_join(self):
        page = Mock(pending_entry=False)
        page.state.return_value = low()
        ctrl = session.Controller(page, session.Config(panel.Current()), Mock())
        ctrl.recovered = True
        with (
            patch.object(
                siete.CurrentFinder, "one", side_effect=[False, VerificationRequired()]
            ),
            self.assertRaises(VerificationRequired),
        ):
            ctrl.run()
        self.assertFalse(ctrl.recovered)
        self.assertEqual(ctrl.count, 0)
        page.reload.assert_not_called()

    def test_second_real_fault_stops_with_cause(self):
        page = Mock(pending_entry=False)
        page.state.return_value = low()
        ctrl = session.Controller(page, session.Config(panel.Current()), Mock())
        ctrl.recovered = True
        with (
            patch.object(siete.CurrentFinder, "one", side_effect=Stalled("网络故障")),
            self.assertRaisesRegex(Unsafe, "网络故障"),
        ):
            ctrl.run()
        page.reload.assert_not_called()
