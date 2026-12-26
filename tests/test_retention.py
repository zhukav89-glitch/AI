"""python tests/test_retention.py — проверка инструмента сроков хранения."""
import importlib.machinery
import importlib.util
import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    path = ROOT / "deploy" / "preop-retention"
    loader = importlib.machinery.SourceFileLoader("preop_retention", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load()
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "history.sqlite3")
        con = sqlite3.connect(self.db)
        con.executescript("""
        CREATE TABLE requests(id INTEGER PRIMARY KEY, created_at TEXT);
        CREATE TABLE audit_log(id INTEGER PRIMARY KEY, created_at TEXT);
        """)
        self.old = "2020-01-01T00:00:00+00:00"
        self.new = "2035-12-01T00:00:00+00:00"
        con.executemany("INSERT INTO requests(created_at) VALUES(?)",
                        [(self.old,), (self.old,), (self.new,)])
        con.executemany("INSERT INTO audit_log(created_at) VALUES(?)",
                        [(self.old,), (self.new,)])
        con.commit()
        con.close()
        self.now = datetime(2035, 1, 1, tzinfo=timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def _count(self, table):
        con = sqlite3.connect(self.db)
        try:
            return con.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
        finally:
            con.close()

    def test_requires_explicit_retention_period(self):
        with self.assertRaises(SystemExit):
            self.mod.retention(self.db, now=self.now)
        self.assertEqual(self._count("requests"), 3)
        self.assertEqual(self._count("audit_log"), 2)

    def test_dry_run_does_not_delete(self):
        with redirect_stdout(io.StringIO()):
            counts = self.mod.retention(self.db, requests_days=365,
                                        audit_days=365, apply=False, now=self.now)
        self.assertEqual(counts, {"requests": 2, "audit_log": 1})
        self.assertEqual(self._count("requests"), 3)
        self.assertEqual(self._count("audit_log"), 2)

    def test_apply_deletes_only_rows_older_than_approved_period(self):
        with redirect_stdout(io.StringIO()):
            self.mod.retention(self.db, requests_days=365, audit_days=365,
                               apply=True, now=self.now)
        self.assertEqual(self._count("requests"), 1)
        self.assertEqual(self._count("audit_log"), 1)

    def test_invalid_period_rejected(self):
        with self.assertRaises(SystemExit):
            self.mod.retention(self.db, requests_days=0, apply=True, now=self.now)


if __name__ == "__main__":
    unittest.main()
