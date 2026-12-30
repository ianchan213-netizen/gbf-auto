"""All CDP probes and inputs use offline test doubles. No game account is needed."""

import os
import threading
import unittest
from refresh_fixture import disabled_refresh
from unittest.mock import patch as refresh_patch
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, call, patch

from PIL import Image

from cdp_engine import browser, session, siete
from cdp_engine.battle import full_turn, percival_cutin
from cdp_engine.page import ASSIST, PENDING, Page, validate
from cdp_engine.session import Config, Controller, redetect
from raid_desk import Desk
from raid_session import Options, Resting, Stalled
from raid_vision import Unsafe, VerificationRequired, load_profiles
from siete_session import SieteOptions

JP = Config(SieteOptions())
EN = Config(Options(load_profiles()["pbhl"]))
SKILL = "ケーニヒ・ベシュテレン"
BATTLE = browser.ORIGIN + "/#raid_multi/123"
PARTY = browser.ORIGIN + "/#quest/supporter/42"


def state(**overrides):
    return {
        "url": BATTLE,
        "epoch": 1,
        "text": "TURN 1",
        "turn": 1,
        "full": [120, 415],
        "active": False,
        "done": False,
        "ok": None,
        "cutin": "",
        "cards": [],
        "width": 600,
        "height": 1050,
        "pending": None,
        "refresh": None,
        "more": False,
    } | overrides


def listing(**kw):
    return (
        state(
            url=ASSIST,
            text="救援依頼一覧 新着マルチ 救援検索 シエテHL",
            turn=None,
            full=None,
            refresh=[420, 220],
        )
        | kw
    )


def row(**kw):
    return {
        "name": "シエテHL",
        "key": "room",
        "count": 1,
        "hp": 93,
        "point": [240, 430],
        "i": 0,
    } | kw


def stub_page(**kw):
    tab = Mock(closed=False)
    tab.send.return_value = {}
    page = Page(tab, threading.Event(), Mock(), **kw)
    page.sleep = Mock(side_effect=lambda delay: page.check())
    return page


