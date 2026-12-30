"""Offline tests only. No browser, keystrokes or real PowerShell processes."""

import json
import os
import queue
import threading
import unittest
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from PIL import Image

import gbf_auto as g
from raid_desk import Desk, inspect_image
from raid_session import BreakClock, Options, Resting, safe_text
from raid_vision import Unsafe, VerificationRequired, load_profiles
from siete_session import SieteOptions, SieteSession, WINDOW
from windows_local import uia

LIST = "救援依頼一覧 新着マルチ 救援検索 シエテHL 1/6 01:20:40 Privateからの救援依頼"
LIMIT = "救援できるマルチバトルは最大３つまでです。"
RECT = SimpleNamespace(left=8, top=2, right=606, bottom=1006)
ROW = dict(i=0, count=1, hp=95.0, ym=555, name="Private", time="01:20:40")
VERIFY_IMAGE = os.environ.get("VERIFY_IMAGE")


def worker_state():
    stop = MagicMock()
    stop.wait.return_value = False
    stop.is_set.return_value = False
    return SimpleNamespace(clock=BreakClock(), bus=queue.Queue(), stop=stop)


class Controls(unittest.TestCase):
    def test_both_stop_buttons_cancel_rest_and_unlock_controls(self):
        for stop_button in (Desk.stop_now, Desk.safe_stop):
            with self.subTest(button=stop_button.__name__):
                ui = MagicMock()
                ui.clock = BreakClock(now=lambda: 100, choose=lambda low, high: low)
                ui.clock.rest()
                ui.thread = None
                ui.auto_run = True
                ui.stop_now.side_effect = lambda: Desk.stop_now(ui)
                stop_button(ui)
                self.assertIsNone(ui.clock.until)
                self.assertFalse(ui.auto_run)
                ui.request_animated_stop.assert_called_once_with()
                ui.lock.assert_called_once_with(False)

    def test_foreground_uses_the_selected_list_without_a_fixed_boss_tab(self):
        ui = MagicMock()
        ui.profiles = load_profiles()
        ui.hp.get.return_value = 30
        ui.backend.get.return_value = "desktop"
        ui.idle.get.return_value = 8
        ui.low.get.return_value = 185
        ui.high.get.return_value = 205
        Desk.switch_mode(ui)
        ui.current.grid_remove.assert_called_once()
        ui.front.grid.assert_called_once()
        opts = Desk.options(ui)
        self.assertEqual(opts.resolve(LIST), SieteOptions(8, (185, 205)))
        self.assertEqual(
            opts.resolve("Backup Requests Finder Wings of Terror (Impossible)").profile[
                "min_hp"
            ],
            30,
        )
        with self.assertRaises(Unsafe):
            opts.resolve("Backup Requests Finder Unknown")
        with self.assertRaises(VerificationRequired):
            opts.resolve(LIST + " Access Verification")
        self.assertEqual(g.CFG["max3_rest"], (175, 200))
        self.assertEqual(g.CFG["full_idle_refresh"], 5)

    def test_settings_boundaries(self):
        self.assertEqual(SieteOptions().max3_rest, (175, 200))
        for args in [
            (0, (2, 4)),
            (61, (1, 2)),
            (8, (0, 5)),
            (5, (42, 40)),
            (5, (2, 3601)),
        ]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                SieteOptions(*args)

    def test_worker_routes_preview_only(self):
        with (
            patch("raid_desk.Desktop"),
            patch("raid_desk.SieteSession") as session,
            patch("raid_desk.run_session") as pbhl,
        ):
            state = worker_state()
            Desk.worker(state, "preview", SieteOptions(), None)
            session.return_value.start.assert_called_once_with(preview=True)
            pbhl.assert_not_called()
            self.assertEqual(state.clock.elapsed(), 0)

    def test_verification_alert_delivered_once_and_persists(self):
        ui = MagicMock()
        ui.bus = queue.Queue()
        ui.alert = False
        ui.bus.put(VerificationRequired())
        ui.bus.put(VerificationRequired())
        ui.bus.put("late status")
        ui.bus.put(None)
        ui.clock = BreakClock()
        ui.stop = threading.Event()
        ui.stop.set()
        ui.thread = None
        ui.runtime.gold_total.return_value = 0
        with patch("raid_desk.alert_async") as sound:
            Desk.tick(ui)
            Desk.tick(ui)
            sound.assert_called_once()
        ui.root.bell.assert_called_once()
        self.assertIn("手动验证", ui.status.set.call_args.args[0])
        self.assertTrue(ui.alert)
        ui.begin.assert_not_called()

    def test_watch_never_join_or_send_input(self):
        state = worker_state()
        with patch("raid_desk.Desktop") as ctor, patch("raid_desk.run_session") as auto:
            io = ctor.return_value
            io.read.side_effect = ["TURN 1", VerificationRequired()]
            Desk.worker(state, "watch", None, None)
            state.stop.set.assert_called_once()
            io.sleep.assert_called_once_with(3)
            io.click.assert_not_called()
            io.u.keybd_event.assert_not_called()
            auto.assert_not_called()
            msgs = list(state.bus.queue)
            self.assertIsInstance(msgs[-2], VerificationRequired)
            self.assertIsNone(msgs[-1])
            self.assertEqual(state.clock.elapsed(), 0)

    @unittest.skipUnless(
        VERIFY_IMAGE, "Optional local screenshot requires VERIFY_IMAGE"
    )
    def test_access_title_at_four_scales(self):
        with Image.open(VERIFY_IMAGE) as sample:
            for scale in (0.8, 1, 1.25, 1.5):
                scaled = sample.resize(
                    (round(sample.width * scale), round(sample.height * scale))
                )
                for options in (SieteOptions(), Options(load_profiles()["pbhl"])):
                    with (
                        self.subTest(scale=scale),
                        self.assertRaises(VerificationRequired),
                    ):
                        inspect_image(scaled, options)

    def test_jp_mode_only_allows_known_jp_dialogs(self):
        with self.assertRaises(Unsafe):
            safe_text(LIMIT)
        self.assertTrue(g.is_max3_dialog(safe_text(LIMIT, siete=True)))
        for prompt in (
            "Access Verification",
            "画像認証",
            "Enter the verification below.",
            "認証",
        ):
            with self.assertRaises(VerificationRequired):
                safe_text(LIMIT + " " + prompt, siete=True)
        for prompt in ("Maintenance", "EPが不足", "接続エラー", ""):
            with self.assertRaises(Unsafe):
                safe_text(prompt, siete=True)


