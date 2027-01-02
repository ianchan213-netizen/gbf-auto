"""Offline cross-panel scenarios. Never open a browser or connect to the game."""

import threading
import unittest
from refresh_fixture import disabled_refresh
from unittest.mock import patch as refresh_patch
from unittest.mock import Mock, call, patch

from test_cdp_desk import PARTY, listing, row, state, stub_page

from cdp_engine import finder, panel, session, siete
from cdp_engine.page import TargetChanged
from raid_vision import Unsafe, VerificationRequired


def screen(
    name="Other raid (Impossible)", capacity=18, *, english=True, key="first", **kw
):
    card = row(name=name, capacity=capacity, key=key)
    text = "Backup Requests Finder" if english else "救援依頼一覧 新着マルチ 救援検索"
    return (
        listing(
            text=text,
            targets=[name],
            capacities=[capacity],
            panelVisible=True,
            slot=3,
            cards=[card],
        )
        | kw
    )


@refresh_patch("cdp_engine.battle.BattleRefresh", new=disabled_refresh)
class CurrentPanelTests(unittest.TestCase):
    def test_auto_discovers_name_and_capacity_without_preset_numbers(self):
        for name, cap, english in [
            (finder.PBHL, 30, True),
            (finder.SEOFON, 6, True),
            (finder.SIETE, 6, False),
            ("別のボスHL", 18, False),
            ("Another raid", 12, True),
        ]:
            with self.subTest(name=name):
                original = screen(name, cap, english=english, slot=None)
                target = panel.Target.read(original)
                self.assertEqual(
                    (target.name, target.capacity, target.english), (name, cap, english)
                )
                self.assertTrue(target.eligible(original["cards"][0], True))
                self.assertEqual(
                    target.use_water(panel.Current(water=True)), name == finder.PBHL
                )

    def test_wrong_page_mixed_results_or_changed_slot_stops(self):
        target = panel.Target.read(screen())
        for bad in [
            screen(url=PARTY),
            screen(text="Backup Requests Recent"),
            screen(panelVisible=False),
            screen(slot=-1),
            screen(slot=1),
            screen(slot=None),
            screen("Other room"),
            screen(capacities=[6, 18]),
            screen(targets=["A", "B"]),
            screen(finder.PBHL, 6),
            screen(capacity=0),
            screen(dialog=True),
        ]:
            with self.subTest(bad=bad), self.assertRaises(Unsafe):
                target.require(bad)

    def test_recheck_prevents_stale_entries_and_accepts_updated_valid_point(self):
        before = screen()
        target = panel.Target.read(before)
        old = before["cards"][0]
        for changed in [
            dict(count=2),
            dict(hp=5),
            dict(capacity=6),
            dict(key="other"),
            dict(i=1),
        ]:
            with self.subTest(changed=changed), self.assertRaises(TargetChanged):
                target.recheck(old, screen(cards=[old | changed]), True)
        page = stub_page()
        page.tab.evaluate.return_value = screen(cards=[old | {"point": [210, 301]}])
        page.select_row(old, panel=target)
        self.assertEqual(
            [c.args[1]["x"] for c in page.tab.send.call_args_list], [210, 210]
        )

    def test_last_guard_rechecks_panel_and_row_before_mouse_down(self):
        initial = screen()
        old = initial["cards"][0]
        for other in [
            screen(slot=2),
            screen(cards=[old | dict(key="new")]),
            screen(cards=[old | dict(hp=8)]),
        ]:
            page = stub_page()
            page.tab.evaluate.side_effect = [initial, other]
            with self.assertRaises(Unsafe):
                page.select_row(old, panel=panel.Target.read(initial))
            page.tab.send.assert_not_called()

    def test_no_refresh_or_click_after_switch(self):
        page = stub_page()
        before = screen()
        page.tab.evaluate.return_value = screen(slot=4)
        with self.assertRaises(Unsafe):
            page.press(before, "refresh")
        with self.assertRaises(Unsafe):
            page.select_row(before["cards"][0], panel=panel.Target.read(before))
        page.tab.send.assert_not_called()

    def test_timer_or_hp_change_alone_cannot_trigger_selection(self):
        page = Mock()
        first = screen()
        stale = screen(cards=[first["cards"][0] | dict(hp=52, time="00:12:23")])
        page.state.side_effect = [first] + [stale] * 15
        self.assertFalse(
            panel.search(
                page, panel.Target.read(first), panel.Current(), Mock(), lambda _: False
            )
        )
        page.select_row.assert_not_called()
        page.press.assert_called_once_with(first, "refresh")

    def test_first_mode_skips_full_bad_keys_and_selects_first_without_hp_filter(self):
        first = screen()
        card = first["cards"][0]
        chosen = card | dict(i=2, key="low", count=5, hp=8)
        after = screen(
            cards=[
                card | dict(count=18),
                card | dict(i=1, key=""),
                chosen,
                card | dict(i=3, key="higher"),
            ]
        )
        target = panel.Target.read(first)
        for at_top in (True, False):
            with self.subTest(at_top=at_top):
                page = Mock()
                fresh = after | {"atListTop": at_top}
                top_reset = [] if at_top else [call("top"), call("panel")]
                page.state.side_effect = [first, fresh] if at_top else [first, fresh, {}, after]
                self.assertTrue(
                    panel.search(
                        page, target, panel.Current(tiered=False), Mock(), lambda _: False
                    )
                )
                self.assertEqual(page.state.call_args_list, [call("panel"), call("panel"), *top_reset])
                self.assertEqual(page.sleep.call_args_list, [call(.4)] if at_top else [call(.4), call(.3)])
                page.select_row.assert_called_once_with(chosen, panel=target, tiered=False)

    def test_prioritizes_across_pages_and_never_selects_another_boss(self):
        first = screen()
        target = panel.Target.read(first)
        old = first["cards"][0]
        first["cards"] = [old | dict(count=2, hp=55)]
        first["more"] = True
        for another in (False, True):
            next_page = (
                screen("A changed raid", key="new") if another else screen(key="new")
            )
            page = Mock()

            def probe(req):
                if req == "panel":
                    return next(page_lists)
                return {}

            page_lists = iter([first, next_page])
            page.state.side_effect = probe
            if another:
                with self.assertRaises(Unsafe):
                    finder.select(page, Mock(), pbhl=False, panel=target)
                page.select_row.assert_not_called()
            else:
                self.assertTrue(finder.select(page, Mock(), pbhl=False, panel=target))
                page.select_row.assert_called_once_with(
                    next_page["cards"][0], panel=target, tiered=True
                )

    @patch("cdp_engine.session.browser.connect")
    def test_preview_reads_current_target_without_refresh_or_click(self, connect):
        tab = Mock(closed=False)
        tab.evaluate.return_value = screen()
        connect.return_value = tab
        emit = Mock()
        session.work(
            "preview",
            session.Config(panel.Current()),
            emit,
            threading.Event(),
            Mock(),
            Mock(),
        )
        self.assertIn("Other raid", emit.call_args.args[0])
        tab.send.assert_not_called()
        tab.close.assert_called_once()

    @patch("cdp_engine.siete.water.reference")
    @patch("cdp_engine.siete.water_turn")
    @patch("cdp_engine.siete.confirm_entry")
    def test_controller_routes_only_known_water_and_seofon(
        self, confirm, water_turn, reference
    ):
        for name, cap in ((finder.PBHL, 30), (finder.SEOFON, 6), ("Another raid", 18)):
            with self.subTest(name=name):
                confirm.reset_mock()
                water_turn.reset_mock()
                reference.reset_mock()
                before = screen(name, cap)
                after = screen(name, cap, key="new")
                page = Mock()
                page.state.side_effect = [
                    before,
                    before,
                    before,
                    after,
                    after,
                    after,
                    state(),
                    state(turn=2),
                ]
                ctrl = session.Controller(
                    page, session.Config(panel.Current(water=True), maximum=1), Mock()
                )
                ctrl.run()
                self.assertEqual(ctrl.count, 1)
                self.assertEqual(confirm.call_count, 1)
                self.assertEqual(water_turn.called, name == finder.PBHL)
                self.assertEqual(reference.called, name == finder.PBHL)
                self.assertEqual(
                    confirm.call_args.kwargs.get("seofon", False), name == finder.SEOFON
                )
                self.assertEqual(page.press.call_args_list[0], call(before, "refresh"))
                if name != finder.PBHL:
                    self.assertEqual(
                        page.press.call_args_list[-1], call(state(), "full")
                    )
                page.navigate.assert_not_called()

    def test_japanese_dynamic_uses_one_confirm_then_full(self):
        original = screen("別のボスHL", 18, english=False)
        fresh = screen("別のボスHL", 18, english=False, key="two")
        party = state(url=PARTY, text="サポーター", ok=[100, 300])
        page = Mock()
        page.state.side_effect = [
            original,
            original,
            fresh,
            fresh,
            fresh,
            party,
            state(),
            state(turn=2),
        ]
        script = siete.CurrentFinder(page, session.Config(panel.Current()), Mock())
        self.assertTrue(script.one())
        self.assertEqual(
            page.press.call_args_list,
            [call(original, "refresh"), call(party, "ok"), call(state(), "full")],
        )

    def test_access_check_before_selection_never_refreshes_or_retries(self):
        page = stub_page(siete=True)
        page.tab.evaluate.side_effect = [
            screen(),
            screen(),
            screen(),
            {"verification": True},
        ]
        with self.assertRaises(VerificationRequired):
            session.Controller(page, session.Config(panel.Current()), Mock()).run()
        page.tab.send.assert_not_called()

    def test_current_panel_duration_bounds(self):
        for bad in [(0, 10), (60, 20), (99, 3601)]:
            with self.assertRaises(ValueError):
                panel.Current(max3_rest=bad)
