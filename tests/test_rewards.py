import unittest
from unittest.mock import Mock

from cdp_engine import panel, rewards, unclaimed
from cdp_engine.page import ASSIST, PENDING
from raid_vision import Unsafe, VerificationRequired
from test_cdp_desk import state, stub_page
from test_current_panel import screen


RESULT = ASSIST.split("#")[0] + "#result_multi/313"
EXPERIENCE = (
    "獲得経験値\n+32126 (ボーナス +32126)\n+11683 (ボーナス +11683)"
    "\n栄誉の輝き　+0\n（週の上限に達しました）"
)


def popup(url=ASSIST, **overrides):
    return state(
        url=url, text="QUEST RESULT\n" + EXPERIENCE, dialog=True,
        ok=[304, 601], okDialog=EXPERIENCE,
    ) | overrides


def clicks(page):
    return [
        (params["x"], params["y"])
        for (method, params), _ in page.tab.send.call_args_list
        if method == "Input.dispatchMouseEvent" and params["type"] == "mouseReleased"
    ]


class ExperienceTests(unittest.TestCase):
    def test_finder_wait_handles_result_overlay_after_hash_change(self):
        page = stub_page(siete=True)
        finder = screen()
        page.tab.evaluate.side_effect = [popup()] * 3 + [finder, finder]
        self.assertEqual(panel.wait_list(page)["targets"], finder["targets"])
        self.assertEqual(clicks(page), [(304, 601)])

    def test_finder_wait_allows_a_transient_overlay_without_clicking_it(self):
        page = stub_page(siete=True)
        finder = screen()
        overlay = popup(ok=None, okDialog=None)
        page.tab.evaluate.side_effect = [overlay, overlay, finder]
        self.assertEqual(panel.wait_list(page)["targets"], finder["targets"])
        page.tab.send.assert_not_called()

    def test_acknowledges_experience_before_leaving_a_verified_result(self):
        page = stub_page(siete=True)
        page.tab.evaluate.side_effect = [popup(RESULT)] * 3 + [
            state(url=RESULT, text="QUEST RESULT")
        ] * 2
        page.navigate(ASSIST)
        self.assertEqual(clicks(page), [(304, 601)])
        self.assertEqual(page.tab.send.call_args.args, ("Page.navigate", {"url": ASSIST}))

    def test_unclaimed_result_popup_at_list_url_is_counted_once(self):
        page = stub_page(siete=True)
        row = state(url=PENDING, text="未確認バトル", pendingReady=True, pending=[200, 410])
        empty = row | {"pending": None}
        page.tab.evaluate.side_effect = [row] * 4 + [popup(PENDING)] * 3 + [empty] * 3
        emit = Mock()
        unclaimed.clear(page, 20, emit)
        self.assertEqual(clicks(page), [(200, 410), (304, 601)])
        emit.assert_called_with("未确认战斗 · 已核实 1 件")

    def test_item_receipt_after_experience_is_closed_separately(self):
        page = stub_page(siete=True)
        snake = popup(
            ok=[304, 642],
            okDialog="アイテムゲット\nオイラの姿を目撃した\nヤツには、とびっきり\n"
                     "の福が訪れるぜぇ！\nツチノコの抜け殻 を\nゲットしました！",
        )
        ready = screen()
        page.tab.evaluate.side_effect = [popup()] * 3 + [snake] * 3 + [ready, ready]
        self.assertEqual(panel.wait_list(page)["url"], ASSIST)
        self.assertEqual(clicks(page), [(304, 601), (304, 642)])

    def test_generic_item_use_dialog_is_never_acknowledged(self):
        page = stub_page(siete=True)
        other = popup(okDialog="アイテム使用確認\nツチノコの抜け殻\n使いますか？")
        page.tab.evaluate.return_value = other
        self.assertFalse(rewards.is_receipt(page.state()))
        self.assertFalse(page.dismiss_receipt(page.state()))
        page.tab.send.assert_not_called()

    def test_item_receipt_accepts_different_character_dialogue(self):
        other_dialogue = popup(
            RESULT, okDialog="アイテムゲット\n酒にスルメ！？　オイラの大好物じゃねーか！　"
                             "恩に着るぜぇ！\nツチノコの抜け殻 を\nゲットしました！",
        )
        self.assertTrue(rewards.is_receipt(other_dialogue | {"done": True}))

    def test_stuck_reward_only_gets_one_click(self):
        page = stub_page(siete=True)
        page.tab.evaluate.return_value = popup()
        with self.assertRaisesRegex(Unsafe, "未重复点击"):
            panel.wait_list(page)
        self.assertEqual(clicks(page), [(304, 601)])

    def test_waits_for_the_same_reward_to_stop_moving_before_pressing(self):
        page = stub_page(siete=True)
        moved = popup(RESULT, ok=[305, 604])
        loaded = screen()
        page.tab.evaluate.side_effect = [popup(RESULT)] + [moved] * 4 + [loaded, loaded]
        self.assertEqual(panel.wait_list(page)["url"], ASSIST)
        self.assertEqual(clicks(page), [(305, 604)])

    def test_experience_can_include_familiar_points_added_during_rendering(self):
        page = stub_page(siete=True)
        first = popup()
        fp = popup(okDialog=EXPERIENCE + "\nFP\n+220\n(ボーナス +110)")
        ready = screen()
        page.tab.evaluate.side_effect = [first, fp, fp, ready, ready]
        self.assertEqual(panel.wait_list(page)["url"], ASSIST)
        self.assertEqual(clicks(page), [(304, 601)])

    def test_does_not_press_unrelated_or_unscoped_ok(self):
        for bad in (
            popup(okDialog="別の確認"),
            popup(okDialog=EXPERIENCE + "\nアイテムを購入しますか？"),
            popup(url=ASSIST + "/other"),
            popup(okDialog=None),
        ):
            with self.subTest(bad=bad):
                page = stub_page(siete=True)
                page.tab.evaluate.return_value = bad
                self.assertFalse(rewards.is_receipt(page.state()))
                self.assertFalse(page.dismiss_receipt(page.state()))
                page.tab.send.assert_not_called()

    def test_last_guard_rechecks_popup_contents_and_account_verification(self):
        for fresh in (
            popup(okDialog=EXPERIENCE.replace("+11683", "+11684")),
            {"verification": True},
        ):
            with self.subTest(fresh=fresh):
                page = stub_page(siete=True)
                page.tab.evaluate.side_effect = [popup(), popup(), fresh, fresh]
                with self.assertRaises(
                    VerificationRequired if fresh.get("verification") else Unsafe
                ):
                    panel.wait_list(page)
                page.tab.send.assert_not_called()

    def test_no_loot_at_pending_hash_uses_the_exact_result_button(self):
        page = stub_page(siete=True)
        result = state(
            url=PENDING, text="このバトルで獲得できる報酬はありません。",
            resultView=True, resultLinks={"pending": [203, 351], "finder": [418, 351]},
        )
        ready = state(url=PENDING, text="未確認バトル", pendingReady=True)
        page.tab.evaluate.side_effect = [result] * 3 + [ready]
        self.assertTrue(rewards.return_to_list(page, page.state(), PENDING))
        self.assertEqual(clicks(page), [(203, 351)])

    def test_finder_result_clicks_the_selected_button_once(self):
        page = stub_page(siete=True)
        result = state(
            url=RESULT, text="QUEST RESULT",
            resultView=True, resultLinks={"finder": [420, 350]},
        )
        page.tab.evaluate.side_effect = [result, result, screen()]
        page.navigate(ASSIST)
        self.assertEqual(clicks(page), [(420, 350)])
        self.assertEqual(
            [call.args[0] for call in page.tab.send.call_args_list],
            ["Input.dispatchMouseEvent", "Input.dispatchMouseEvent"],
        )

    def test_finder_result_does_not_switch_buttons_during_click_guard(self):
        page = stub_page(siete=True)
        result = state(
            url=RESULT, text="QUEST RESULT",
            resultView=True, resultLinks={"finder": [420, 350]},
        )
        switched = result | {"resultLinks": {"finder": [420, 660]}}
        page.tab.evaluate.side_effect = [result, switched]
        with self.assertRaisesRegex(Unsafe, "resultLinks"):
            page.navigate(ASSIST)
        page.tab.send.assert_not_called()

    def test_result_button_with_unchanged_hash_can_reload_the_list_once(self):
        for clears in (True, False):
            with self.subTest(clears=clears):
                page = stub_page(siete=True)
                stale = state(
                    url=PENDING, text="このバトルで獲得できる報酬はありません。",
                    resultView=True, resultLinks={"pending": [203, 351]},
                )
                ready = state(url=PENDING, epoch=2, text="未確認バトル", pendingReady=True)
                page.tab.evaluate.side_effect = [stale] * 15 + [ready if clears else stale] * 30
                if clears:
                    self.assertTrue(rewards.return_to_list(page, page.state(), PENDING))
                else:
                    with self.assertRaisesRegex(Unsafe, "未重复操作"):
                        rewards.return_to_list(page, page.state(), PENDING)
                self.assertEqual(clicks(page), [(203, 351)])
                self.assertEqual(
                    [call.args[0] for call in page.tab.send.call_args_list].count("Page.reload"), 1
                )

    def test_unknown_dialog_on_rendered_result_blocks_navigation(self):
        page = stub_page(siete=True)
        page.tab.evaluate.return_value = popup(
            RESULT, resultView=True, resultLinks={"finder": [420, 350]},
            okDialog="別の確認",
        )
        with self.assertRaisesRegex(Unsafe, "未识别弹窗"):
            page.navigate(ASSIST)
        page.tab.send.assert_not_called()
