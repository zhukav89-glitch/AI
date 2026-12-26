import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import auth  # noqa: E402
import history  # noqa: E402
import server  # noqa: E402


PASSWORD = "Clinic-Rbac-Password-2026!"


class AuthRoleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.secret = mock.patch.dict(os.environ, {
            "PREOP_SECRET_KEY": "role-test-secret-" + "r" * 40,
        })
        self.secret.start()
        self.addCleanup(self.secret.stop)
        self.path = pathlib.Path(self.tmp.name) / "users.json"
        self.users = {}
        for username, role in (
            ("admin", "admin"), ("doctor", "doctor"),
            ("user", "user"), ("auditor", "auditor"),
        ):
            self.users[username] = {
                "display_name": username.title(), "password_hash": auth.hash_password(PASSWORD),
                "role": role, "active": True, "created_at": auth.utc_now_iso(),
            }
        self.path.write_text(json.dumps({"users": self.users}, ensure_ascii=False), encoding="utf-8")

    def test_permissions_and_default_roles(self):
        self.assertTrue(auth.has_permission("admin", "admin:users"))
        self.assertTrue(auth.has_permission("admin", "audit:read"))
        self.assertTrue(auth.has_permission("doctor", "history:read_all"))
        self.assertFalse(auth.has_permission("doctor", "admin:users"))
        self.assertTrue(auth.has_permission("user", "analysis:run"))
        self.assertFalse(auth.has_permission("user", "history:read_all"))
        self.assertTrue(auth.has_permission("auditor", "audit:read"))
        self.assertFalse(auth.has_permission("auditor", "analysis:run"))
        self.assertEqual(auth.role_of({}), "user")
        self.assertEqual(auth.role_of({"role": "unknown"}), "user")

    def test_create_user_role_and_block_sessions(self):
        created = auth.create_user("doctor2", PASSWORD, "Второй врач", self.path, role="doctor")
        self.assertEqual(created["role"], "doctor")
        self.assertEqual(auth.get_role("doctor2", self.path), "doctor")
        token = auth.create_session("doctor2", self.path)
        self.assertEqual(auth.verify_session(token, self.path), "doctor2")
        auth.set_user_active("admin", "doctor2", False, self.path)
        self.assertIsNone(auth.authenticate("doctor2", PASSWORD, self.path))
        self.assertIsNone(auth.verify_session(token, self.path))
        with self.assertRaises(ValueError):
            auth.create_session("doctor2", self.path)
        auth.set_user_active("admin", "doctor2", True, self.path)
        self.assertEqual(auth.verify_session(token, self.path), "doctor2")
        self.assertEqual(auth.authenticate("doctor2", PASSWORD, self.path)["role"], "doctor")

    def test_last_admin_and_self_lockout_protections(self):
        with self.assertRaises(auth.SelfLockoutError):
            auth.set_user_active("admin", "admin", False, self.path)
        with self.assertRaises(auth.LastAdminError):
            auth.set_user_role("admin", "admin", "doctor", self.path)
        with self.assertRaises(PermissionError):
            auth.set_user_role("doctor", "admin", "user", self.path)
        auth.create_user("admin2", PASSWORD, "Второй администратор", self.path, role="admin")
        demoted = auth.set_user_role("admin", "admin2", "doctor", self.path)
        self.assertEqual(demoted["role"], "doctor")
        # After demotion admin is again the only administrator.
        with self.assertRaises(auth.LastAdminError):
            auth.set_user_role("admin", "admin", "doctor", self.path)

    def test_password_reset_invalidates_old_token(self):
        token = auth.create_session("doctor", self.path)
        new_password = "Reset-Strong-Password-2026!"
        result = auth.admin_reset_password("admin", "doctor", new_password, self.path)
        self.assertTrue(result["password_reset_at"])
        self.assertIsNone(auth.authenticate("doctor", PASSWORD, self.path))
        self.assertIsNone(auth.verify_session(token, self.path))
        self.assertEqual(auth.authenticate("doctor", new_password, self.path)["role"], "doctor")

    def test_bootstrap_admin_is_explicit_and_idempotent(self):
        path = pathlib.Path(self.tmp.name) / "bootstrap.json"
        path.write_text(json.dumps({"users": {
            "first": {"display_name": "First", "role": "user", "active": True,
                      "password_hash": auth.hash_password(PASSWORD)},
        }}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"PREOP_BOOTSTRAP_ADMIN": "first"}):
            self.assertEqual(auth.bootstrap_admin_from_env(path), "first")
            self.assertEqual(auth.get_role("first", path), "admin")
            self.assertIsNone(auth.bootstrap_admin_from_env(path))


class AdminHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.users_path = pathlib.Path(self.tmp.name) / "users.json"
        self.db_path = pathlib.Path(self.tmp.name) / "history.sqlite3"
        users = {}
        for username, role in (
            ("admin", "admin"), ("doctor", "doctor"),
            ("user", "user"), ("auditor", "auditor"),
        ):
            users[username] = {
                "display_name": username.title(), "password_hash": auth.hash_password(PASSWORD),
                "role": role, "active": True, "created_at": auth.utc_now_iso(),
            }
        self.users_path.write_text(json.dumps({"users": users}, ensure_ascii=False), encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {
            "PREOP_SECRET_KEY": "rbac-test-secret-" + "q" * 40,
            "PREOP_USERS_FILE": str(self.users_path),
            "PREOP_HISTORY_DB": str(self.db_path),
            "PREOP_COOKIE_SECURE": "0",
            "PREOP_SESSION_TTL": "3600",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def _request(self, path, data=None, headers=None, method=None):
        body = None
        request_headers = dict(headers or {})
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base + path, data=body, headers=request_headers,
            method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as error:
            return error.code, error.read(), dict(error.headers)

    def _login(self, username, password=PASSWORD):
        status, body, _ = self._request("/api/login", {"username": username, "password": password})
        return status, json.loads(body)

    def _headers(self, username):
        status, payload = self._login(username)
        self.assertEqual(status, 200, payload)
        return {"Authorization": "Bearer " + payload["token"]}

    def test_role_checks_on_admin_and_analysis_endpoints(self):
        status, _ = self._login("auditor")
        self.assertEqual(status, 200)
        admin_headers = self._headers("admin")
        status, body, _ = self._request("/api/admin/users", headers=admin_headers)
        self.assertEqual(status, 200)
        cookie_only = {"Cookie": "preop_session=" + admin_headers["Authorization"].split(" ", 1)[1]}
        status, _, _ = self._request("/api/admin/users/status", {
            "username": "doctor", "active": False,
        }, headers=cookie_only)
        self.assertEqual(status, 403)
        status, _, _ = self._request("/api/account/password", {
            "current_password": PASSWORD, "new_password": "Cookie-CSRF-Password-2026!",
        }, headers=cookie_only)
        self.assertEqual(status, 403)
        status, _, _ = self._request("/api/logout", {}, headers=cookie_only)
        self.assertEqual(status, 403)
        status, user_payload = self._login("user")
        self.assertEqual(status, 200)
        status, _, _ = self._request("/api/analyze", {"files": []}, headers={
            "Cookie": "preop_session=" + user_payload["token"]})
        self.assertEqual(status, 403)
        users = json.loads(body)["users"]
        self.assertEqual({item["username"] for item in users}, {"admin", "doctor", "user", "auditor"})
        self.assertTrue(all("password_hash" not in item for item in users))
        for username in ("doctor", "user", "auditor"):
            headers = self._headers(username)
            status, _, _ = self._request("/api/admin/users", headers=headers)
            self.assertEqual(status, 403, username)
        status, body, _ = self._request("/api/admin/audit", headers=self._headers("auditor"))
        self.assertEqual(status, 200)
        self.assertIn("login.success", {item["action"] for item in json.loads(body)["items"]})
        status, _, _ = self._request("/api/analyze", {"files": []}, headers=self._headers("auditor"))
        self.assertEqual(status, 403)
        status, _, _ = self._request("/admin", headers=self._headers("doctor"))
        self.assertEqual(status, 403)
        status, body, _ = self._request("/admin", headers=admin_headers)
        self.assertEqual(status, 200)
        self.assertIn("Администрирование", body.decode("utf-8"))
        status, body, _ = self._request("/account", headers=admin_headers)
        self.assertEqual(status, 200)
        self.assertIn("Администрирование", body.decode("utf-8"))

    def test_admin_manages_users_and_writes_audit(self):
        headers = self._headers("admin")
        new_password = "New-Employee-Password-2026!"
        status, body, _ = self._request("/api/admin/users", {
            "username": "newdoctor", "display_name": "Новый Врач",
            "role": "doctor", "password": new_password,
        }, headers=headers)
        self.assertEqual(status, 201, body)
        self.assertEqual(json.loads(body)["user"]["role"], "doctor")
        status, payload = self._login("newdoctor", new_password)
        self.assertEqual(status, 200)
        token = payload["token"]
        status, _, _ = self._request("/api/admin/users/role", {
            "username": "newdoctor", "role": "auditor",
        }, headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(auth.get_role("newdoctor", self.users_path), "auditor")
        status, _, _ = self._request("/api/admin/users/status", {
            "username": "newdoctor", "active": False,
        }, headers=headers)
        self.assertEqual(status, 200)
        status, _, _ = self._request("/api/history", headers={"Authorization": "Bearer " + token})
        self.assertEqual(status, 401)
        status, _, _ = self._request("/api/admin/users/status", {
            "username": "newdoctor", "active": True,
        }, headers=headers)
        self.assertEqual(status, 200)
        reset = "Reset-New-Doctor-Pass-2026!"
        status, _, _ = self._request("/api/admin/users/password", {
            "username": "newdoctor", "new_password": reset,
        }, headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(self._login("newdoctor", new_password)[0], 401)
        self.assertEqual(self._login("newdoctor", reset)[0], 200)
        status, body, _ = self._request("/api/admin/users/status", {
            "username": "admin", "active": False,
        }, headers=headers)
        self.assertEqual(status, 400)
        status, body, _ = self._request("/api/admin/users/role", {
            "username": "admin", "role": "doctor",
        }, headers=headers)
        self.assertEqual(status, 400)
        status, body, _ = self._request("/api/admin/users/password", {
            "username": "admin", "new_password": "Self-Reset-Password-2026!",
        }, headers=headers)
        self.assertEqual(status, 400)
        status, body, _ = self._request("/api/admin/audit?limit=200", headers=headers)
        self.assertEqual(status, 200)
        audit = json.loads(body)
        actions = {item["action"] for item in audit["items"]}
        self.assertTrue({"admin.user_create", "admin.role_change", "admin.user_disable",
                         "admin.user_enable", "admin.password_reset"} <= actions)
        serialized = json.dumps(audit, ensure_ascii=False)
        self.assertNotIn(new_password, serialized)
        self.assertNotIn(reset, serialized)

    def test_history_scopes_and_audit_of_view_export(self):
        user_headers = self._headers("user")
        doctor_headers = self._headers("doctor")
        own_id = history.add_request("user", {"operation": "user op"}, {"status": "ok"})
        other_id = history.add_request("doctor", {"operation": "doctor op"}, {"status": "ok"})
        status, body, _ = self._request("/api/history", headers=user_headers)
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in json.loads(body)["items"]], [own_id])
        status, _, _ = self._request("/api/history?scope=all", headers=user_headers)
        self.assertEqual(status, 403)
        status, body, _ = self._request("/api/history?scope=all", headers=doctor_headers)
        self.assertEqual(status, 200)
        self.assertEqual({item["id"] for item in json.loads(body)["items"]}, {own_id, other_id})
        status, _, _ = self._request("/api/history/%d" % other_id, headers=user_headers)
        self.assertEqual(status, 404)
        status, body, _ = self._request("/api/history/%d" % other_id, headers=doctor_headers)
        self.assertEqual(status, 200)
        status, body, _ = self._request("/api/history/%d/export/csv" % other_id, headers=doctor_headers)
        self.assertEqual(status, 200)
        status, body, _ = self._request("/api/admin/audit?action=report.export", headers=self._headers("admin"))
        self.assertEqual(status, 200)
        self.assertGreaterEqual(json.loads(body)["total"], 1)
        status, body, _ = self._request("/api/admin/audit/verify", headers=self._headers("auditor"))
        self.assertEqual(status, 200)
        integrity = json.loads(body)["integrity"]
        self.assertTrue(integrity["ok"])
        self.assertGreaterEqual(integrity["checked"], 1)


if __name__ == "__main__":
    unittest.main()
