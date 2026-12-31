import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cdp_engine import drops
from cdp_engine.page import ASSIST
from gbf_runtime import Runtime
from run_history import RunHistory
from test_cdp_desk import state, stub_page


BASE = ASSIST.split("#")[0]
RESULT = BASE + "#result_multi/567"


class GoldBrickTests(unittest.TestCase):
    def test_idle_observer_records_an_open_detail_without_sending_input(self):
        detail = BASE + "#result_multi/detail/567/2/1/0"
        tab = Mock()
        tab.evaluate.return_value = {"url": detail, "goldBricks": {"quantity": 1}}
        runtime = Mock()
        with (
            patch.object(drops.browser, "profile_dir"),
            patch.object(drops.browser, "endpoint", return_value=123),
            patch.object(drops.browser, "_json", return_value=[{"type": "page", "url": detail}]),
            patch.object(drops.browser, "connect", return_value=tab),
        ):
            drops.observe_open_result(runtime, {})
        runtime.record_gold_bricks.assert_called_once_with("567", 1)
        tab.send.assert_not_called()

    def test_history_survives_restart_and_deduplicates_revisited_results(self):
        with tempfile.TemporaryDirectory() as directory:
            history = RunHistory(Path(directory) / "history.sqlite3")
            runtime = Runtime(history=history)
            for raid_id, quantity in [("567", 1), ("567", 1), ("567", 2), ("789", 1)]:
                runtime.record_gold_bricks(raid_id, quantity)
            restarted = Runtime(history=RunHistory(history.path))
            self.assertEqual(restarted.gold_total(), 3)
            total, rows = restarted.recent_gold_bricks()
            self.assertEqual(total, 3)
            self.assertEqual([quantity for _, quantity in rows], [1, 2])
            restarted.record_gold_bricks("567", 1)
            self.assertEqual(restarted.gold_total(), 3)

    def test_observer_requires_positive_quantity_at_a_numbered_raid_result(self):
        seen = {}
        runtime = Mock()
        for route, quantity in [
            (BASE + "#result_multi/empty/567", 1), (ASSIST, 1),
            (RESULT, 0), (RESULT, -1), (RESULT, "1"),
        ]:
            drops.record(runtime, route, {"quantity": quantity}, seen)
        runtime.record_gold_bricks.assert_not_called()
        drops.record(runtime, RESULT, {"quantity": 2}, seen)
        drops.record(runtime, RESULT, {"quantity": 2}, seen)
        drops.record(runtime, BASE + "#result_multi/detail/567/2/1/0", {"quantity": 2}, seen)
        runtime.record_gold_bricks.assert_called_once_with("567", 2)

    def test_page_records_only_from_a_writable_result_probe(self):
        for readonly in (False, True):
            with self.subTest(readonly=readonly):
                page = stub_page(readonly=readonly)
                page.runtime = Mock()
                page.tab.evaluate.return_value = state(
                    url=RESULT, resultView=True, goldBricks={"quantity": 1, "ready": True}
                )
                page.state()
                page.state()
                if readonly:
                    page.runtime.record_gold_bricks.assert_not_called()
                else:
                    page.runtime.record_gold_bricks.assert_called_once_with("567", 1)
