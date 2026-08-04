import importlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from tests.keys_fixture import generate_keypair


def sign_with(private_key, data: bytes) -> str:
    return private_key.sign(data, padding.PKCS1v15(), hashes.SHA256()).hex()


class TestServerApp(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        keys_dir = os.path.join(self.tmp_dir.name, "keys")
        os.makedirs(keys_dir)

        self.server_priv, server_priv_pem, server_pub_pem = generate_keypair()
        self.client_priv = {}
        public_keys = {"server": server_pub_pem}
        for node_id in ["client1", "client2", "client3", "client4"]:
            priv, _, pub_pem = generate_keypair()
            self.client_priv[node_id] = priv
            public_keys[node_id] = pub_pem

        with open(os.path.join(keys_dir, "private.pem"), "wb") as f:
            f.write(server_priv_pem)
        with open(os.path.join(keys_dir, "public_keys.json"), "w") as f:
            json.dump(public_keys, f)

        import config
        config.KEY_DIR = keys_dir

        import app as app_module
        app_module.KEY_DIR = keys_dir
        app_module.merkle = app_module.MerkleTree(
            log_path=os.path.join(self.tmp_dir.name, "merkle_log.jsonl")
        )
        app_module.store = app_module.ProposalStore(
            total_validators=len(app_module.CLIENTS), threshold=app_module.THRESHOLD
        )
        app_module.APPROVED_DATASETS_PATH = os.path.join(self.tmp_dir.name, "approved_datasets.json")
        app_module.approved_datasets = {}
        self.app_module = app_module
        self.client = app_module.app.test_client()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _propose(self, proposer_id="client1", accuracy=0.9):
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
            "metrics": {"accuracy": accuracy, "loss": 0.1},
        }
        proposal_bytes = json.dumps(proposal, sort_keys=True).encode()
        signature = sign_with(self.client_priv[proposer_id], proposal_bytes)
        resp = self.client.post(
            "/propose",
            json={"proposer_id": proposer_id, "proposal": proposal, "signature": signature},
        )
        return resp

    def _propose_dataset(self, proposer_id="client1", dataset_name="ImageNet-2024-v3"):
        proposal = {
            "type": "dataset",
            "dataset_name": dataset_name,
            "dataset_hash": "sha256:" + "d" * 64,
            "dataset_url": "http://example/dataset.bin",
        }
        proposal_bytes = json.dumps(proposal, sort_keys=True).encode()
        signature = sign_with(self.client_priv[proposer_id], proposal_bytes)
        resp = self.client.post(
            "/propose",
            json={"proposer_id": proposer_id, "proposal": proposal, "signature": signature},
        )
        return resp

    def _cast_vote(self, proposal_id, node_id, vote, reasons=None):
        proposal = self.app_module.store.get(proposal_id)["proposal"]
        content_hash = self.app_module.binding_hash(proposal)
        vote_data = json.dumps(
            {"proposal_id": proposal_id, "vote": vote, "content_hash": content_hash},
            sort_keys=True,
        ).encode()
        signature = sign_with(self.client_priv[node_id], vote_data)
        return self.client.post(
            "/cast-vote",
            json={
                "node_id": node_id,
                "proposal_id": proposal_id,
                "vote": vote,
                "reasons": reasons or [],
                "signature": signature,
            },
        )

    def test_propose_returns_pending_immediately(self):
        resp = self._propose()
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["status"], "pending")
        self.assertIn("proposal_id", body)

    def test_propose_rejects_bad_signature(self):
        proposal = {"name": "x"}
        resp = self.client.post(
            "/propose",
            json={"proposer_id": "client1", "proposal": proposal, "signature": "00" * 32},
        )
        self.assertEqual(resp.status_code, 403)

    def test_pending_lists_new_proposal(self):
        proposal_id = self._propose().get_json()["proposal_id"]
        resp = self.client.get("/pending")
        self.assertIn(proposal_id, resp.get_json())

    def test_proposal_lookup_returns_404_for_unknown(self):
        resp = self.client.get("/proposal/does-not-exist")
        self.assertEqual(resp.status_code, 404)

    def test_resolved_route_lists_only_resolved_proposals(self):
        pending_id = self._propose().get_json()["proposal_id"]
        resolved_id = self._propose().get_json()["proposal_id"]
        self._cast_vote(resolved_id, "client1", "reject", ["bad"])
        self._cast_vote(resolved_id, "client2", "reject", ["bad"])

        resp = self.client.get("/resolved")
        body = resp.get_json()
        self.assertIn(resolved_id, body)
        self.assertNotIn(pending_id, body)
        self.assertEqual(body[resolved_id]["status"], "rejected")

    def test_cast_vote_rejects_bad_signature(self):
        proposal_id = self._propose().get_json()["proposal_id"]
        resp = self.client.post(
            "/cast-vote",
            json={
                "node_id": "client2",
                "proposal_id": proposal_id,
                "vote": "approve",
                "reasons": [],
                "signature": "00" * 32,
            },
        )
        self.assertEqual(resp.status_code, 403)

    def test_cast_vote_signature_invalid_if_model_hash_swapped_after_signing(self):
        """A validator's signature must be bound to the content_hash they
        actually saw. If a compromised server swaps the proposal's model_hash
        after a vote was signed (e.g. to relabel a future certificate), that
        vote's signature must no longer verify — this is what closes the
        certificate/model-content binding gap."""
        proposal_id = self._propose().get_json()["proposal_id"]

        original_model_hash = self.app_module.store.get(proposal_id)["proposal"]["model_hash"]
        vote_data = json.dumps(
            {"proposal_id": proposal_id, "vote": "approve", "content_hash": original_model_hash},
            sort_keys=True,
        ).encode()
        signature = sign_with(self.client_priv["client1"], vote_data)

        self.app_module.store.get(proposal_id)["proposal"]["model_hash"] = "sha256:" + "f" * 64

        resp = self.client.post(
            "/cast-vote",
            json={
                "node_id": "client1",
                "proposal_id": proposal_id,
                "vote": "approve",
                "reasons": [],
                "signature": signature,
            },
        )
        self.assertEqual(resp.status_code, 403)

    def test_cast_vote_signature_invalid_if_dataset_hash_swapped_after_signing(self):
        """Same binding guarantee, exercised for a dataset-approval proposal:
        a vote signed against the original dataset_hash must not verify if
        the server later swaps in a different one before the registry write."""
        proposal_id = self._propose_dataset().get_json()["proposal_id"]

        original_hash = self.app_module.store.get(proposal_id)["proposal"]["dataset_hash"]
        vote_data = json.dumps(
            {"proposal_id": proposal_id, "vote": "approve", "content_hash": original_hash},
            sort_keys=True,
        ).encode()
        signature = sign_with(self.client_priv["client1"], vote_data)

        self.app_module.store.get(proposal_id)["proposal"]["dataset_hash"] = "sha256:" + "f" * 64

        resp = self.client.post(
            "/cast-vote",
            json={
                "node_id": "client1",
                "proposal_id": proposal_id,
                "vote": "approve",
                "reasons": [],
                "signature": signature,
            },
        )
        self.assertEqual(resp.status_code, 403)

    def test_approved_datasets_starts_empty(self):
        resp = self.client.get("/approved-datasets")
        self.assertEqual(resp.get_json(), {})

    def test_dataset_proposal_resolves_and_updates_registry_without_deploying(self):
        self.app_module.DEPLOY_SCRIPT = "/nonexistent/deploy.sh"
        proposal_id = self._propose_dataset(dataset_name="ImageNet-2024-v3").get_json()["proposal_id"]
        self._cast_vote(proposal_id, "client1", "approve")
        self._cast_vote(proposal_id, "client2", "approve")
        resp = self._cast_vote(proposal_id, "client3", "approve")

        body = resp.get_json()
        self.assertEqual(body["status"], "deployed")
        self.assertIsNone(body["deploy_output"])
        self.assertEqual(body["certificate"]["type"], "dataset")

        registry_resp = self.client.get("/approved-datasets")
        self.assertEqual(
            registry_resp.get_json(), {"ImageNet-2024-v3": "sha256:" + "d" * 64}
        )

    def test_cast_vote_resolves_deployed_at_threshold_and_runs_deploy(self):
        self.app_module.DEPLOY_SCRIPT = "/nonexistent/deploy.sh"
        proposal_id = self._propose().get_json()["proposal_id"]
        self._cast_vote(proposal_id, "client1", "approve")
        self._cast_vote(proposal_id, "client2", "approve")
        resp = self._cast_vote(proposal_id, "client3", "approve")
        body = resp.get_json()
        self.assertEqual(body["status"], "deployed")
        self.assertIsNotNone(body["certificate"])
        self.assertIn("deploy.sh not found", body["deploy_output"])

    def test_cast_vote_deploy_failure_is_clearly_flagged(self):
        import stat
        failing_script = os.path.join(self.tmp_dir.name, "failing_deploy.sh")
        with open(failing_script, "w") as f:
            f.write("#!/bin/bash\necho 'Deploying model...'\nexit 1\n")
        os.chmod(failing_script, os.stat(failing_script).st_mode | stat.S_IEXEC)
        self.app_module.DEPLOY_SCRIPT = failing_script

        proposal_id = self._propose().get_json()["proposal_id"]
        self._cast_vote(proposal_id, "client1", "approve")
        self._cast_vote(proposal_id, "client2", "approve")
        resp = self._cast_vote(proposal_id, "client3", "approve")

        body = resp.get_json()
        self.assertEqual(body["status"], "deployed")
        self.assertIn("FAILED", body["deploy_output"])
        self.assertIn("Deploying model...", body["deploy_output"])

    def test_cast_vote_resolves_rejected_without_certificate(self):
        proposal_id = self._propose().get_json()["proposal_id"]
        self._cast_vote(proposal_id, "client1", "reject", ["accuracy too low"])
        resp = self._cast_vote(proposal_id, "client2", "reject", ["accuracy too low"])
        body = resp.get_json()
        self.assertEqual(body["status"], "rejected")
        self.assertIsNone(body["certificate"])

    def test_cast_vote_duplicate_from_same_node_returns_409(self):
        proposal_id = self._propose().get_json()["proposal_id"]
        self._cast_vote(proposal_id, "client1", "approve")
        resp = self._cast_vote(proposal_id, "client1", "reject")
        self.assertEqual(resp.status_code, 409)

    def test_cast_vote_rejects_invalid_vote_value(self):
        proposal_id = self._propose().get_json()["proposal_id"]
        resp = self._cast_vote(proposal_id, "client1", "maybe")
        self.assertEqual(resp.status_code, 400)

    def test_send_merkle_sync_tick_posts_to_every_client(self):
        calls = []

        def fake_post(url, json=None, timeout=None):
            calls.append((url, json))
            class FakeResp:
                status_code = 200
            return FakeResp()

        original_post = self.app_module.requests.post
        self.app_module.requests.post = fake_post
        try:
            self.app_module.merkle.add({"type": "proposal", "id": "1"})
            self.app_module.send_merkle_sync_tick()
        finally:
            self.app_module.requests.post = original_post

        self.assertEqual(len(calls), len(self.app_module.CLIENTS))
        for url, payload in calls:
            self.assertTrue(url.endswith("/merkle-sync"))
            self.assertEqual(payload["root"], self.app_module.merkle.root())


if __name__ == "__main__":
    unittest.main()