@refresh_patch("cdp_engine.battle.BattleRefresh", new=disabled_refresh)
class BattleTests(unittest.TestCase):
    def test_skill_labels(self):
        for label in [SKILL, "Koenig Dekret", "KÖNIG  Dekret", "KOENIG\nDEKRET"]:
            self.assertTrue(percival_cutin(label))
        for other in ["", None, "Percival", "ケーニヒ", "Koenig"]:
            self.assertFalse(percival_cutin(other))

    def test_reload_once_wait_for_new_document_and_recheck_full(self):
        page = Mock()
        first = state()
        cue = state(cutin=SKILL)
        after = state(epoch=2)
        page.state.side_effect = [
            cue,
            cue,
            after,
            state(epoch=2, cutin=SKILL),
            state(epoch=2, turn=2),
        ]
        full_turn(page, Mock(), skip_cutin=True, initial=first)
        page.reload.assert_called_once_with(cue)
        self.assertEqual(
            page.press.call_args_list, [call(first, "full"), call(after, "full")]
        )
        page.navigate.assert_not_called()

    def test_dont_toggle_after_turn_change_or_active_full(self):
        for after in [
            state(turn=2, epoch=2),
            state(active=True, epoch=2),
            state(done=True, epoch=2),
        ]:
            with self.subTest(after=after):
                page = Mock()
                cue = state(cutin="Koenig Dekret")
                page.state.side_effect = [cue, after, state(epoch=2, turn=2)]
                full_turn(page, Mock(), skip_cutin=True, initial=state())
                page.reload.assert_called_once_with(cue)
                page.press.assert_called_once_with(state(), "full")

    def test_already_animating_never_press_first(self):
        page = Mock()
        page.state.return_value = state(turn=2, epoch=2)
        full_turn(page, Mock(), skip_cutin=True, initial=state(cutin=SKILL))
        page.press.assert_not_called()
        self.assertEqual(page.reload.call_count, 1)

    def test_cutin_not_found_in_skill_descriptions_or_when_disabled(self):
        for label, enabled in [("", True), ("Other", True), (SKILL, False)]:
            page = Mock()
            page.state.side_effect = [state(text=SKILL, cutin=label), state(turn=2)]
            full_turn(page, Mock(), skip_cutin=enabled, initial=state(active=True))
            page.reload.assert_not_called()
            page.press.assert_not_called()

    def test_abort_when_raid_changes_or_a_dialog_appears(self):
        for changed in [state(url=BATTLE + "0"), state(ok=[1, 2]), state(turn=1)]:
            page = Mock()
            page.state.return_value = changed
            with self.assertRaises(Unsafe):
                full_turn(
                    page, Mock(), skip_cutin=True, initial=state(turn=2, active=True)
                )
            page.press.assert_not_called()

    def test_attack_fallback_refreshes_once_and_returns_to_list(self):
        from cdp_engine.page import ASSIST
        from unittest.mock import patch
        missing = state(full=None, attack=[200, 300])
        page = Mock()
        page.state.side_effect = [missing, missing, state(epoch=2)]
        with patch("random.uniform", return_value=7):
            full_turn(page, Mock(), skip_cutin=True, initial=missing)
        page.press.assert_called_once_with(missing, "attack")
        page.reload.assert_called_once_with(missing)
        page.sleep.assert_any_call(7)
        page.navigate.assert_called_once_with(ASSIST)

    def test_attack_fallback_stops_if_page_changes(self):
        missing = state(full=None, attack=[200, 300])
        page = Mock()
        page.state.side_effect = [missing, state(url=BATTLE + "0")]
        with self.assertRaises(Unsafe):
            full_turn(page, Mock(), skip_cutin=True, initial=missing)
        page.reload.assert_not_called()
        page.navigate.assert_not_called()

    def test_turn_timeout_without_repeated_input(self):
        page = Mock()
        page.state.return_value = state()
        with self.assertRaises(Stalled):
            full_turn(page, Mock(), skip_cutin=True)
        self.assertEqual(page.press.call_count, 1)
        page.reload.assert_not_called()


