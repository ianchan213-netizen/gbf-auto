"""Offline replays of the quest result transition and the next quest entry."""

import unittest
from unittest.mock import ANY, call, patch

import gbf_cdp as g
from cdp_engine import policy
from cdp_engine.page import validate

BASE = "https://game.granbluefantasy.jp/#"
RAID = BASE + "raid/987"
PENDING = BASE + "result/987"
EMPTY = BASE + "result/empty/987"
TARGET = BASE + "quest/supporter/123456/4"
ENGLISH = "There isn't any loot you can collect from this battle.\nQuests"
OK = {"x": 310, "y": 700, "epoch": 5}


class ResultSignals(unittest.TestCase):
    def test_no_loot_without_title_text(self):
        for url, text in ((EMPTY, ""), (PENDING, ENGLISH),
                          (PENDING, ENGLISH.replace("isn't any", "isn’t\nany").upper())):
            with self.subTest(url=url, text=text):
                self.assertTrue(policy.is_result(text, url))
                self.assertTrue(validate({"url": url, "text": text}, siete=True)["done"])

    def test_loading_and_unrelated_routes_are_not_empty_results(self):
        for url, text in ((PENDING, "Loading..."), (PENDING, "Quests"),
                          (RAID, ENGLISH), (BASE + "quest/assist", ENGLISH),
                          (BASE + "result/empty/987/extra", ""),
                          (BASE + "result/empty/invalid", "Quests")):
            with self.subTest(url=url, text=text):
                self.assertFalse(policy.is_result(text, url))


class CycleResultTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.enterContext(patch.object(g.time, "monotonic", lambda: self.now))
        self.enterContext(patch.object(g.time, "time", lambda: self.now))
        self.enterContext(patch.object(g, "sleep_i", self.sleep))
        self.enterContext(patch.object(g, "rnd", return_value=0.25))
        for name in ("log", "note", "check_stop", "cdp_call", "click_viewport",
                     "battle_state", "_battle_state_raw", "page_url", "read_text",
                     "retire_next_point", "_supporter_ok_point"):
            setattr(self, name, self.enterContext(patch.object(g, name)))
        self.enterContext(patch.object(g, "stop_requested", return_value=False))
        self.retire_next_point.return_value = {"x": 9, "y": 15}
        self.read_text.return_value = ENGLISH
        self.battle_state.return_value = {"url": EMPTY}
        self.page_url.return_value = EMPTY
        self._battle_state_raw.return_value = {"url": EMPTY}
        self._supporter_ok_point.return_value = OK

    def sleep(self, seconds):
        self.now += seconds

    def test_wait_through_intermediate_hash_after_next(self):
        def state():
            if not self.click_viewport.called:
                return {"url": RAID}
            return {"url": PENDING if self.now < 2 else EMPTY}

        self.battle_state.side_effect = state
        self.read_text.side_effect = lambda: "Loading..." if self.now < 2 else ENGLISH
        self.assertEqual(g._click_retire_next_and_wait_result(4), EMPTY)
        self.click_viewport.assert_called_once_with(9, 15, jit=0, label="retire Next", guard=ANY)
        guard = self.click_viewport.call_args.kwargs["guard"]
        self.assertFalse(guard(9, 15))  # already at the result
        self.page_url.return_value = RAID
        self.assertTrue(guard(9, 15))
        self.assertFalse(guard(10, 15))
        self.retire_next_point.return_value = None
        self.assertFalse(guard(9, 15))
        self.cdp_call.assert_not_called()

    def test_auto_transition_while_waiting_for_next(self):
        self.retire_next_point.return_value = None
        self.battle_state.side_effect = lambda: {"url": RAID if self.now < 1 else EMPTY}
        self.assertEqual(g._click_retire_next_and_wait_result(3), EMPTY)
        self.click_viewport.assert_not_called()

    def test_redirect_away_from_raid_before_next_cancels_click(self):
        for other in (RAID + "4", BASE + "quest/assist"):
            with self.subTest(other=other):
                self.battle_state.side_effect = [{"url": RAID}, {"url": other}]
                self.assertIsNone(g._click_retire_next_and_wait_result(3))
        self.retire_next_point.assert_not_called()
        self.click_viewport.assert_not_called()

    def test_auto_transition_waits_for_empty_route_while_text_is_loading(self):
        self.battle_state.side_effect = [{"url": RAID}, {"url": PENDING}, {"url": EMPTY}]
        self.read_text.return_value = "Loading..."
        self.assertEqual(g._click_retire_next_and_wait_result(3), EMPTY)
        self.retire_next_point.assert_not_called()
        self.click_viewport.assert_not_called()

    def test_english_text_on_result_without_empty_suffix(self):
        self.battle_state.return_value = {"url": PENDING}
        self.assertEqual(g._click_retire_next_and_wait_result(3), PENDING)
        self.click_viewport.assert_not_called()

    def test_bare_loading_hash_is_not_a_completed_round(self):
        self.battle_state.return_value = {"url": PENDING}
        self.read_text.return_value = "Loading..."
        self.assertIsNone(g._click_retire_next_and_wait_result(1))
        self.click_viewport.assert_not_called()

    def test_different_result_id_cannot_complete_a_round(self):
        self.battle_state.side_effect = lambda: {"url": RAID if not self.click_viewport.called
                                                 else BASE + "result/empty/42"}
        self.assertIsNone(g._click_retire_next_and_wait_result(2))
        self.click_viewport.assert_called_once()

    def test_result_replaces_target_once_then_returns_to_original_quest(self):
        self.page_url.side_effect = lambda: TARGET if self.cdp_call.called else EMPTY
        self.read_text.side_effect = lambda: "Cancel OK" if self.cdp_call.called else ENGLISH
        self.assertEqual(g._wait_one_cycle_supporter(TARGET, 6), OK)
        self.cdp_call.assert_called_once_with("Page.navigate", {"url": TARGET}, timeout=30)
        self.click_viewport.assert_not_called()

    def test_persistent_empty_page_is_bounded_and_does_not_reopen_old_raid(self):
        reason = g._run_one_cycle_round(TARGET)
        self.assertIn("結算", reason)
        self.assertEqual(self.cdp_call.call_args_list,
                         [call("Page.navigate", {"url": TARGET}, timeout=30)] * 2)
        self.click_viewport.assert_not_called()

    def test_never_leave_dialog_battle_or_challenge(self):
        for field in ("dialog", "ready", "attack", "turn"):
            self._battle_state_raw.return_value = {"url": EMPTY, field: True}
            with self.subTest(field=field), self.assertRaises(g.SupporterOKTimeout):
                g._wait_one_cycle_supporter(TARGET, 5)
        self._battle_state_raw.return_value = {"url": EMPTY, "verification_form": True}
        with self.assertRaises(g.CaptchaDetected):
            g._wait_one_cycle_supporter(TARGET, 5)
        self.cdp_call.assert_not_called()
        self.click_viewport.assert_not_called()
