import json
import os
import sys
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


class TestClientDashboard(unittest.TestCase):
    def setUp(self):
        import config
        config.NODE_ID = "client1"

        import dashboard as dashboard_module
        dashboard_module.NODE_ID = "client1"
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
        self.assertIn(b"Pending review queue", resp.data)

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

    def test_api_precheck_proxies_local(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/precheck/p1"))
            return FakeResponse({"decision": "approve", "reasons": ["All checks passed"]})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/precheck/p1")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.get_json()["decision"], "approve")

    def test_api_precheck_handles_unreachable_local(self):
        def fake_get(url, timeout=None):
            raise Exception("connection refused")

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/precheck/p1")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())

    def test_api_cast_vote_forwards_to_local(self):
        forwarded = {}

        def fake_post(url, json=None, timeout=None):
            forwarded["url"] = url
            forwarded["json"] = json
            return FakeResponse({"status": "pending"})

        original_post = self.dashboard_module.requests.post
        self.dashboard_module.requests.post = fake_post
        try:
            resp = self.client.post(
                "/api/cast-vote", json={"proposal_id": "p1", "vote": "approve"}
            )
        finally:
            self.dashboard_module.requests.post = original_post

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(forwarded["url"].endswith("/cast-vote"))
        self.assertEqual(forwarded["json"], {"proposal_id": "p1", "vote": "approve"})

    def test_api_cast_vote_handles_unreachable_local(self):
        def fake_post(url, json=None, timeout=None):
            raise Exception("connection refused")

        original_post = self.dashboard_module.requests.post
        self.dashboard_module.requests.post = fake_post
        try:
            resp = self.client.post(
                "/api/cast-vote", json={"proposal_id": "p1", "vote": "approve"}
            )
        finally:
            self.dashboard_module.requests.post = original_post

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())

    def test_api_propose_forwards_to_local(self):
        forwarded = {}

        def fake_post(url, json=None, timeout=None):
            forwarded["url"] = url
            forwarded["json"] = json
            return FakeResponse({"proposal_id": "new-id", "status": "pending"})

        original_post = self.dashboard_module.requests.post
        self.dashboard_module.requests.post = fake_post
        try:
            resp = self.client.post("/api/propose", json={"proposal": {"name": "x"}})
        finally:
            self.dashboard_module.requests.post = original_post

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(forwarded["url"].endswith("/propose"))
        self.assertEqual(resp.get_json()["proposal_id"], "new-id")

    def test_api_propose_handles_unreachable_local(self):
        def fake_post(url, json=None, timeout=None):
            raise Exception("connection refused")

        original_post = self.dashboard_module.requests.post
        self.dashboard_module.requests.post = fake_post
        try:
            resp = self.client.post("/api/propose", json={"proposal": {"name": "x"}})
        finally:
            self.dashboard_module.requests.post = original_post

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())

    def test_api_my_history_filters_to_this_node(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/resolved"))
            return FakeResponse(
                {
                    "p1": {"status": "deployed", "votes": {"client1": {"vote": "approve"}}},
                    "p2": {"status": "rejected", "votes": {"client2": {"vote": "reject"}}},
                }
            )

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/my-history")
        finally:
            self.dashboard_module.requests.get = original_get

        body = resp.get_json()
        self.assertIn("p1", body)
        self.assertNotIn("p2", body)

    def test_api_my_history_handles_unreachable_server(self):
        def fake_get(url, timeout=None):
            raise Exception("connection refused")

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/my-history")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())

    def test_api_my_history_handles_malformed_body(self):
        class BadJsonResponse(FakeResponse):
            def json(self):
                raise ValueError("not valid json")

        def fake_get(url, timeout=None):
            return BadJsonResponse({})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/my-history")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())

    def test_api_integrity_proxies_local(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/integrity-status"))
            return FakeResponse({"last_signed_root": "abc", "last_signed_at": 1, "alert": None})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/integrity")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.get_json()["last_signed_root"], "abc")

    def test_api_integrity_handles_unreachable_local(self):
        def fake_get(url, timeout=None):
            raise Exception("connection refused")

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/integrity")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())


if __name__ == "__main__":
    unittest.main()
