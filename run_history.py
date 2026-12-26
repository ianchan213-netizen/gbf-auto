"""Durable local totals; absolute session checkpoints make retries idempotent."""
import os
import sqlite3
from pathlib import Path
from contextlib import closing


def history_path():
    root = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.config')
    return root / 'GBF-RaidDesk' / 'history.sqlite3'


class RunHistory:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else history_path()

    @staticmethod
    def _schema(db):
        db.execute('CREATE TABLE IF NOT EXISTS runs ('
                   'id TEXT PRIMARY KEY, battles INTEGER NOT NULL, seconds REAL NOT NULL)')

        db.execute('CREATE TABLE IF NOT EXISTS run_details ('
                   'id TEXT PRIMARY KEY, started REAL NOT NULL, mode TEXT, outcome TEXT)')

    @staticmethod
    def _totals(db):
        return db.execute('SELECT COALESCE(SUM(battles), 0), '
                          'COALESCE(SUM(seconds), 0) FROM runs').fetchone()

    def totals(self):
        if not self.path.exists():
            return 0, 0.0
        with closing(sqlite3.connect(self.path, timeout=0.1)) as db, db:
            self._schema(db)
            return self._totals(db)

    def recent(self, limit=20):
        if not self.path.exists():
            return []
        with closing(sqlite3.connect(self.path, timeout=0.1)) as db, db:
            self._schema(db)
            return db.execute(
                'SELECT runs.id, started, mode, battles, seconds, outcome '
                'FROM runs LEFT JOIN run_details USING (id) '
                'ORDER BY started DESC, runs.rowid DESC LIMIT ?', (limit,)
            ).fetchall()

    def check(self):
        if not self.path.exists():
            return False
        with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro',
                                     uri=True, timeout=0.1)) as db:
            if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise sqlite3.DatabaseError('History integrity check failed')
            self._totals(db)
        return True

    def checkpoint(self, run_id, battles, seconds, details=None):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.1)) as db, db:
            self._schema(db)
            db.execute('INSERT INTO runs VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET '
                       'battles = MAX(runs.battles, excluded.battles), '
                       'seconds = MAX(runs.seconds, excluded.seconds)',
                       (run_id, battles, seconds))
            if details is not None:
                db.execute('INSERT INTO run_details VALUES (?, ?, ?, ?) '
                           'ON CONFLICT(id) DO UPDATE SET '
                           'outcome = COALESCE(run_details.outcome, excluded.outcome)',
                           (run_id, *details))
            return self._totals(db)
