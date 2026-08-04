import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from proposals import ProposalStore, binding_hash, build_certificate


class TestProposalStore(unittest.TestCase):
    def setUp(self):
        self.store = ProposalStore(total_validators=4, threshold=3)
        self.proposal = {"name": "resnet50", "model_hash": "sha256:abc"}
        self.store.add("p1", self.proposal)

    def test_add_and_get(self):
        record = self.store.get("p1")
        self.assertEqual(record["proposal"], self.proposal)
        self.assertEqual(record["status"], "pending")
        self.assertEqual(record["votes"], {})
        self.assertIsNone(record["certificate"])

    def test_get_unknown_returns_none(self):
        self.assertIsNone(self.store.get("does-not-exist"))

    def test_pending_lists_only_pending_proposals(self):
        self.assertIn("p1", self.store.pending())

    def test_record_vote_unknown_proposal(self):
        result = self.store.record_vote("nope", "client1", "approve", [], "sig")
        self.assertEqual(result, "unknown_proposal")

    def test_record_vote_records_first_vote(self):
        result = self.store.record_vote("p1", "client1", "approve", ["ok"], "sig1")
        self.assertEqual(result, "recorded")
        self.assertEqual(self.store.get("p1")["votes"]["client1"]["vote"], "approve")

    def test_record_vote_rejects_duplicate_from_same_node(self):
        self.store.record_vote("p1", "client1", "approve", ["ok"], "sig1")
        result = self.store.record_vote("p1", "client1", "reject", ["changed my mind"], "sig2")
        self.assertEqual(result, "already_voted")
        self.assertEqual(self.store.get("p1")["votes"]["client1"]["vote"], "approve")

    def test_resolves_deployed_at_threshold_with_certificate(self):
        self.store.record_vote("p1", "client1", "approve", ["ok"], "sig1")
        self.store.record_vote("p1", "client2", "approve", ["ok"], "sig2")
        self.store.record_vote("p1", "client3", "approve", ["ok"], "sig3")
        record = self.store.get("p1")
        self.assertEqual(record["status"], "deployed")
        self.assertIsNotNone(record["certificate"])
        self.assertEqual(len(record["certificate"]["approving_votes"]), 3)

    def test_late_vote_after_resolution_is_not_pending(self):
        self.store.record_vote("p1", "client1", "approve", ["ok"], "sig1")
        self.store.record_vote("p1", "client2", "approve", ["ok"], "sig2")
        self.store.record_vote("p1", "client3", "approve", ["ok"], "sig3")
        result = self.store.record_vote("p1", "client4", "approve", ["ok"], "sig4")
        self.assertEqual(result, "not_pending")

    def test_resolves_rejected_when_threshold_impossible(self):
        self.store.record_vote("p1", "client1", "reject", ["bad hash"], "sig1")
        self.store.record_vote("p1", "client2", "reject", ["bad hash"], "sig2")
        record = self.store.get("p1")
        self.assertEqual(record["status"], "rejected")
        self.assertIsNone(record["certificate"])

    def test_stays_pending_when_outcome_still_possible(self):
        self.store.record_vote("p1", "client1", "reject", ["bad hash"], "sig1")
        record = self.store.get("p1")
        self.assertEqual(record["status"], "pending")
        self.assertNotIn("p1", {k: v for k, v in self.store.pending().items() if v["status"] != "pending"})

    def test_resolved_excludes_pending_proposals(self):
        self.assertEqual(self.store.resolved(), {})

    def test_resolved_includes_deployed_and_rejected_only(self):
        self.store.add("p2", {"name": "other-model"})
        self.store.record_vote("p1", "client1", "approve", ["ok"], "sig1")
        self.store.record_vote("p1", "client2", "approve", ["ok"], "sig2")
        self.store.record_vote("p1", "client3", "approve", ["ok"], "sig3")
        self.store.record_vote("p2", "client1", "reject", ["bad hash"], "sig1")
        self.store.record_vote("p2", "client2", "reject", ["bad hash"], "sig2")

        resolved = self.store.resolved()
        self.assertIn("p1", resolved)
        self.assertIn("p2", resolved)
        self.assertEqual(resolved["p1"]["status"], "deployed")
        self.assertEqual(resolved["p2"]["status"], "rejected")


class TestBuildCertificate(unittest.TestCase):
    def test_certificate_includes_only_approving_votes(self):
        votes = {
            "client1": {"vote": "approve", "reasons": ["ok"], "signature": "sig1"},
            "client2": {"vote": "approve", "reasons": ["ok"], "signature": "sig2"},
            "client3": {"vote": "reject", "reasons": ["bad"], "signature": "sig3"},
        }
        cert = build_certificate("p1", {"model_hash": "sha256:abc"}, votes, threshold=3)
        node_ids = {v["node_id"] for v in cert["approving_votes"]}
        self.assertEqual(node_ids, {"client1", "client2"})
        self.assertEqual(cert["proposal_id"], "p1")
        self.assertEqual(cert["type"], "model")
        self.assertEqual(cert["content_hash"], "sha256:abc")
        self.assertEqual(cert["threshold"], 3)
        self.assertTrue(cert["certificate_hash"].startswith("sha256:"))

    def test_certificate_binds_to_dataset_hash_for_dataset_proposals(self):
        votes = {"client1": {"vote": "approve", "reasons": ["ok"], "signature": "sig1"}}
        cert = build_certificate(
            "p2", {"type": "dataset", "dataset_hash": "sha256:def"}, votes, threshold=3
        )
        self.assertEqual(cert["type"], "dataset")
        self.assertEqual(cert["content_hash"], "sha256:def")


class TestBindingHash(unittest.TestCase):
    def test_model_proposal_binds_to_model_hash(self):
        self.assertEqual(binding_hash({"model_hash": "sha256:abc"}), "sha256:abc")

    def test_dataset_proposal_binds_to_dataset_hash(self):
        self.assertEqual(
            binding_hash({"type": "dataset", "dataset_hash": "sha256:def", "model_hash": None}),
            "sha256:def",
        )


if __name__ == "__main__":
    unittest.main()
