"""Desktop redraw regressions without a display, browser or game session."""
from collections import deque
import tkinter as tk
import unittest
from unittest.mock import Mock

from PIL import Image

from desk_console import ConsoleViews, display_message, log_line
from desk_language import DisplayVar, trad
from desk_mascot import MascotPanel
from gbf_runtime import LOG_CAPACITY, Runtime
from mascot_motion import MascotRig


class HistoryTests(unittest.TestCase):
    def setUp(self):
        v = self.view = ConsoleViews()
        v.runtime = Runtime()
        v.tabs, v.history, v.follow, v.history_info = Mock(), Mock(), Mock(), Mock()
        v.tabs.index.return_value = 1
        v.history.yview.return_value = (.2, .5)
        v.search, v.level = Mock(), Mock()
        v.search.get.return_value = ""
        v.level.get.return_value = "全部"
        v.cleared_until = 0
        v._history_key = None
        v._displayed = deque()

    def test_translation_preserves_phrases_and_raw_output(self):
        for text in ("页签：第 14 场，查看日志。", "设置（执行中） https://example.org/#result/5",
                     "手动标记\n等待输入", "日誌・シエテＨＬ", "TURN 2"):
            row = self.view.runtime.emit(text, ts="03:02:01")
            self.assertEqual(display_message(text), trad(text))
            self.assertEqual(log_line(row), "03:02:01   " + text + "\n")

    def test_append_batches_only_new_messages_and_preserves_position(self):
        v = self.view
        v.runtime.emit("first")
        v.refresh_history()
        v.history.reset_mock()
        v.follow.get.return_value = False
        v.runtime.emit("two", "warn", ts="01")
        v.runtime.emit("three", "mark", ts="02")
        v.refresh_history()
        v.refresh_history()
        v.history.insert.assert_called_once_with("end", "01   two\n", "warn", "02   three\n", "mark")
        v.history.delete.assert_not_called()
        v.history.yview_moveto.assert_not_called()
        v.history.see.assert_not_called()

    def test_filtered_eviction_counts_newlines_and_ignores_hidden_rows(self):
        v = self.view
        v.level.get.return_value = "仅异常"
        v.runtime.emit("one\ntwo", "error")
        v.runtime.emit("hidden", "info")
        for _ in range(LOG_CAPACITY - 2):
            v.runtime.emit("three", "error")
        v.refresh_history()
        v.history.reset_mock()
        v.runtime.emit("hidden", "info")
        v.runtime.emit("next", "error", ts="10:00")
        v.refresh_history()
        v.history.delete.assert_called_once_with("1.0", "3.0")
        v.history.insert.assert_called_once_with("end", "10:00   next\n", "error")
        self.assertEqual(len(v._displayed), LOG_CAPACITY - 1)

    def test_new_filter_runtime_and_clear_rebuild_the_view(self):
        v = self.view
        v.runtime.emit("记录")
        v.runtime.emit("match")
        v.refresh_history()
        v.search.get.return_value = "MATCH"
        v.refresh_history()
        self.assertEqual(list(v._displayed), [(2, 1)])
        v.search.get.return_value = ""
        v.refresh_history()
        v.runtime = Runtime()
        v.runtime.emit("different", ts="01")
        v.refresh_history()
        v.history.insert.assert_called_with("end", "01   different\n", "info")
        v.clear_history()
        self.assertFalse(v._displayed)
        self.assertEqual(len(v.runtime.log_entries()["entries"]), 1)


class DisplayTests(unittest.TestCase):
    def test_unchanged_label_skips_tk_write(self):
        value = DisplayVar(tk.Tcl(), value="日志")
        callback = Mock()
        value.trace_add("write", callback)
        value.set("日誌")
        callback.assert_not_called()
        value.set("已停止")
        callback.assert_called_once()

    def test_static_mode_cancels_motion_and_does_not_restart_on_map(self):
        panel = Mock(spec=MascotPanel)
        panel.animated, panel.stop_started = True, 1.0
        MascotPanel.set_animated(panel, False)
        panel.stop_motion.assert_called_once()
        panel.hide_stop_effect.assert_called_once()
        panel.redraw_pose.assert_called_once()
        MascotPanel.start_motion(panel)
        panel.after.assert_not_called()
        MascotPanel.set_animated(panel, True)
        panel.start_motion.assert_called_once()

    def test_motion_preserves_stationary_regions_and_source(self):
        for name in ("dragon", "cat", "whale"):
            art = Image.new("RGBA", (127, 190), (76, 85, 91, 187))
            rig = MascotRig(art, name)
            original = rig.art.tobytes()
            pose = rig.render_mesh(.52)
            self.assertEqual(rig.moving_mask.getextrema(), (0, 255))
            self.assertEqual(pose.getpixel((80, 80)), art.getpixel((0, 0)))
            self.assertEqual(rig.art.tobytes(), original)
