"""python tests/test_audit_integrity.py — проверка hash-chain журнала аудита."""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preop_check"))
import history  # noqa: E402


class AuditIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "history.sqlite3"

    def tearDown(self):
        self.tmp.cleanup()

    def test_chain_is_valid_after_additions(self):
        history.add_audit("admin", "login", target="admin", path=self.db)
        history.add_audit("admin", "role.change", target="doctor", path=self.db)
        result = history.verify_audit_chain(self.db)
        self.assertEqual(result, {"ok": True, "checked": 2, "broken_at": None,
                                  "reason": ""})

    def test_edit_of_old_entry_is_detected(self):
        first = history.add_audit("admin", "login", path=self.db)
        history.add_audit("admin", "logout", path=self.db)
        con = sqlite3.connect(self.db)
        con.execute("UPDATE audit_log SET action='tampered' WHERE id=?", (first,))
        con.commit()
        con.close()
        result = history.verify_audit_chain(self.db)
        self.assertFalse(result["ok"])
        self.assertEqual(result["broken_at"], first)

    def test_delete_of_middle_entry_is_detected(self):
        first = history.add_audit("admin", "login", path=self.db)
        history.add_audit("admin", "second", path=self.db)
        history.add_audit("admin", "third", path=self.db)
        con = sqlite3.connect(self.db)
        con.execute("DELETE FROM audit_log WHERE id=?", (first + 1,))
        con.commit()
        con.close()
        self.assertFalse(history.verify_audit_chain(self.db)["ok"])

    def test_legacy_audit_rows_are_sealed_on_migration(self):
        from datetime import datetime, timezone
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " created_at TEXT NOT NULL, actor TEXT NOT NULL DEFAULT '',"
                    " action TEXT NOT NULL, target TEXT NOT NULL DEFAULT '',"
                    " details_json TEXT NOT NULL DEFAULT '{}', ip TEXT NOT NULL DEFAULT '')")
        con.execute("INSERT INTO audit_log(created_at,actor,action) VALUES(?,?,?)",
                    (datetime.now(timezone.utc).isoformat(), "admin", "legacy"))
        con.commit()
        con.close()
        history.add_audit("admin", "after_migration", path=self.db)
        result = history.verify_audit_chain(self.db)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["checked"], 2)
        con = sqlite3.connect(self.db)
        cols = {r[1] for r in con.execute("PRAGMA table_info(audit_log)")}
        con.close()
        self.assertTrue({"prev_hash", "entry_hash"} <= cols)


if __name__ == "__main__":
    unittest.main()