class RecoveryTests(unittest.TestCase):
    def test_f5_then_exact_assist_then_redetect(self):
        page = stub_page(siete=True)
        stale = state(text="通信エラー", ok=[70, 60])
        reloaded = state(epoch=2, text="TURN 1")
        page.tab.evaluate.side_effect = [
            stale,
            stale,
            stale,
            state(epoch=2, text=""),
            reloaded,
            reloaded,
            listing(epoch=2, cards=[row()]),
        ]
        emit = Mock()
        redetect(page, JP, emit)
        self.assertEqual(
            page.tab.send.call_args_list,
            [
                call("Page.reload", {"ignoreCache": False}),
                call("Page.navigate", {"url": ASSIST}),
            ],
        )
        self.assertIn("可见 1 行", str(emit.call_args_list))

    def test_unready_document_never_navigates_or_reloads_twice(self):
        for after in [
            state(),
            state(epoch=2, text="Loading..."),
            state(epoch=2, text=""),
        ]:
            page = Mock()
            page.state.side_effect = [state()] + [after] * 40
            with self.assertRaisesRegex(Unsafe, "无响应"):
                redetect(page, JP, Mock())
            page.reload.assert_called_once()
            page.navigate.assert_not_called()

    def test_verification_during_reload_blocks_navigation(self):
        page = stub_page()
        page.tab.evaluate.side_effect = [state(), state(), {"verification": True}]
        with self.assertRaises(VerificationRequired):
            redetect(page, EN, Mock())
        page.tab.send.assert_called_once_with("Page.reload", {"ignoreCache": False})

    def test_stop_and_rest_during_reload(self):
        for exc in [Unsafe("F8"), Resting("break")]:
            page = stub_page()
            page.tab.evaluate.return_value = state()
            page.sleep.side_effect = exc
            with self.assertRaises(type(exc)):
                redetect(page, EN, Mock())
            self.assertEqual(page.tab.send.call_count, 1)

    def test_verification_login_manual_ep_and_unknown_dialog_never_reload(self):
        frames = [
            state(text=text)
            for text in [
                "Access Verification",
                "認証",
                "Log In",
                "ログインしてください",
                "Please sign in to your account",
                "not enough EP",
                "EPが不足",
                "maintenance",
                "account suspended",
                "パーティ編成変更",
            ]
        ]
        frames += [state(ok=[1, 2]), state(url="https://example.org"), state(done=True)]
        for bad in frames:
            with self.subTest(frame=bad):
                page = stub_page()
                page.tab.evaluate.return_value = bad
                with self.assertRaises(Unsafe):
                    redetect(page, EN, Mock())
                page.tab.send.assert_not_called()

    @patch("cdp_engine.session.redetect")
    @patch("cdp_engine.session.run_session")
    def test_per_start_retry_budget(self, run, recover):
        for fault in [Stalled("error"), TimeoutError()]:
            page = Mock(pending_entry=False)
            page.state.return_value = listing()
            run.side_effect = [fault, Stalled("again")]
            with self.assertRaisesRegex(Unsafe, "再次异常"):
                Controller(page, EN, Mock()).run()
            recover.assert_called_once()
            self.assertEqual(run.call_count, 2)
            recover.reset_mock()
            run.reset_mock()

    @patch("cdp_engine.session.redetect")
    @patch("cdp_engine.session.run_session")
    def test_unconfirmed_entry_does_not_rejoin(self, run, recover):
        page = Mock(pending_entry=True)
        page.state.return_value = state()
        run.side_effect = Stalled("OK")
        with self.assertRaisesRegex(Unsafe, "未重复参战"):
            Controller(page, EN, Mock()).run()
        run.assert_called_once()
        recover.assert_called_once()

    @patch("cdp_engine.session.redetect")
    @patch("cdp_engine.session.run_session")
    def test_only_recover_timeout_not_a_block(self, run, recover):
        page = Mock(pending_entry=False)
        page.state.return_value = listing()
        for exc in [
            VerificationRequired(),
            Resting("rest"),
            Unsafe("EP"),
            ConnectionError("gone"),
        ]:
            run.side_effect = exc
            with self.assertRaises(type(exc)):
                Controller(page, EN, Mock()).run()
        recover.assert_not_called()

    @patch("cdp_engine.session.redetect")
    @patch("cdp_engine.session.run_session")
    def test_initial_blank_then_recover(self, run, recover):
        page = Mock(pending_entry=False)
        page.state.side_effect = [listing(text="Now Loading...")] * 20 + [listing()]
        Controller(page, EN, Mock()).run()
        recover.assert_called_once()
        run.assert_called_once()

    def test_wrong_list_after_reload_stops(self):
        page = Mock()
        page.state.side_effect = [state(), state(epoch=2)] + [
            listing(text="Other raid")
        ] * 40
        with self.assertRaisesRegex(Unsafe, "列表"):
            redetect(page, JP, Mock())
        page.navigate.assert_called_once_with(ASSIST, recovery=True)
        page.select_row.assert_not_called()

    def test_actual_stall_then_list_restarts_only_once(self):
        page = stub_page(siete=True)
        page.tab.evaluate.side_effect = (
            [state(text="Network Error")] * 3
            + [state(epoch=2)] * 2
            + [listing(epoch=2)] * 2
        )
        with patch.object(siete.Siete, "one", return_value=True) as one:
            ctrl = Controller(page, Config(JP.game, maximum=1), Mock())
            ctrl.run()
            one.assert_called_once()
            self.assertEqual(ctrl.count, 1)
        self.assertEqual(
            [c.args[0] for c in page.tab.send.call_args_list],
            ["Page.reload", "Page.navigate"],
        )


