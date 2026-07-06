import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeResponse:
    def __init__(self, json_body, status_code=200):
        self._json_body = json_body
        self.status_code = status_code

    def json(self):
        return self._json_body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(f"status {self.status_code}")


class TestServerDashboard(unittest.TestCase):
    def setUp(self):
        import dashboard as dashboard_module
        self.dashboard_module = dashboard_module
        self.client = dashboard_module.app.test_client()
        self._login()

    def _login(self):
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True

    def test_login_page_renders_when_not_authenticated(self):
        anon_client = self.dashboard_module.app.test_client()
        resp = anon_client.get("/login")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"password", resp.data.lower())

    def test_unauthenticated_page_request_redirects_to_login(self):
        anon_client = self.dashboard_module.app.test_client()
        resp = anon_client.get("/", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])

    def test_unauthenticated_api_request_returns_401(self):
        anon_client = self.dashboard_module.app.test_client()
        resp = anon_client.get("/api/pending")
        self.assertEqual(resp.status_code, 401)
        self.assertIn("error", resp.get_json())

    def test_login_with_correct_password_grants_access(self):
        anon_client = self.dashboard_module.app.test_client()
        resp = anon_client.post(
            "/login",
            data={"password": self.dashboard_module.DASHBOARD_PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        resp = anon_client.get("/")
        self.assertEqual(resp.status_code, 200)

    def test_login_with_wrong_password_is_rejected(self):
        anon_client = self.dashboard_module.app.test_client()
        resp = anon_client.post("/login", data={"password": "wrong-password"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Incorrect password", resp.data)
        resp = anon_client.get("/", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)

    def test_logout_clears_session(self):
        resp = self.client.get("/logout", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        resp = self.client.get("/", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)

    def test_index_page_renders(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Pending proposals", resp.data)

    def test_api_pending_proxies_server(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/pending"))
            return FakeResponse({"p1": {"status": "pending"}})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/pending")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {"p1": {"status": "pending"}})

    def test_api_pending_handles_unreachable_server(self):
        def fake_get(url, timeout=None):
            raise Exception("connection refused")

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/pending")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())

    def test_api_resolved_proxies_server(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/resolved"))
            return FakeResponse({"p2": {"status": "deployed"}})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/resolved")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {"p2": {"status": "deployed"}})

    def test_api_resolved_handles_unreachable_server(self):
        def fake_get(url, timeout=None):
            raise Exception("connection refused")

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/resolved")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())

    def test_api_integrity_handles_unreachable_merkle(self):
        def fake_get(url, timeout=None):
            if url.endswith("/merkle"):
                raise Exception("connection refused")
            raise AssertionError("validator status should not be fetched when merkle fails")

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/integrity")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())

    def test_api_integrity_aggregates_merkle_and_validators(self):
        def fake_get(url, timeout=None):
            if url.endswith("/merkle"):
                return FakeResponse({"root": "abc123", "entries": [1, 2, 3]})
            return FakeResponse(
                {"last_signed_root": "abc123", "last_signed_at": 111, "alert": None}
            )

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/integrity")
        finally:
            self.dashboard_module.requests.get = original_get

        body = resp.get_json()
        self.assertEqual(body["root"], "abc123")
        self.assertEqual(body["leaf_count"], 3)
        self.assertEqual(len(body["validators"]), 4)
        for node_id in ["client1", "client2", "client3", "client4"]:
            self.assertEqual(body["validators"][node_id]["last_signed_root"], "abc123")

    def test_api_integrity_fetches_validators_concurrently(self):
        delay = 0.3

        def fake_get(url, timeout=None):
            if url.endswith("/merkle"):
                return FakeResponse({"root": "abc123", "entries": []})
            time.sleep(delay)
            return FakeResponse(
                {"last_signed_root": "abc123", "last_signed_at": 111, "alert": None}
            )

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            start = time.time()
            resp = self.client.get("/api/integrity")
            elapsed = time.time() - start
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 200)
        # If the 4 validator calls ran sequentially, this would take at
        # least 4 * delay seconds. Running concurrently, it should take
        # roughly one delay's worth of time plus overhead.
        self.assertLess(elapsed, 3 * delay)

    def test_api_integrity_marks_unreachable_validator(self):
        def fake_get(url, timeout=None):
            if url.endswith("/merkle"):
                return FakeResponse({"root": "abc123", "entries": []})
            raise Exception("timeout")

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/integrity")
        finally:
            self.dashboard_module.requests.get = original_get

        body = resp.get_json()
        for node_id in ["client1", "client2", "client3", "client4"]:
            self.assertEqual(body["validators"][node_id]["error"], "unreachable")


if __name__ == "__main__":
    unittest.main()
