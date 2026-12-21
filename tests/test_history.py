import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import history  # noqa: E402


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = pathlib.Path(self.tmp.name) / "history" / "history.sqlite3"

    def test_add_list_and_get_own_request(self):
        result = {"success": True, "status": "ОТЧЕТ ГОТОВ", "report_markdown": "# Отчёт\nстрока"}
        request_id = history.add_request(
            "alice",
            {
                "direction": "хирургия", "operation": "Тестовая операция",
                "anesthesia": "в/в", "surgery_date": "2026-12-25",
                "comorbidities": ["сд"],
                "files": [{"name": "test.png", "type": "image/png", "size": 123,
                           "content": "base64-должно-быть-отброшено"}],
            },
            result, self.db,
        )
        self.assertIsInstance(request_id, int)
        items = history.list_requests("alice", path=self.db)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["id"], request_id)
        self.assertEqual(item["status"], "ОТЧЕТ ГОТОВ")
        self.assertEqual(item["direction"], "хирургия")
        self.assertEqual(item["operation"], "Тестовая операция")
        self.assertEqual(item["file_count"], 1)
        self.assertEqual(item["files"], [{"name": "test.png", "type": "image/png", "size": 123}])
        detailed = history.get_request("alice", request_id, self.db)
        self.assertEqual(detailed["result"]["report_markdown"], "# Отчёт\nстрока")
        self.assertEqual(detailed["request"]["comorbidities"], ["сд"])
        self.assertEqual(len(detailed["files"]), 1)

    def test_history_is_isolated_by_user(self):
        request_id = history.add_request(
            "alice", {"files": [{"name": "a.pdf", "type": "application/pdf", "size": 1}]},
            {"status": "ОТЧЕТ ГОТОВ", "report_markdown": "private"}, self.db,
        )
        self.assertEqual(history.list_requests("bob", path=self.db), [])
        self.assertIsNone(history.get_request("bob", request_id, self.db))
        self.assertEqual(len(history.list_requests("alice", path=self.db)), 1)

    def test_newest_first_and_limit(self):
        ids = []
        for index in range(3):
            ids.append(history.add_request(
                "alice", {"operation": "op{}".format(index)},
                {"status": "ОТЧЕТ ГОТОВ", "report_markdown": "r{}".format(index)}, self.db,
            ))
        items = history.list_requests("alice", path=self.db)
        self.assertEqual([item["id"] for item in items], list(reversed(ids)))
        self.assertEqual([item["id"] for item in history.list_requests("alice", limit=2, path=self.db)],
                         [ids[2], ids[1]])

    def test_delete_user_history(self):
        history.add_request("alice", {"files": []}, {"status": "ok"}, self.db)
        history.add_request("bob", {"files": []}, {"status": "ok"}, self.db)
        removed = history.delete_user_history("alice", self.db)
        self.assertEqual(removed, 1)
        self.assertEqual(history.list_requests("alice", path=self.db), [])
        self.assertEqual(len(history.list_requests("bob", path=self.db)), 1)


if __name__ == "__main__":
    unittest.main()