class SieteTests(unittest.TestCase):
    def setUp(self):
        self.io = MagicMock()
        self.io.hwnd = 42
        self.io.bounds = (0, 0, 614, 1014)
        self.io.frame.return_value = Image.new("RGB", (614, 1014))
        self.io.read.side_effect = lambda **kw: (
            (LIST, "565\t01:20:40") if kw.get("rows") else LIST
        )
        self.events = []
        self.session = SieteSession(self.io, SieteOptions(), self.events.append)
        self.rect = self.enterContext(patch.object(g, "get_rect", return_value=RECT))

    def test_reader_uses_single_verified_document(self):
        data = {"text": LIST, "layout": "565\t01:20:40"}
        with patch(
            "windows_local.subprocess.run",
            return_value=CompletedProcess([], 0, json.dumps(data).encode()),
        ) as run:
            text, layout = uia(42, siete=True, rows=True)
            self.assertEqual(g.parse_layout(layout), [(565, "01:20:40")])
            self.assertIn("シエテHL", text)
            self.assertIn("-SieteRows", run.call_args.args[0])
            run.assert_called_once()
            data["text"] = "Access Verification"
            run.return_value = CompletedProcess([], 0, json.dumps(data).encode())
            with self.assertRaises(VerificationRequired):
                uia(42, siete=True, rows=True)

    def test_siete_preview_real_parsing_no_input_or_player_names(self):
        with (
            patch.object(g, "hp_bands", return_value=[(555, 95.0)]),
            patch.object(g, "run_desk") as run,
        ):
            self.session.start(preview=True)
        self.assertIn("优先", str(self.events))
        self.assertNotIn("Private", str(self.events))
        self.io.click.assert_not_called()
        self.io.u.keybd_event.assert_not_called()
        run.assert_not_called()

    def test_wrong_window_or_game_language_stops(self):
        for rect, text in [
            (SimpleNamespace(left=0, top=0, right=1024, bottom=768), LIST),
            (RECT, "Backup Requests Finder"),
        ]:
            self.rect.return_value = rect
            self.io.read.side_effect = [text]
            with self.assertRaises(Unsafe):
                self.session.start()
            self.io.click.assert_not_called()

    def test_scrolled_card_rechecked(self):
        for field, value in (
            ("name", "someone else"),
            ("count", 6),
            ("ym", 602),
            ("hp", 4),
        ):
            with (
                patch.object(
                    self.session,
                    "view",
                    return_value=([dict(ROW, **{field: value})], []),
                ),
                self.assertRaises(Unsafe),
            ):
                self.session.recheck(ROW)
        self.io.click.assert_not_called()

    def test_stop_during_limit_wait_skips_bookmark_and_restores_cli(self):
        self.io.read.side_effect = [LIMIT, LIMIT, LIMIT]
        self.io.sleep.side_effect = Resting("stop")
        self.session.options = SieteOptions(6, (190, 190))
        with (
            patch.object(self.session, "locate", return_value="100\t84") as lookup,
            self.assertRaises(Resting),
        ):
            self.session.start()
        self.io.sleep.assert_called_once_with(190)
        lookup.assert_called_once_with(42, "bookmark")
        self.io.click.assert_called_once()
        self.io.u.keybd_event.assert_not_called()
        self.assertIsNone(g._desk.get())
        self.assertEqual(g.CFG["max3_rest"], (175, 200))

    def test_party_limit_dismissed_once(self):
        # list -> refresh -> row -> party -> limit -> next iteration
        session = MagicMock()
        session.options = SieteOptions()
        session.io.hwnd = 42
        session.read.side_effect = [LIST.replace("HL", "ＨＬ")] * 2 + [
            LIST.replace("HL", "ＨＬ") + " changed",
            "サポーター",
            LIMIT,
            Unsafe("stop"),
        ]
        session.recheck.return_value = ROW
        with (
            patch.object(g, "find_candidate_on_list", return_value=ROW),
            patch.object(g, "return_to_list") as back,
            self.assertRaises(Unsafe),
        ):
            g.run_desk(session)
        self.assertEqual(
            session.click.call_args_list.count(call(42, *g.CFG["dialog_max3_ok"])), 1
        )
        back.assert_called_once_with(42)
        self.assertEqual(
            sum(v.args[0] >= 175 for v in session.io.sleep.call_args_list), 1
        )
        self.assertIsNone(g._desk.get())

    def test_both_actions_cancelled_on_verification(self):
        self.io.read.side_effect = VerificationRequired()
        for action in (
            lambda: self.session.click(42, 372, 800),
            lambda: self.session.keys(42, 0x74),
        ):
            with self.assertRaises(VerificationRequired):
                action()
        self.io.click.assert_not_called()
        self.io.u.keybd_event.assert_not_called()

    def test_full_stale_turn_is_not_clicked(self):
        with self.assertRaises(Unsafe):
            self.session.click(42, *g.CFG["full_attack"])
        self.io.click.assert_not_called()

    def test_shared_dialog_coordinates_recheck_the_text(self):
        self.io.read.side_effect = [LIST, "参戦人数が上限に達しました"]
        with self.assertRaises(Unsafe):
            self.session.click(42, *g.CFG["dialog_max3_ok"])
        self.session.click(42, *g.CFG["dialog_limit_dismiss"])
        self.io.click.assert_called_once()

    def test_modifier_released_on_stop(self):
        with patch.object(self.session, "before_input"):
            self.io.check.side_effect = [True, Unsafe("stop")]
            with self.assertRaises(Unsafe):
                self.session.keys(42, 0x11, 0x24)
            self.assertEqual(
                self.io.u.keybd_event.call_args_list,
                [call(0x11, 0, 0, 0), call(0x11, 0, 2, 0)],
            )

    def test_lookup_does_not_invoke_powershell_actions(self):
        with patch(
            "siete_session.subprocess.run",
            return_value=CompletedProcess([], 0, b"128\t84"),
        ) as run:
            self.session.button(42, "bookmark")
            self.assertIn("-LocateOnly", run.call_args.args[0])
            self.io.click.assert_called_once()
            self.assertEqual(self.io.click.call_args.args[0], (128, 84))

    def test_jp_offline_reference(self):
        image = Image.new("L", WINDOW)
        with Image.open(g.HERE + "/ref_turn1.png") as template:
            image.paste(template, (150, 118))
        self.assertIn("1.000", inspect_image(image, SieteOptions())[0])