class PageTests(unittest.TestCase):
    def test_wrong_target_or_ambiguous_tabs_fail(self):
        socket = "ws://127.0.0.1:5000/devtools/page/abc1"
        tab = {
            "type": "page",
            "url": ASSIST,
            "id": "abc1",
            "webSocketDebuggerUrl": socket,
        }
        self.assertEqual(browser.game_socket(5000, [tab]), socket)
        for wrong in [
            [],
            [tab, tab],
            [dict(tab, url=ASSIST.replace(".jp/", ".jp.example/"))],
            [dict(tab, webSocketDebuggerUrl=socket.replace("5000", "5001"))],
            [dict(tab, url=ASSIST.replace("https:", "http:"))],
        ]:
            with self.assertRaises(Unsafe):
                browser.game_socket(5000, wrong)

    @patch.object(browser, "_json")
    def test_endpoint_bound_to_current_profile_instance(self, fetch):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            self.assertIsNone(browser.endpoint(folder))
            (folder / "DevToolsActivePort").write_text(
                "53112\n/devtools/browser/abc-123", encoding="ascii"
            )
            fetch.return_value = {
                "webSocketDebuggerUrl": "ws://127.0.0.1:53112/devtools/browser/other"
            }
            self.assertIsNone(browser.endpoint(folder))
            fetch.return_value = {
                "webSocketDebuggerUrl": "ws://127.0.0.1:53112/devtools/browser/abc-123"
            }
            self.assertEqual(browser.endpoint(folder), 53112)

    def test_readonly_mode_forbids_all_inputs(self):
        page = stub_page(readonly=True)
        for operation, args in [
            (page.state, ("next",)),
            (page.navigate, (ASSIST,)),
            (page.press, (state(), "full")),
            (page.reload, (state(),)),
            (page.click, ([1, 1], None)),
            (page.select_row, (row(),)),
        ]:
            with self.assertRaises(Unsafe):
                operation(*args)
        page.tab.send.assert_not_called()
        page.tab.evaluate.assert_not_called()

    def test_read_retries_context_switch_but_scroll_is_not_replayed(self):
        page = stub_page()
        exc = RuntimeError("Execution context was destroyed.")
        page.tab.evaluate.side_effect = [exc, state(), listing(), exc]
        self.assertEqual(page.state()["turn"], 1)
        with self.assertRaises(RuntimeError):
            page.state("next")
        self.assertEqual(page.tab.evaluate.call_count, 4)

    def test_press_revalidates_target(self):
        for changed in [
            state(active=True),
            state(turn=2),
            state(done=True),
            state(cutin=SKILL),
            state(epoch=2),
            state(full=[90, 400]),
            state(ok=[1, 2]),
            {"verification": True},
        ]:
            page = stub_page()
            page.tab.evaluate.return_value = changed
            with self.assertRaises(Unsafe):
                page.press(state(), "full")
            page.tab.send.assert_not_called()

    def test_no_second_reload_on_same_unresponsive_document(self):
        page = stub_page()
        cue = state(cutin=SKILL)
        page.tab.evaluate.return_value = cue
        page.reload(cue)
        with self.assertRaisesRegex(Unsafe, "未重复刷新"):
            redetect(page, EN, Mock())
        page.tab.send.assert_called_once_with("Page.reload", {"ignoreCache": False})

    def test_changed_cutin_cancels_animation_reload(self):
        page = stub_page()
        page.tab.evaluate.return_value = state(cutin="another move")
        with self.assertRaises(Unsafe):
            page.reload(state(cutin=SKILL))
        page.tab.send.assert_not_called()

    def test_stop_before_dispatch(self):
        page = stub_page()
        page.stop.set()
        with self.assertRaises(Unsafe):
            page.press(state(), "full")
        page.tab.send.assert_not_called()

    def test_finder_image_to_css_and_pending_confirmation(self):
        page = stub_page()
        img = Image.new("RGB", (1200, 2100))
        page.last_frame = (PARTY, 1, 600, 1050)
        page.frame = Mock(return_value=img)
        page.tab.evaluate.return_value = state(url=PARTY, text="Auto Select Cancel OK")
        page.click(
            (600, 900),
            img,
            confirm=Mock(return_value=((600, 900), [])),
            expected=page.last_frame,
        )
        self.assertTrue(page.pending_entry)
        args = [c.args[1] for c in page.tab.send.call_args_list]
        self.assertEqual(
            [(p["type"], p["x"], p["y"]) for p in args],
            [("mousePressed", 300, 450), ("mouseReleased", 300, 450)],
        )

    def test_navigation_allowlist(self):
        page = stub_page()
        with self.assertRaises(Unsafe):
            page.navigate(BATTLE)
        page.tab.send.assert_not_called()
        page.tab.evaluate.return_value = state()
        page.navigate(PENDING)
        page.tab.send.assert_called_once_with("Page.navigate", {"url": PENDING})

    def test_new_context_wrong_list_or_changed_host(self):
        page = stub_page(siete=True)
        page.tab.evaluate.return_value = listing(cards=[row(key="other")])
        with self.assertRaises(Unsafe):
            page.select_row(row())
        page.tab.send.assert_not_called()

    def test_recovery_text_never_overrides_verification(self):
        with self.assertRaises(VerificationRequired):
            validate(
                state(text="Connection error\nAccess Verification"),
                siete=False,
                recovery=True,
            )
        self.assertEqual(
            validate(listing(text="シエテＨＬ"), siete=True)["text"], "シエテHL"
        )


