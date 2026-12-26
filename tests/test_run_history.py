"""Durability, retry safety and active-time accounting without game access."""
from contextlib import closing
import tempfile
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desk_status import status_values
from gbf_runtime import Runtime
from run_history import RunHistory


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'history.sqlite3'
        self.now = 100.0

    def runtime(self):
        runtime = Runtime(history=RunHistory(self.path), now=lambda: self.now)
        # Drive checkpoints explicitly instead of waiting for the real-time thread.
        runtime._history_thread = Mock()
        self.addCleanup(runtime.close_history)
        return runtime

    def test_startup_read_does_not_create_file(self):
        runtime = self.runtime()
        self.assertFalse(self.path.exists())
        self.assertEqual(runtime.snapshot()['stats']['total_battles'], 0)

    def test_restart_retains_totals_but_resets_session(self):
        first = self.runtime()
        first.session_start({'max_battles': 5})
        first.stats(battles_done=2)
        self.now += 42
        first.session_finish()
        second = self.runtime()
        self.assertEqual(second.stats_get('total_battles'), 2)
        self.assertEqual(second.stats_get('total_run_seconds'), 42)
        self.now += 1000  # Closed/stopped time must not count.
        second.session_start({'max_battles': 1})
        second.battle_completed()
        self.now += 8
        second.session_finish()
        self.assertEqual(RunHistory(self.path).totals(), (3, 50))
        self.assertEqual(second.stats_get('battles_done'), 1)
        self.assertEqual(second.stats_get('max_battles'), 1)

    def test_duplicate_and_lower_counts_never_double_count(self):
        runtime = self.runtime()
        runtime.session_start({})
        for count in (1, 1, 0, 1, 2, 2):
            runtime.stats(battles_done=count)
            runtime.snapshot()
        runtime.session_finish()
        self.assertEqual(RunHistory(self.path).totals()[0], 2)
        runtime.session_start({})
        runtime.stats(battles_done=1)
        self.assertEqual(RunHistory(self.path).totals()[0], 3)

    def test_time_excludes_pauses_rests_and_stopped_time(self):
        runtime = self.runtime()
        runtime.session_start({})
        self.now += 10
        runtime.set_paused(True)
        self.now += 100
        runtime.set_paused(False)
        self.now += 5
        runtime.begin_rest(200)
        self.now += 200
        runtime.end_rest()
        self.now += 3
        runtime.session_finish()
        self.now += 500
        self.assertEqual(runtime.snapshot()['stats']['total_run_seconds'], 18)
        self.assertEqual(RunHistory(self.path).totals()[1], 18)

    def test_dry_runs_and_non_battle_modes_do_not_count(self):
        runtime = self.runtime()
        for options in ({'dry': True}, {'record_history': False}):
            runtime.session_start(options)
            self.now += 10
            runtime.stats(battles_done=5)
            runtime.session_finish()
        self.assertEqual(runtime.stats_get('total_battles'), 0)
        self.assertEqual(runtime.stats_get('total_run_seconds'), 0)
        self.assertFalse(self.path.exists())

    def test_periodic_checkpoint_and_shutdown_save_partial_seconds(self):
        runtime = self.runtime()
        runtime.session_start({})
        self.now += 10
        runtime.snapshot()
        self.assertEqual(RunHistory(self.path).totals()[1], 10)
        self.now += 2.5
        runtime.close_history()
        self.assertEqual(RunHistory(self.path).totals()[1], 12.5)

    def test_storage_retry_survives_starting_another_session(self):
        runtime = self.runtime()
        runtime.session_start({})
        with patch.object(runtime._history, 'checkpoint', side_effect=OSError('disk full')):
            runtime.battle_completed()
            self.now += 5
            runtime.session_finish()
            self.assertIsNotNone(runtime.stats_get('history_error'))
            runtime.session_start({})
            runtime.battle_completed()
            self.now += 7
            runtime.session_finish()
            self.assertEqual(runtime.stats_get('total_battles'), 2)
        runtime.close_history()
        self.assertEqual(RunHistory(self.path).totals(), (2, 12))
        self.assertIsNone(runtime.stats_get('history_error'))

    def test_two_instances_and_stale_retries_do_not_overwrite_totals(self):
        history = RunHistory(self.path)
        history.checkpoint('a', 2, 10)
        history.checkpoint('b', 3, 20)
        history.checkpoint('a', 1, 5)
        self.assertEqual(history.totals(), (5, 30))
        self.assertEqual(history.checkpoint('a', 2, 10), (5, 30))

    def test_recent_preserves_legacy_totals_and_records_outcomes(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE runs (id TEXT PRIMARY KEY, battles INTEGER, seconds REAL)')
            db.execute("INSERT INTO runs VALUES ('legacy', 2, 30)")
        runtime = self.runtime()
        runtime.session_start({'history_mode': 'cdp', 'max_battles': 1})
        rows, active = runtime.recent_runs()
        self.assertEqual(rows[0][0], active)
        self.assertIsNone(rows[0][-1])
        runtime.battle_completed()
        runtime.session_finish()
        rows, active = runtime.recent_runs()
        self.assertIsNone(active)
        self.assertEqual(rows[0][2:4], ('cdp', 1))
        self.assertEqual(rows[0][-1], 'limit')
        self.assertEqual(rows[1], ('legacy', None, None, 2, 30.0, None))
        self.assertEqual(RunHistory(self.path).totals(), (3, 30))

    def test_recent_distinguishes_abort_and_manual_stop(self):
        runtime = self.runtime()
        runtime.session_start({})
        runtime.session_finish(phase='error')
        runtime.session_start({})
        runtime.request_stop()
        runtime.session_finish()
        rows, _ = runtime.recent_runs()
        self.assertEqual([row[-1] for row in rows], ['manual', 'error'])

    def test_corrupt_file_is_not_reset_or_overwritten(self):
        self.path.write_bytes(b'broken history')
        runtime = self.runtime()
        runtime.session_start({})
        runtime.battle_completed()
        runtime.session_finish()
        self.assertIsNotNone(runtime.stats_get('history_error'))
        self.assertEqual(self.path.read_bytes(), b'broken history')

    def test_database_lock_retries_without_losing_battles(self):
        runtime = self.runtime()
        runtime.session_start({})
        runtime.snapshot()
        runtime.battle_completed()
        db = sqlite3.connect(self.path)
        try:
            db.execute('BEGIN EXCLUSIVE')
            runtime.battle_completed()
            self.assertIsNotNone(runtime.stats_get('history_error'))
            self.assertEqual(runtime.stats_get('total_battles'), 2)
        finally:
            db.rollback()
            db.close()
        runtime.session_finish()
        self.assertEqual(RunHistory(self.path).totals()[0], 2)
        self.assertIsNone(runtime.stats_get('history_error'))

    def test_status_separates_session_totals_and_warning(self):
        values = status_values({'stats': {'battles_done': 2, 'max_battles': 5,
            'total_battles': 123, 'total_run_seconds': 3661, 'history_error': '尚未保存'}})
        self.assertEqual(values[3], '2 / 5')
        self.assertEqual(values[14], '123 場')
        self.assertIn('1 小時 1 分 1 秒', values[15])
        self.assertIn('尚未保存', values[15])


if __name__ == '__main__':
    unittest.main()
