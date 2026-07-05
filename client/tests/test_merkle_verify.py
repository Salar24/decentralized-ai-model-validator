import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from merkle_verify import MerkleVerifier, compute_root


def make_leaf(data: dict) -> dict:
    import hashlib
    import json
    leaf_hash = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return {"data": data, "hash": leaf_hash}


class TestMerkleVerify(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.state_path = os.path.join(self.tmp_dir.name, "state.json")
        self.signed = []
        self.verifier = MerkleVerifier(
            self.state_path, sign_fn=lambda data: self._fake_sign(data)
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _fake_sign(self, data: bytes) -> str:
        self.signed.append(data)
        return "fake-signature"

    def test_accepts_valid_first_sync(self):
        leaves = [make_leaf({"a": 1}), make_leaf({"b": 2})]
        root = compute_root(leaves)
        result = self.verifier.process_sync(leaves, root)
        self.assertTrue(result["accepted"])
        self.assertEqual(result["signature"], "fake-signature")
        self.assertIsNone(result["alert"])

    def test_rejects_root_that_does_not_match_leaves(self):
        leaves = [make_leaf({"a": 1})]
        result = self.verifier.process_sync(leaves, "not-the-real-root")
        self.assertFalse(result["accepted"])
        self.assertIn("root mismatch", result["alert"])
        self.assertEqual(self.signed, [])

    def test_accepts_append_only_continuation(self):
        first = [make_leaf({"a": 1})]
        self.verifier.process_sync(first, compute_root(first))

        second = first + [make_leaf({"b": 2})]
        result = self.verifier.process_sync(second, compute_root(second))
        self.assertTrue(result["accepted"])

    def test_rejects_rewritten_history(self):
        first = [make_leaf({"a": 1}), make_leaf({"b": 2})]
        self.verifier.process_sync(first, compute_root(first))

        tampered = [make_leaf({"a": 1}), make_leaf({"b": "TAMPERED"})]
        result = self.verifier.process_sync(tampered, compute_root(tampered))
        self.assertFalse(result["accepted"])
        self.assertIn("history mismatch", result["alert"])

    def test_status_reflects_last_accepted_sync(self):
        leaves = [make_leaf({"a": 1})]
        root = compute_root(leaves)
        self.verifier.process_sync(leaves, root)
        status = self.verifier.status()
        self.assertEqual(status["last_signed_root"], root)
        self.assertIsNone(status["alert"])

    def test_state_persists_across_new_instance(self):
        leaves = [make_leaf({"a": 1})]
        root = compute_root(leaves)
        self.verifier.process_sync(leaves, root)

        reloaded = MerkleVerifier(self.state_path, sign_fn=lambda data: "unused")
        self.assertEqual(reloaded.status()["last_signed_root"], root)

    def test_failed_sync_does_not_overwrite_last_good_state(self):
        good = [make_leaf({"a": 1})]
        self.verifier.process_sync(good, compute_root(good))

        self.verifier.process_sync([make_leaf({"x": "bad"})], "wrong-root")

        status = self.verifier.status()
        self.assertEqual(status["last_signed_root"], compute_root(good))
        self.assertIsNotNone(status["alert"])


if __name__ == "__main__":
    unittest.main()
