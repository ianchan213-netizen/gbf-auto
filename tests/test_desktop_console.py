"""Desktop runtime and legacy settings tests. No display or browser required."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_cdp_desk import stub_page
from test_current_panel import screen
from test_recent import view

import desk_console as ui
from cdp_engine import panel, recent, session, siete
from cdp_engine.page import CancelSelection, SafeStop
from gbf_runtime import Runtime
from raid_session import BreakClock
from raid_vision import Unsafe, VerificationRequired


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "desktop.json"
        self.values = {k: v[0] for k, v in ui.BOUNDS.items()} | dict.fromkeys(
            ui.FLAGS, False
        )
        self.values.update(low=175, high=200, minutes=60)

    def test_save_and_load_while_retaining_previous_file_on_failure(self):
        ui.write_settings(self.path, self.values)
        self.assertEqual(ui.read_settings(self.path, {})[0], self.values)
        for change in [
            {"high": 2},
            {"maximum": True},
            {"cleanup": 1},
            {"secret": "hidden"},
            {"idle": 0},
        ]:
            with self.assertRaises(ValueError):
                ui.write_settings(self.path, self.values | change)
        self.assertEqual(ui.read_settings(self.path, {})[0], self.values)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_dual_finder_opt_in_and_older_desktop_json(self):
        ui.write_settings(self.path, self.values | {"dual_finder": True})
        self.assertTrue(ui.read_settings(self.path, {})[0]["dual_finder"])
        old = json.loads(self.path.read_text(encoding="utf-8-sig"))
        del old["values"]["dual_finder"]
        self.path.write_text(json.dumps(old), encoding="utf-8")
        self.assertEqual(ui.read_settings(self.path, {})[0], self.values)

    def test_webui_flat_and_wrapped_only_import_shared_keys(self):
        web = {
            "max3_rest": [110.0, 140.0],
            "unclaimed_max": 5,
            "unclaimed_every": 0,
            "list_scroll_max": 3,
            "notify_popup": True,
            "auto_resume": True,
            "url": "unknown",
            "hp_thresholds": [],
        }
        for payload in (web, {"version": 1, "values": web}):
            self.path.write_text(json.dumps(payload), encoding="utf-8-sig")
            result, summary = ui.read_settings(self.path, self.values, allow_web=True)
            self.assertEqual(
                result,
                self.values
                | {
                    "low": 110,
                    "high": 140,
                    "unclaimed_max": 5,
                    "unclaimed_every": 0,
                    "list_scroll_max": 3,
                    "notify_popup": True,
                },
            )
            self.assertIn("5 项", summary)
            with self.assertRaises(ValueError):
                ui.read_settings(self.path, self.values)

    def test_no_partial_apply_and_no_silent_rounding(self):
        for invalid in [[20, 10], [2.5, 10], [True, 45], [30], [-1, 30], ["20", 30]]:
            self.path.write_text(json.dumps({"unclaimed_max": 3, "max3_rest": invalid}))
            with self.assertRaises(ValueError):
                ui.read_settings(self.path, self.values, allow_web=True)
            self.assertEqual(self.values["low"], 175)

    def test_history_search_level_marker_and_clear_do_not_clear_shared_buffer(self):
        v = ui.ConsoleViews()
        v.runtime = Runtime()
        v.search = Mock()
        v.level = Mock()
        v.refresh_history = Mock()
        v.cleared_until = 0
        v.runtime.emit("Recent Joined 1/3", "info")
        v.runtime.emit("Recent Joined ?", "warn")
        v.runtime.emit("Chrome", "error")
        v.search.get.return_value = "JOINED"
        v.level.get.return_value = "提醒及异常"
        self.assertEqual([row["text"] for row in v.history_rows()], ["Recent Joined ?"])
        v.clear_history()
        self.assertFalse(v.history_rows())
        self.assertEqual(len(v.runtime.log_entries()["entries"]), 3)
        v.search.get.return_value = ""
        v.level.get.return_value = "全部"
        v.runtime.emit("手动标记", "mark")
        self.assertEqual([row["level"] for row in v.history_rows()], ["mark"])


class DesktopControlTests(unittest.TestCase):
    def setUp(self):
        self.rt = Runtime()
        self.rt.session_start({"max_battles": 10})
        self.page = stub_page()
        self.page.runtime = self.rt
        self.page.stop = self.rt.stop_event
        self.page.control_notice = Mock()
        self.page.clock = BreakClock()
        self.page.clock.start()
        self.cfg = session.Config(panel.Current(), runtime=self.rt)

    def test_safe_stop_during_confirmed_encounter_finishes_once(self):
        p = self.page
        p.tab.evaluate.return_value = screen()

        def finish():
            p.pending_entry = True
            self.rt.request_stop("safe")
            p.at_list()
            self.assertFalse(p.stop.is_set())
            return True

        controller = session.Controller(p, self.cfg, Mock())
        with (
            patch.object(siete.CurrentFinder, "one", side_effect=finish) as one,
            patch.object(siete.CurrentFinder, "back") as back,
            self.assertRaises(SafeStop),
        ):
            controller.run()
        one.assert_called_once()
        back.assert_called_once()
        self.assertEqual(self.rt.stats_get("battles_done"), 1)
        self.assertFalse(p.pending_entry)

    def test_interrupt_before_input_discards_selection(self):
        s = screen()
        for paused in (False, True):
            self.rt.session_start({})

            def last(*args, paused=paused, **kwargs):
                if paused:
                    self.rt.set_paused(True)
                else:
                    self.rt.request_stop("safe")
                return s

            self.page.tab.evaluate.side_effect = [s, s]
            after = Mock(side_effect=last)
            with self.assertRaises(CancelSelection):
                self.page._dispatch(
                    s["cards"][0]["point"],
                    s,
                    recheck_row=lambda guard, after=after: after()["cards"][0],
                )
            self.page.tab.send.assert_not_called()

    def test_pause_clock_resumes_and_rechecks_changed_panel(self):
        p = self.page
        self.rt.set_paused(True)

        def resume(delay):
            self.assertIsNone(p.clock.since)
            self.assertTrue(self.rt.stats_get("pause_ack"))
            self.rt.set_paused(False)
            return False

        p.tab.evaluate.side_effect = [screen(), screen(), screen(slot=4)]
        with (
            patch.object(p.stop, "wait", side_effect=resume),
            self.assertRaisesRegex(Unsafe, "切换"),
        ):
            session.Controller(p, self.cfg, Mock()).run()
        self.assertIsNotNone(p.clock.since)
        self.assertFalse(self.rt.stats_get("pause_ack"))
        p.tab.send.assert_not_called()

    def test_paused_safe_stop_and_immediate_stop(self):
        for mode in ("safe", "now"):
            self.rt.session_start({})
            self.rt.set_paused(True)
            with (
                patch.object(
                    self.page.stop,
                    "wait",
                    side_effect=lambda _, mode=mode: self.rt.request_stop(mode),
                ),
                self.assertRaises(SafeStop if mode == "safe" else Unsafe),
            ):
                self.page.at_list()
            self.assertEqual(self.page.stop.is_set(), mode == "now")
            self.page.tab.send.assert_not_called()

    def test_safe_stop_on_capacity_wait_without_next_reload(self):
        p = self.page
        p.tab.evaluate.return_value = view(3)

        def stop(seconds, *, capacity=False):
            if capacity:
                self.assertEqual(seconds, 30)
                self.assertTrue(self.rt.stats_get("wait_until"))
                self.rt.request_stop("safe")
                p.at_list()

        p.sleep.side_effect = stop
        with self.assertRaises(SafeStop):
            recent.wait_for_space(p, Mock())
        self.assertIsNone(self.rt.stats_get("wait_until"))
        p.tab.send.assert_not_called()

    def test_verification_after_pause_must_stop(self):
        self.rt.set_paused(True)
        p = self.page
        p.tab.evaluate.side_effect = [screen(), screen(), {"verification": True}]
        with (
            patch.object(
                p.stop, "wait", side_effect=lambda _: self.rt.set_paused(False)
            ),
            self.assertRaises(VerificationRequired),
        ):
            session.Controller(p, self.cfg, Mock()).run()
        p.tab.send.assert_not_called()

    def test_zero_scroll_does_not_visit_another_page(self):
        s = screen(more=True)
        s["cards"][0]["hp"] = 5
        p = self.page
        p.tab.evaluate.return_value = s
        with patch.object(p, "state", return_value=s) as read:
            self.assertFalse(
                panel.finder.select(
                    p, Mock(), pbhl=False, panel=panel.Target.read(s), max_scrolls=0
                )
            )
        self.assertNotIn("next", [call.args[0] for call in read.call_args_list])

    def test_cleanup_interval(self):
        for interval, expected in ((0, 1), (1, 4), (3, 2)):
            cfg = session.Config(
                panel.Current(), maximum=4, cleanup=True, unclaimed_every=interval
            )
            self.page.tab.evaluate.return_value = screen()
            with patch.object(siete, "CurrentFinder") as script:
                script.return_value.one.return_value = True
                session.Controller(self.page, cfg, Mock()).run()
                self.assertEqual(script.return_value.cleanup.call_count, expected)
