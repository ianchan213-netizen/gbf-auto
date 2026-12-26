"""Cross-entry contracts. All browser messages go to in-process or loopback doubles."""

import json
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_cdp import FakeChrome

import cdp
import gbf_auto
import gbf_cdp
from cdp_engine import browser, finder, limits, policy, transport
from cdp_engine.page import PROBE, Page, validate
from cdp_engine.targets import INTERACTABLE_JS, with_targets
from raid_vision import Unsafe


class SharedTransportTests(unittest.TestCase):
    def test_both_entries_import_the_same_session_and_protocol(self):
        self.assertIs(cdp.CDP, browser.CDP)
        self.assertIs(cdp.WebSocket, transport.WebSocket)
        self.assertIs(cdp.CDPCancelled, transport.CDPCancelled)

    def test_fail_before_io_for_non_page_or_invalid_endpoints(self):
        with patch.object(transport.socket, "create_connection") as connect:
            for url in (
                "ws://example.invalid:12345/devtools/page/1",
                "ws://127.0.0.1:2222/devtools/browser/abc",
                "ws://127.0.0.1:0/devtools/page/abc",
                "ws://127.0.0.1:65536/devtools/page/abc",
                "ws://127.0.0.1:2222/devtools/page/abc\r\nFake:1",
                "ws://127.0.0.1:2222/devtools/page/",
            ):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    cdp.CDP(url)
            connect.assert_not_called()

    def test_cancel_before_send_and_late_response_do_not_leak_requests(self):
        def handler(conn):
            # Deliberately withhold reply one until request two has arrived.
            requests = [json.loads(conn.read_frame()[2]) for _ in range(2)]
            for n in range(transport.MAX_EVENTS + 2):
                conn.send_frame(1, json.dumps({"method": "test", "n": n}).encode())
            for req in requests:
                conn.send_frame(
                    1,
                    json.dumps(
                        {"id": req["id"], "result": {"method": req["method"]}}
                    ).encode(),
                )

        server = FakeChrome(handler)
        server.start()
        client = browser.CDP(server.url(), timeout=3)
        try:
            event = threading.Event()
            event.set()
            with self.assertRaises(cdp.CDPCancelled):
                client.send("cancel", cancel_event=event)
            with self.assertRaises(TypeError):
                client.send("invalid", {"value": object()})
            with self.assertRaises(TimeoutError):
                client.send("old", timeout=0.02)
            self.assertEqual(client.send("next"), {"method": "next"})
            self.assertEqual(client._pending, {})
            self.assertEqual(
                [v["n"] for v in client.events("test")],
                list(range(2, transport.MAX_EVENTS + 2)),
            )
            self.assertEqual(client.events("test"), [])
        finally:
            client.close()
        self.assertTrue(server.done.wait(2))
        self.assertIsNone(server.error)

    def test_desktop_cancels_waiting_reads_without_retry(self):
        tab = Mock(closed=False)
        stop = threading.Event()
        page = Page(tab, stop, Mock(), readonly=True)
        for action, fn in ((page.state, tab.evaluate), (page._capture, tab.send)):
            fn.side_effect = transport.CDPCancelled()
            with self.assertRaisesRegex(Unsafe, "用户已停止"):
                action()
            self.assertIs(fn.call_args.kwargs["cancel_event"], stop)
            self.assertEqual(fn.call_count, 1)


