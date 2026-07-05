import importlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.keys_fixture import generate_keypair


class FakeResponse:
    def __init__(self, json_body, status_code=200):
        self._json_body = json_body
        self.status_code = status_code

    def json(self):
        return self._json_body


class TestClientApp(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        keys_dir = os.path.join(self.tmp_dir.name, "keys")
        os.makedirs(keys_dir)

        self.own_priv, own_priv_pem, own_pub_pem = generate_keypair()
        public_keys = {"client1": own_pub_pem}

        with open(os.path.join(keys_dir, "private.pem"), "wb") as f:
            f.write(own_priv_pem)
        with open(os.path.join(keys_dir, "public_keys.json"), "w") as f:
            json.dump(public_keys, f)

        import config
        config.KEY_DIR = keys_dir
        config.NODE_ID = "client1"

        import app as app_module
        app_module.KEY_DIR = keys_dir
        app_module.NODE_ID = "client1"
        app_module.verifier = app_module.MerkleVerifier(
            os.path.join(self.tmp_dir.name, "merkle_state.json"),
            sign_fn=app_module.sign,
        )
        self.app_module = app_module
        self.client = app_module.app.test_client()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_validate_route_removed(self):
        resp = self.client.post("/validate", json={})
        self.assertEqual(resp.status_code, 404)

    def test_cast_vote_recomputes_reasons_and_ignores_caller_supplied_ones(self):
        proposal = {
            "name": "resnet50",
            "version": "1.0.0",
            "model_hash": "sha256:" + "a" * 64,
            "dataset_name": "ImageNet",
            "dataset_hash": "sha256:" + "b" * 64,
            "dataset_signature": "00",
            "training_env": {
                "python_version": "3.11.5",
                "framework": "pytorch",
                "framework_version": "2.1.0",
                "packages_hash": "sha256:" + "c" * 64,
            },
            "metrics": {"accuracy": 0.05, "loss": 9.0},
            "_proposer": "client1",
        }

        forwarded = {}

        def fake_get(url, timeout=None):
            return FakeResponse({"proposal": proposal})

        def fake_post(url, json=None, timeout=None):
            forwarded["url"] = url
            forwarded["json"] = json
            return FakeResponse({"status": "pending"})

        original_get = self.app_module.requests.get
        original_post = self.app_module.requests.post
        self.app_module.requests.get = fake_get
        self.app_module.requests.post = fake_post
        try:
            resp = self.client.post(
                "/cast-vote",
                json={
                    "proposal_id": "p1",
                    "vote": "approve",
                    "reasons": ["I did not actually check anything"],
                },
            )
        finally:
            self.app_module.requests.get = original_get
            self.app_module.requests.post = original_post

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(forwarded["url"].endswith("/cast-vote"))
        sent_reasons = forwarded["json"]["reasons"]
        self.assertNotEqual(sent_reasons, ["I did not actually check anything"])
        self.assertTrue(any("Accuracy" in r for r in sent_reasons))

    def test_precheck_returns_findings_without_casting_a_vote(self):
        proposal = {
            "name": "resnet50",
            "version": "1.0.0",
            "model_hash": "sha256:" + "a" * 64,
            "dataset_name": "ImageNet",
            "dataset_hash": "sha256:" + "b" * 64,
            "dataset_signature": "00",
            "training_env": {
                "python_version": "3.11.5",
                "framework": "pytorch",
                "framework_version": "2.1.0",
                "packages_hash": "sha256:" + "c" * 64,
            },
            "metrics": {"accuracy": 0.05, "loss": 9.0},
            "_proposer": "client1",
        }

        post_called = {"value": False}

        def fake_get(url, timeout=None):
            return FakeResponse({"proposal": proposal})

        def fake_post(url, json=None, timeout=None):
            post_called["value"] = True
            return FakeResponse({"status": "pending"})

        original_get = self.app_module.requests.get
        original_post = self.app_module.requests.post
        self.app_module.requests.get = fake_get
        self.app_module.requests.post = fake_post
        try:
            resp = self.client.get("/precheck/p1")
        finally:
            self.app_module.requests.get = original_get
            self.app_module.requests.post = original_post

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["decision"], "reject")
        self.assertTrue(any("Accuracy" in r for r in body["reasons"]))
        self.assertFalse(post_called["value"])

    def test_precheck_returns_404_when_proposal_not_found(self):
        def fake_get(url, timeout=None):
            return FakeResponse({"error": "not found"}, status_code=404)

        original_get = self.app_module.requests.get
        self.app_module.requests.get = fake_get
        try:
            resp = self.client.get("/precheck/does-not-exist")
        finally:
            self.app_module.requests.get = original_get

        self.assertEqual(resp.status_code, 404)

    def test_merkle_sync_accepts_valid_payload_and_signs(self):
        from merkle_verify import compute_root

        def make_leaf(data):
            import hashlib
            leaf_hash = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
            return {"data": data, "hash": leaf_hash}

        leaves = [make_leaf({"type": "proposal", "id": "1"})]
        root = compute_root(leaves)

        resp = self.client.post("/merkle-sync", json={"leaves": leaves, "root": root})
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["accepted"])
        self.assertIsNotNone(body["signature"])

    def test_merkle_sync_rejects_bad_root_and_sets_alert(self):
        resp = self.client.post(
            "/merkle-sync",
            json={"leaves": [{"data": {"a": 1}, "hash": "deadbeef"}], "root": "wrong"},
        )
        body = resp.get_json()
        self.assertFalse(body["accepted"])
        self.assertIn("root mismatch", body["alert"])

    def test_merkle_sync_accepts_empty_log_as_noop(self):
        resp = self.client.post("/merkle-sync", json={"leaves": [], "root": None})
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["accepted"])
        self.assertIsNone(body["alert"])

    def test_integrity_status_reflects_last_sync(self):
        from merkle_verify import compute_root

        def make_leaf(data):
            import hashlib
            leaf_hash = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
            return {"data": data, "hash": leaf_hash}

        leaves = [make_leaf({"type": "proposal", "id": "1"})]
        root = compute_root(leaves)
        self.client.post("/merkle-sync", json={"leaves": leaves, "root": root})

        resp = self.client.get("/integrity-status")
        body = resp.get_json()
        self.assertEqual(body["last_signed_root"], root)
        self.assertIsNone(body["alert"])


if __name__ == "__main__":
    unittest.main()
