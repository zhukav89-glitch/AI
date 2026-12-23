import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import auth  # noqa: E402
import server  # noqa: E402


class BearerFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.users_path = pathlib.Path(self.tmp.name) / "users.json"
        password = "Bearer-Fallback-Password-2026!"
        self.password = password
        self.users_path.write_text(json.dumps({"users": {
            "tester": {
                "display_name": "Тестовый Пользователь",
                "role": "user",
                "password_hash": auth.hash_password(password),
            },
            "observer": {
                "display_name": "Наблюдатель",
                "role": "user",
                "password_hash": auth.hash_password(password),
            },
        }}), encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {
            "PREOP_SECRET_KEY": "bearer-test-secret-" + "z" * 40,
            "PREOP_USERS_FILE": str(self.users_path),
            "PREOP_SESSION_TTL": "3600",
            "PREOP_COOKIE_SECURE": "1",
            "PREOP_REGISTRATION_ENABLED": "1",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self.httpd.server_close)
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def _request(self, path, data=None, headers=None):
        body = None
        request_headers = dict(headers or {})
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=body, headers=request_headers,
                                         method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as error:
            return error.code, error.read(), dict(error.headers)

    def _login(self):
        status, body, headers = self._request("/api/login", {"username": "tester",
                                                            "password": self.password})
        self.assertEqual(status, 200)
        return json.loads(body), headers

    def test_login_returns_bearer_token_and_cookie(self):
        data, headers = self._login()
        self.assertTrue(data["success"])
        self.assertTrue(data.get("token"))
        self.assertIsNotNone(auth.verify_session(data["token"]))
        self.assertIn("preop_session=", headers.get("Set-Cookie", ""))
        self.assertIn("Partitioned", headers.get("Set-Cookie", ""))

    def test_main_page_and_account_accept_bearer_without_cookie(self):
        data, _ = self._login()
        headers = {"Authorization": "Bearer " + data["token"]}
        status, body, _ = self._request("/", headers=headers)
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn('id="logout"', text)
        self.assertIn("tester", text)
        self.assertNotIn('id="loginForm"', text)
        status, body, _ = self._request("/account", headers=headers)
        self.assertEqual(status, 200)
        self.assertIn("Личный кабинет", body.decode("utf-8"))

    def test_invalid_or_absent_bearer_stays_logged_out(self):
        status, body, _ = self._request("/", headers={"Authorization": "Bearer broken"})
        self.assertEqual(status, 200)
        self.assertIn('id="loginForm"', body.decode("utf-8"))
        status, body, _ = self._request("/api/history")
        self.assertEqual(status, 401)

    def test_register_returns_token_usable_without_cookie(self):
        status, body, _ = self._request("/api/register", {
            "username": "newbearer", "display_name": "Новый Пользователь",
            "password": "Another-Strong-Bearer-Pass-2026!",
        })
        self.assertEqual(status, 201, body[:300])
        data = json.loads(body)
        self.assertTrue(data.get("token"))
        status, body, _ = self._request("/account", headers={"Authorization": "Bearer " + data["token"]})
        self.assertEqual(status, 200)
        self.assertIn("newbearer", body.decode("utf-8"))

    def test_password_change_returns_new_bearer_and_old_becomes_invalid(self):
        data, _ = self._login()
        old_token = data["token"]
        headers = {"Authorization": "Bearer " + old_token}
        status, body, _ = self._request("/api/account/password", {
            "current_password": self.password,
            "new_password": "Brand-New-Bearer-Password-2026!",
        }, headers=headers)
        self.assertEqual(status, 200, body[:300])
        new_token = json.loads(body).get("token")
        self.assertTrue(new_token)
        self.assertIsNone(auth.verify_session(old_token))
        self.assertIsNotNone(auth.verify_session(new_token))
        status, body, _ = self._request("/", headers={"Authorization": "Bearer " + new_token})
        self.assertIn('id="logout"', body.decode("utf-8"))

    def test_async_analysis_returns_job_and_progress_is_owner_only(self):
        data, _ = self._login()
        token = data["token"]
        headers = {"Authorization": "Bearer " + token}

        def fake_worker(job_id, username, payload):
            server.jobs.start(job_id)
            server.jobs.set_documents(job_id, [{"name": "scan.pdf", "size": 123, "kind": "PDF"}])
            server.jobs.emit(job_id, {"type": "progress", "percent": 42, "stage": "OCR",
                                      "message": "Обработка страницы"})
            server.jobs.emit(job_id, {"type": "document", "index": 0, "status": "done",
                                      "pages_done": 1, "pages_total": 1})
            server.jobs.emit(job_id, {"type": "log", "level": "success", "stage": "ГОТОВО",
                                      "message": "Результат готов"})
            server.jobs.finish(job_id, {"success": True, "report_markdown": "# ok", "docs": []})

        with mock.patch.object(server, "_run_analysis_job", side_effect=fake_worker):
            status, body, _ = self._request("/api/analyze", {
                "async": True, "files": [], "surgery_date": "2026-12-22",
            }, headers=headers)
        self.assertEqual(status, 202, body[:300])
        job_id = json.loads(body)["job_id"]
        job = None
        for _ in range(30):
            status, body, _ = self._request("/api/analysis/" + job_id, headers=headers)
            self.assertEqual(status, 200)
            job = json.loads(body)["job"]
            if job["status"] == "done":
                break
            time.sleep(0.05)
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["percent"], 100.0)
        self.assertEqual(job["documents"][0]["name"], "scan.pdf")
        self.assertEqual(job["documents"][0]["status"], "done")
        self.assertEqual(job["result"]["report_markdown"], "# ok")
        self.assertTrue(any(entry["message"] == "Результат готов" for entry in job["logs"]))
        self.assertEqual(job["logs"][-1]["stage"], "ГОТОВО")
        status, body, _ = self._request("/api/analysis/" + job_id, headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["job"]["status"], "done")
        # Чужое задание не раскрывается другому пользователю.
        status, body, _ = self._request("/api/login", {"username": "observer",
                                                      "password": self.password})
        other_token = json.loads(body)["token"]
        status, _, _ = self._request("/api/analysis/" + job_id,
                                     headers={"Authorization": "Bearer " + other_token})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
