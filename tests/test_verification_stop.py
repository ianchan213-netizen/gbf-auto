"""Startup and verification must not cause a page action or reply."""

import threading
import unittest
from unittest.mock import Mock, patch

from cdp_engine import browser
from cdp_engine.page import PROBE, Page
from cdp_engine.verification import RULES, challenge_signals
from raid_vision import Unsafe, VerificationRequired


class VerificationStop(unittest.TestCase):
    def test_probe_has_shared_rules(self):
        self.assertNotIn("__VERIFICATION__", PROBE)
        self.assertIn(RULES["markers"][0], PROBE)
        self.assertNotIn("__TARGET_CHECKS__", PROBE)
        self.assertEqual(
            challenge_signals(
                {
                    "url": "https://example.invalid/captcha?private=foo",
                    "frames": [
                        "https://example.invalid/verification/hcaptcha?private=bar"
                    ],
                    "marks": [".private"],
                }
            ),
            ["url", "iframe", "dom"],
        )

    def test_verification_between_target_lookup_and_press_cancels_input(self):
        from test_cdp_desk import stub_page, state

        for last in (
            {"verification": True},
            state(verification_form=True),
            state(text="Players who have continuously accessed the game"),
            state(text="認証文字を入力してください"),
        ):
            page = stub_page()
            page.tab.evaluate.side_effect = [state(), last]
            with self.assertRaises(VerificationRequired):
                page.press(state(), "full")
            page.tab.send.assert_not_called()

    def test_no_click_if_final_read_fails(self):
        from test_cdp_desk import stub_page, state

        page = stub_page()
        page.tab.evaluate.side_effect = [state(), TimeoutError()]
        with self.assertRaises(TimeoutError):
            page.press(state(), "full")
        page.tab.send.assert_not_called()

    def test_after_cooldown_no_switch_if_form_appeared(self):
        from test_cdp_desk import stub_page
        from test_recent import view

        page = stub_page()
        page.tab.evaluate.side_effect = [view(2), {"verification": True}]
        with self.assertRaises(VerificationRequired):
            page.switch_assist(view(2), "finder")
        page.tab.send.assert_not_called()

    def test_stop_during_three_battle_wait(self):
        tab = Mock(closed=False)
        tab.evaluate.return_value = {"verification": True}
        page = Page(tab, threading.Event(), Mock())
        with patch("cdp_engine.page.time.monotonic", side_effect=[0, 10.01]):
            with self.assertRaises(VerificationRequired):
                page.sleep(175)
        tab.evaluate.assert_called_once()
        tab.send.assert_not_called()


class DedicatedStartup(unittest.TestCase):
    def setUp(self):
        self.endpoint = self.enterContext(
            patch.object(browser, "endpoint", return_value=12345)
        )
        self.enterContext(patch.object(browser, "profile_dir"))
        self.pages = self.enterContext(patch.object(browser, "_json"))
        self.client = self.enterContext(patch.object(browser, "CDP"))
        self.stop = Mock()
        self.stop.is_set.return_value = False
        self.stop.wait.return_value = False
        self.blank = {"type": "page", "url": "about:blank"}
        self.game = {
            "type": "page",
            "url": browser.ORIGIN + "/",
            "id": "ABC",
            "webSocketDebuggerUrl": "ws://127.0.0.1:12345/devtools/page/ABC",
        }

    def test_wait_for_first_navigation(self):
        self.pages.side_effect = [[], [self.blank], [self.game]]
        self.assertIs(browser.connect(self.stop), self.client.return_value)
        self.assertEqual(self.stop.wait.call_count, 2)
        self.client.assert_called_once_with(
            self.game["webSocketDebuggerUrl"], timeout=5
        )

    def test_stop_while_blank(self):
        self.pages.return_value = [self.blank]
        self.stop.wait.return_value = True
        with self.assertRaisesRegex(Unsafe, "用户已停止"):
            browser.connect(self.stop)
        self.client.assert_not_called()

    def test_other_site_or_two_game_tabs_do_not_retry(self):
        for pages in [
            [dict(self.blank, url="https://example.org/")],
            [self.game, self.game],
        ]:
            self.pages.return_value = pages
            with self.assertRaises(Unsafe):
                browser.connect(self.stop)
        self.stop.wait.assert_not_called()
        self.client.assert_not_called()

    def test_changed_port_aborts(self):
        self.pages.return_value = [self.blank]
        self.endpoint.side_effect = [12345, 23456]
        with self.assertRaisesRegex(Unsafe, "已变更"):
            browser.connect(self.stop)
        self.client.assert_not_called()

    def test_blank_timeout(self):
        self.pages.return_value = [self.blank]
        with self.assertRaisesRegex(Unsafe, "空白页"):
            browser.connect(self.stop)
        self.assertLessEqual(self.stop.wait.call_count, 40)
        self.client.assert_not_called()