@refresh_patch("cdp_engine.battle.BattleRefresh", new=disabled_refresh)
class RaidFlowTests(unittest.TestCase):
    def test_one_jp_battle_presses_party_once_and_uses_full(self):
        page = Mock(pending_entry=False)
        eligible = listing(cards=[row(count=3, hp=97), row(i=1)])
        confirmation = state(
            url=PARTY, ok=[50, 50], text="サポーター", turn=None, full=None
        )
        page.state.side_effect = [
            eligible,
            eligible,
            eligible,
            confirmation,
            confirmation,
            state(),
            state(turn=2),
        ]
        game = siete.Siete(page, JP, Mock())
        self.assertTrue(game.one())
        page.select_row.assert_called_once_with(row(i=1))
        self.assertEqual(
            page.press.call_args_list,
            [
                call(eligible, "refresh"),
                call(confirmation, "ok"),
                call(state(), "full"),
            ],
        )
        self.assertFalse(page.pending_entry)

    def test_limit_confirm_once_and_interruptible_wait(self):
        page = Mock()
        dialog = listing(text="救援できるマルチバトルは最大3つまでです。", ok=[20, 30])
        page.state.return_value = dialog
        page.sleep.side_effect = Resting("stop")
        game = siete.Siete(page, JP, Mock())
        with self.assertRaises(Resting):
            game.one()
        page.press.assert_called_once_with(dialog, "ok")
        self.assertIn(page.sleep.call_args.args[0], range(175, 201))
        page.navigate.assert_not_called()

    def test_jp_threshold_and_revalidation(self):
        self.assertTrue(siete.eligible(row(count=5, hp=90)))
        for bad in [
            row(count=6),
            row(count=None),
            row(key=""),
            row(hp=None),
            row(count=3, hp=69),
            row(hp=101),
        ]:
            self.assertFalse(siete.eligible(bad))
        for bad in [row(key="different"), row(count=2), row(i=1), row(hp=11)]:
            with self.assertRaises(Unsafe):
                siete.recheck(row(), [bad])

    def test_cleanup_explicit_and_game_limit(self):
        for cleanup in (True, False):
            page = Mock()
            page.state.return_value = listing()
            with patch.object(siete, "Siete") as script:
                script.return_value.one.return_value = True
                ctl = Controller(
                    page, Config(JP.game, maximum=3, cleanup=cleanup), Mock()
                )
                ctl.run()
                self.assertEqual(
                    script.return_value.cleanup.call_count, 2 if cleanup else 0
                )
                self.assertEqual(script.return_value.back.call_count, 2)
                self.assertEqual(ctl.count, 3)

    def test_en_full_opt_in_only(self):
        page = Mock(pending_entry=True)
        with patch.object(session, "full_turn") as full:
            Controller(page, EN, Mock()).english_joined()
            full.assert_not_called()
            self.assertFalse(page.pending_entry)
            c = Controller(
                page, Config(EN.game, full=True, skip_cutin=False, maximum=1), Mock()
            )
            self.assertTrue(c.english_joined())
            full.assert_called_once_with(page, c.emit, skip_cutin=False)

    @unittest.skipUnless(
        os.environ.get("LIST_IMAGE") and os.environ.get("PARTY_IMAGE"),
        "private samples",
    )
    def test_en_real_sample_recovers_after_error_no_auto_full(self):
        cards = Image.open(os.environ["LIST_IMAGE"]).convert("RGB")
        party = Image.open(os.environ["PARTY_IMAGE"]).convert("RGB")
        page = Mock(pending_entry=False)
        title = EN.game.profile["title"]
        text = "Backup Requests\nFinder\n" + "\n".join(
            f"{title}\nHP EP {n}/30 01:15:11 EP 1/2 Quest Host: Test"
            for n in [4, 1, 2, 2, 2]
        )
        finder = listing(text=text, epoch=2)
        confirm = "Set B\nAuto Select\nCancel\nOK"
        panel = state(url=PARTY, text=confirm, turn=None, full=None)
        page.state.side_effect = [
            Stalled("error"),
            state(),
            finder,
            finder,
            finder,
            panel,
            panel,
        ]
        page.read.side_effect = [text, text, "TURN 1"]
        page.frame.side_effect = [cards, cards, cards, party, party]
        ctl = Controller(page, EN, Mock())
        ctl.run()
        self.assertEqual(ctl.count, 1)
        page.navigate.assert_called_once_with(ASSIST, recovery=True)
        self.assertEqual(
            [c.args[0] for c in page.click.call_args_list], [(274, 453), (345, 752)]
        )
        page.press.assert_not_called()

    @patch.object(browser, "connect")
    def test_jp_readonly_preview_has_no_side_effects(self, connect):
        tab = connect.return_value
        tab.closed = False
        tab.evaluate.return_value = listing(cards=[row()])
        session.work("preview", JP, Mock(), threading.Event(), Mock(), Mock())
        tab.send.assert_not_called()
        tab.close.assert_called_once()

    @patch.object(browser, "connect")
    def test_cdp_watch_verification_stops_and_closes_socket(self, connect):
        tab = connect.return_value
        tab.closed = False
        tab.evaluate.return_value = {"verification": True}
        ui = MagicMock()
        ui.stop = threading.Event()
        Desk.worker(ui, "watch", Config(None), None)
        self.assertTrue(ui.stop.is_set())
        self.assertTrue(
            any(
                isinstance(c.args[0], VerificationRequired)
                for c in ui.bus.put.call_args_list
            )
        )
        tab.send.assert_not_called()
        tab.close.assert_called_once()

    def test_hidden_desktop_idle_field_does_not_block_cdp(self):
        ui = MagicMock()
        ui.backend.get.return_value = "cdp"
        ui.follow_tiers.get.return_value = True
        ui.dual_finder.get.return_value = False
        ui.water_profile.get.return_value = False
        ui.low.get.return_value = 175
        ui.list_scroll_max.get.return_value = 8
        ui.high.get.return_value = 200
        self.assertEqual(Desk.options(ui), session.panel.Current())
        ui.idle.get.assert_not_called()
        with self.assertRaises(ValueError):
            Config(JP.game, maximum=-1)
