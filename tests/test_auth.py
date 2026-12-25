import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import auth  # noqa: E402


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.users_path = pathlib.Path(self.tmp.name) / "users.json"
        self.password = "Correct-Horse-Battery-Staple-42!"
        self.users_path.write_text(json.dumps({
            "users": {
                "admin": {
                    "display_name": "Администратор",
                    "password_hash": auth.hash_password(self.password),
                }
            }
        }), encoding="utf-8")
        self.env_backup = {key: os.environ.get(key) for key in (
            "PREOP_SECRET_KEY", "PREOP_USERS_FILE", "PREOP_SESSION_TTL",
            "PREOP_COOKIE_SECURE", "PREOP_REGISTRATION_ENABLED",
        )}
        os.environ["PREOP_SECRET_KEY"] = "test-secret-" + "x" * 48
        os.environ["PREOP_USERS_FILE"] = str(self.users_path)
        os.environ["PREOP_SESSION_TTL"] = "3600"
        os.environ["PREOP_COOKIE_SECURE"] = "1"

    def tearDown(self):
        for key, value in self.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_password_hash_and_verification(self):
        encoded = auth.hash_password("another-strong-password")
        self.assertTrue(encoded.startswith("pbkdf2_sha256$600000$"))
        self.assertTrue(auth.verify_password("another-strong-password", encoded))
        self.assertFalse(auth.verify_password("wrong-password", encoded))
        self.assertNotIn("another-strong-password", encoded)

    def test_authenticate_existing_and_unknown(self):
        result = auth.authenticate(" ADMIN ", self.password, self.users_path)
        self.assertEqual(result["username"], "admin")
        self.assertEqual(result["display_name"], "Администратор")
        self.assertIsNone(auth.authenticate("admin", "wrong", self.users_path))
        self.assertIsNone(auth.authenticate("ghost", self.password, self.users_path))

    def test_session_roundtrip_and_tampering(self):
        token = auth.create_session("admin", self.users_path)
        self.assertEqual(auth.verify_session(token, self.users_path), "admin")
        # Последний base64-символ подписи содержит незначащие биты паддинга:
        # замена только его может декодироваться в те же 32 байта. Меняем
        # символ в середине подписи, чтобы гарантированно испортить байты HMAC.
        prefix, signature = token.rsplit(".", 1)
        index = 5
        flipped = "A" if signature[index] != "A" else "B"
        tampered = prefix + "." + signature[:index] + flipped + signature[index + 1:]
        self.assertIsNone(auth.verify_session(tampered, self.users_path))
        self.assertIsNone(auth.verify_session("not-a-token", self.users_path))

    def test_session_invalidated_after_password_change(self):
        token = auth.create_session("admin", self.users_path)
        data = json.loads(self.users_path.read_text(encoding="utf-8"))
        data["users"]["admin"]["password_hash"] = auth.hash_password("New-Password-For-Admin-99!")
        self.users_path.write_text(json.dumps(data), encoding="utf-8")
        self.assertIsNone(auth.verify_session(token, self.users_path))

    def test_expired_session(self):
        token = auth.create_session("admin", self.users_path)
        with mock.patch("auth.time.time", return_value=time.time() + 3700):
            self.assertIsNone(auth.verify_session(token, self.users_path))

    def test_password_change_invalidates_old_sessions(self):
        old_token = auth.create_session("admin", self.users_path)
        new_password = "Completely-New-Password-2026!"
        with self.assertRaises(auth.InvalidPassword):
            auth.change_password("admin", "wrong-current-password", new_password, self.users_path)
        self.assertIsNotNone(auth.verify_session(old_token, self.users_path))
        with self.assertRaises(ValueError):
            auth.change_password("admin", self.password, "short", self.users_path)
        with self.assertRaises(ValueError):
            auth.change_password("admin", self.password, self.password, self.users_path)
        auth.change_password("admin", self.password, new_password, self.users_path)
        self.assertIsNone(auth.verify_session(old_token, self.users_path))
        self.assertIsNone(auth.authenticate("admin", self.password, self.users_path))
        self.assertIsNotNone(auth.authenticate("admin", new_password, self.users_path))
        new_token = auth.create_session("admin", self.users_path)
        self.assertEqual(auth.verify_session(new_token, self.users_path), "admin")
        self.assertTrue(auth.get_user("admin", self.users_path).get("password_changed_at"))

    def test_session_cookie_flags(self):
        cookie = auth.session_cookie("token-value")
        self.assertIn("preop_session=token-value", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=None", cookie)
        self.assertIn("Secure", cookie)
        self.assertIn("Partitioned", cookie)
        os.environ["PREOP_COOKIE_SECURE"] = "0"
        insecure = auth.session_cookie("token-value")
        self.assertNotIn("Secure", insecure)
        self.assertNotIn("Partitioned", insecure)
        self.assertIn("SameSite=Lax", insecure)
        expired = auth.session_cookie("", max_age=0)
        self.assertIn("preop_session=", expired)
        self.assertIn("Max-Age=0", expired)

    def test_registration_and_duplicate(self):
        created = auth.create_user(
            "New.User", "Long-Strong-Pass-2026!", "Новый пользователь", self.users_path
        )
        self.assertEqual(created["username"], "new.user")
        self.assertEqual(created["role"], "user")
        self.assertTrue(created["created_at"])
        self.assertIsNotNone(auth.authenticate("new.user", "Long-Strong-Pass-2026!", self.users_path))
        with self.assertRaises(auth.UsernameTaken):
            auth.create_user("new.user", "Another-Strong-Pass-2026!", "Дубль", self.users_path)
        with self.assertRaises(ValueError):
            auth.create_user("x", "Another-Strong-Pass-2026!", "Короткий логин", self.users_path)
        with self.assertRaises(ValueError):
            auth.create_user("bad login", "Another-Strong-Pass-2026!", "Пробел", self.users_path)
        with self.assertRaises(ValueError):
            auth.create_user("newuser2", "short", "Слабый пароль", self.users_path)
        with self.assertRaises(ValueError):
            auth.create_user("newuser2", "newuser2-Password-1", "Пароль с логином", self.users_path)

    def test_registration_switch(self):
        self.assertTrue(auth.registration_enabled())
        os.environ["PREOP_REGISTRATION_ENABLED"] = "0"
        self.assertFalse(auth.registration_enabled())
        os.environ["PREOP_REGISTRATION_ENABLED"] = "1"
        self.assertTrue(auth.registration_enabled())

    def test_manage_users_cli(self):
        path = pathlib.Path(self.tmp.name) / "cli-users.json"
        script = ROOT / "preop_check" / "manage_users.py"
        password = "Clinic-Strong-Password-2026!"
        result = subprocess.run(
            [sys.executable, str(script), "--file", str(path),
             "set-password", "doctor", "--name", "Тестовый Врач", "--password-stdin"],
            input=password + "\n", text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNotNone(auth.authenticate("doctor", password, path))
        self.assertEqual(auth.get_user("doctor", path)["display_name"], "Тестовый Врач")
        listed = subprocess.run(
            [sys.executable, str(script), "--file", str(path), "list-users"],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("doctor", listed.stdout)
        self.assertNotIn(password, listed.stdout)


if __name__ == "__main__":
    unittest.main()
