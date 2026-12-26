import base64
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "preop-prune-uploads"
sys.path.insert(0, str(ROOT / "preop_check"))

from orchestrator import Orchestrator  # noqa: E402
from settings import Settings  # noqa: E402


class PruneUploadsTests(unittest.TestCase):
    def _run(self, storage, *extra):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--storage", str(storage), *extra],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            timeout=30,
        )

    def test_dry_run_and_real_cleanup_only_timestamp_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            old = root / "20260101_120000"
            (old / "nested").mkdir(parents=True)
            (old / "a.bin").write_bytes(b"abc")
            (old / "nested" / "b.bin").write_bytes(b"defgh")
            recent = root / "20260102_235959"
            recent.mkdir()
            (recent / "c.bin").write_bytes(b"1234")
            keep = root / "keep"
            keep.mkdir()
            (keep / "report.txt").write_text("report", encoding="utf-8")
            lookalike = root / "20260101_120000.bak"
            lookalike.mkdir()
            (lookalike / "x").write_text("x", encoding="utf-8")

            dry = self._run(root, "--dry-run")
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn("removed_dirs=2", dry.stdout)
            self.assertIn("files=3", dry.stdout)
            self.assertTrue(old.exists() and recent.exists())

            result = self._run(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("removed_dirs=2", result.stdout)
            self.assertIn("files=3", result.stdout)
            self.assertFalse(old.exists())
            self.assertFalse(recent.exists())
            self.assertTrue((keep / "report.txt").exists())
            self.assertTrue((lookalike / "x").exists())
            self.assertTrue((root / ".preop-storage.lock").exists())

    def test_missing_storage_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(pathlib.Path(tmp) / "absent")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("not found", result.stdout)

    def test_cleanup_removes_ocr_cache_with_originals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            cache = root / ".ocr-cache"
            cache.mkdir()
            cached = cache / ("a" * 64 + ".json")
            cached.write_text('{"doc":"synthetic"}', encoding="utf-8")
            temp = cache / ".tmp-leftover"
            temp.write_text("partial", encoding="utf-8")
            dry = self._run(root, "--dry-run")
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn("cache_files=2", dry.stdout)
            self.assertTrue(cached.exists())
            result = self._run(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("cache_files=2", result.stdout)
            self.assertFalse(cached.exists())
            self.assertFalse(temp.exists())
            self.assertTrue(cache.is_dir())

    def test_orchestrator_saves_upload_and_lock_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            orch = Orchestrator(Settings(storage_dir=tmp))
            raw = b"%PDF-test-bytes"
            saved = orch._save_files([{"name": "test.pdf", "content": base64.b64encode(raw).decode()}])
            self.assertEqual(saved[0]["data"], raw)
            self.assertTrue(pathlib.Path(saved[0]["path"]).is_file())
            stored_name = pathlib.Path(saved[0]["path"]).name
            self.assertEqual(saved[0]["name"], "test.pdf")
            self.assertRegex(stored_name, r"^[0-9a-f]{16}\.pdf$")
            self.assertNotIn("test", stored_name)
            self.assertTrue((pathlib.Path(tmp) / ".preop-storage.lock").is_file())
            self.assertRegex(pathlib.Path(saved[0]["path"]).parent.name, r"^\d{8}_\d{6}$")

    def test_timer_is_daily_2300_moscow(self):
        timer = (ROOT / "deploy" / "preop-prune-uploads.timer").read_text(encoding="utf-8")
        self.assertIn("OnCalendar=*-*-* 23:00:00 Europe/Moscow", timer)
        self.assertIn("Unit=preop-prune-uploads.service", timer)
        self.assertNotIn("Persistent=true", timer)
        service = (ROOT / "deploy" / "preop-prune-uploads.service").read_text(encoding="utf-8")
        self.assertIn("ExecStart=/usr/local/libexec/preop-prune-uploads", service)
        self.assertIn("User=preop", service)


if __name__ == "__main__":
    unittest.main()