class SharedPolicyTests(unittest.TestCase):
    def test_six_player_thresholds_match_across_all_entries(self):
        for count in range(7):
            for hp in (0, 49.99, 50, 69.99, 70, 89.99, 90, 100, 101, None):
                card = {
                    "count": count,
                    "hp": hp,
                    "ym": 50,
                    "key": "a",
                    "name": finder.SEOFON,
                }
                with self.subTest(count=count, hp=hp):
                    self.assertEqual(finder.eligible(card), gbf_cdp.ok_cand(card))
                    self.assertEqual(gbf_auto.ok_cand(card), gbf_cdp.ok_cand(card))

    def test_desktop_and_console_keep_distinct_pbhl_policies(self):
        for count in range(1, 30):
            for hp in (50, 60, 70, 90):
                card = {
                    "cap": 30,
                    "capacity": 30,
                    "count": count,
                    "hp": hp,
                    "key": "a",
                    "name": finder.PBHL,
                }
                absolute = 50 if count <= 2 else 70 if count <= 4 else 90
                scaled = 50 if count <= 10 else 70 if count <= 20 else 90
                self.assertEqual(finder.eligible(card, pbhl=True), hp >= absolute)
                self.assertEqual(gbf_cdp.ok_cand(card), hp >= scaled)
                self.assertEqual(
                    gbf_auto.is_priority_candidate(card),
                    gbf_cdp.is_priority_candidate(card),
                )
        self.assertTrue(gbf_cdp.is_priority_candidate({"hp": 90, "count": 1}))

    def test_corrupt_numbers_are_ineligible(self):
        for field, invalid in (
            ("count", True),
            ("count", 1.5),
            ("hp", float("nan")),
            ("hp", 101),
            ("hp", "97"),
            ("cap", -1),
        ):
            card = {"count": 1, "hp": 99, "cap": 6}
            card[field] = invalid
            self.assertFalse(gbf_cdp.ok_cand(card))

    def test_known_notice_in_both_languages_and_unrelated_text(self):
        self.assertIs(limits.is_limit, gbf_cdp.is_max3_dialog)
        self.assertTrue(
            gbf_cdp.is_max3_dialog("救援できるマルチバトルは最大３つまでです。")
        )
        self.assertTrue(
            gbf_cdp.is_max3_dialog(
                "You can only provide backup in up to three\nraid battles at once."
            )
        )
        self.assertFalse(gbf_cdp.is_max3_dialog("選択は最大3つまでです。"))

    def test_result_signals_are_additive(self):
        base = "https://game.granbluefantasy.jp/#"
        self.assertTrue(
            validate(
                {"url": base + "raid/1", "text": "TURN 1", "done": True}, siete=True
            )["done"]
        )
        self.assertTrue(
            validate({"url": base + "result_multi/123", "text": ""}, siete=True)["done"]
        )
        self.assertTrue(gbf_cdp.is_result_screen("QUEST RESULT", base + "raid/1"))
        self.assertFalse(
            gbf_cdp.is_result_screen("TURN 1", base + "raid/1?result_multi=0")
        )

    def test_animation_reason_does_not_change_desktop_limit(self):
        args = {"markers": policy.PERCIVAL, "maximum": 1}
        self.assertIsNotNone(
            policy.anim_skip_reason("König Dekret", 0, 0, False, **args)
        )
        self.assertIsNone(policy.anim_skip_reason("Koenig Dekret", 1, 61, True, **args))
        self.assertIsNone(policy.anim_skip_reason("Other", 0, 61, False, **args))


class SharedTargetTests(unittest.TestCase):
    def test_both_template_builders_embed_the_same_source(self):
        self.assertEqual(PROBE.count(INTERACTABLE_JS), 1)
        self.assertEqual(
            gbf_cdp._js(gbf_cdp.POINT_JS, sel=".btn-usual-ok").count(INTERACTABLE_JS), 1
        )
        with self.assertRaises(ValueError):
            with_targets("no slot")
        with self.assertRaises(ValueError):
            with_targets("/*__TARGET_CHECKS__*/" * 2)

    def test_console_and_desktop_stop_on_the_same_verification_form(self):
        from cdp_engine.verification import FORM_JS

        self.assertIn(FORM_JS, gbf_cdp._probe_js())
        self.assertIn(FORM_JS, PROBE)
        for text in (
            "required to verify access",
            "画像認証",
            "認証文字を入力してください",
        ):
            self.assertTrue(gbf_cdp.captcha_present(text))
        with self.assertRaises(gbf_cdp.CaptchaDetected):
            gbf_cdp.check_challenge({"verification_form": True})

    def test_console_cancels_if_form_appears_before_press(self):
        with (
            patch.object(gbf_cdp, "check_stop"),
            patch.object(gbf_cdp, "is_gbf_page", return_value=True),
            patch.object(
                gbf_cdp,
                "_battle_state_raw",
                side_effect=[{}, {"verification_form": True}],
            ),
            patch.object(gbf_cdp, "read_text", return_value=""),
            patch.object(gbf_cdp, "viewport", return_value=(500, 1000)),
            patch.object(gbf_cdp, "mouse_move"),
            patch.object(gbf_cdp, "sleep_i"),
            patch.object(gbf_cdp, "_dispatch") as dispatch,
        ):
            with self.assertRaises(gbf_cdp.CaptchaDetected):
                gbf_cdp.click_viewport(130, 130)
            dispatch.assert_not_called()

    def test_desktop_build_includes_runtime_assets(self):
        root = Path(__file__).resolve().parents[1]
        command = (root / "packaging" / "build-windows.ps1").read_text(encoding="utf-8")
        for name in (
            "page.js",
            "targets.js",
            "verification.json",
            "verification_form.js",
        ):
            self.assertIn(f"cdp_engine\\{name};cdp_engine", command)
            self.assertTrue((root / "cdp_engine" / name).is_file())

    def test_two_turn_templates_are_preserved(self):
        from PIL import Image

        root = Path(__file__).resolve().parents[1]
        with Image.open(root / "ref_turn1.png") as foreground:
            self.assertEqual(foreground.size, (85, 32))
        self.assertEqual(gbf_cdp.REF_SHAPE, (68, 22))
