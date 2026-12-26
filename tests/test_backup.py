"""python tests/test_backup.py — round-trip и MAC зашифрованной резервной копии."""
import importlib.machinery
import importlib.util
import io
import os
import shutil
import sqlite3
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _openssl():
    found = shutil.which("openssl")
    if found:
        return found
    for candidate in (r"C:\Program Files\Git\usr\bin\openssl.exe",
                      r"C:\Program Files\Git\mingw64\bin\openssl.exe"):
        if os.path.isfile(candidate):
            os.environ["PATH"] = os.path.dirname(candidate) + os.pathsep + os.environ.get("PATH", "")
            return candidate
    return None


OPENSSL = _openssl()


def _load():
    path = ROOT / "deploy" / "preop-backup"
    loader = importlib.machinery.SourceFileLoader("preop_backup", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@unittest.skipUnless(OPENSSL, "OpenSSL CLI недоступен")
class BackupTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "history.sqlite3"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE requests(id INTEGER PRIMARY KEY, note TEXT)")
        con.execute("INSERT INTO requests(note) VALUES('synthetic test only')")
        con.commit()
        con.close()
        self.users = self.root / "users.json"
        self.users.write_text('{"users": {}}', encoding="utf-8")
        self.key = self.root / "backup.key"
        self.key.write_bytes(b"test-only-master-key-material-0123456789abcdef" * 2)

    def tearDown(self):
        self.tmp.cleanup()

    def test_encrypted_roundtrip_manifest_and_snapshot(self):
        blob, manifest = self.mod.build_archive(str(self.db), str(self.users), str(self.key))
        self.assertTrue(blob.startswith(self.mod.MAGIC))
        self.assertNotIn(b"synthetic test only", blob)
        raw, verified = self.mod.decrypt_archive(blob, str(self.key))
        self.assertEqual(manifest, verified)
        self.assertEqual(set(manifest["files"]), {"history.sqlite3", "users.json"})
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
            names = tar.getnames()
            self.assertEqual(set(names), {"manifest.json", "history.sqlite3", "users.json"})
            data = tar.extractfile("history.sqlite3").read()
            restored = self.root / "restored.sqlite3"
            restored.write_bytes(data)
        con = sqlite3.connect(restored)
        self.assertEqual(con.execute("SELECT note FROM requests").fetchone()[0],
                         "synthetic test only")
        con.close()

    def test_tampered_ciphertext_and_wrong_key_rejected(self):
        blob, _ = self.mod.build_archive(str(self.db), str(self.users), str(self.key))
        tampered = blob[:-1] + bytes([blob[-1] ^ 1])
        with self.assertRaises(ValueError):
            self.mod.decrypt_archive(tampered, str(self.key))
        wrong = self.root / "wrong.key"
        wrong.write_bytes(b"different-test-master-key-material-" * 3)
        with self.assertRaises(ValueError):
            self.mod.decrypt_archive(blob, str(wrong))

    def test_rotation_keeps_newest_requested_count(self):
        out = self.root / "out"
        out.mkdir()
        for index in range(4):
            (out / ("preop-backup-2026010%dT000000Z.tar.gz.enc" % index)).write_bytes(b"x")
        self.assertEqual(self.mod.rotate(str(out), 2), 2)
        self.assertEqual([p.name for p in sorted(out.iterdir())],
                         ["preop-backup-20260102T000000Z.tar.gz.enc",
                          "preop-backup-20260103T000000Z.tar.gz.enc"])


if __name__ == "__main__":
    unittest.main()
