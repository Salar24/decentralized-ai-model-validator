import hashlib
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import validator


class FakeHTTPResponse:
    def __init__(self, content: bytes, status_code=200):
        self.content = content
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(f"HTTP {self.status_code}")


def sha256_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class TestModelArtifactHashCheck(unittest.TestCase):
    def setUp(self):
        self.original_get = validator.requests.get

    def tearDown(self):
        validator.requests.get = self.original_get

    def test_passes_when_fetched_content_matches_claimed_hash(self):
        content = b"fake model weights"
        validator.requests.get = lambda url, timeout=None: FakeHTTPResponse(content)
        proposal = {"model_url": "http://example/model.bin", "model_hash": sha256_of(content)}
        self.assertIsNone(validator._check_model_artifact_hash(proposal))

    def test_fails_when_fetched_content_does_not_match_claimed_hash(self):
        validator.requests.get = lambda url, timeout=None: FakeHTTPResponse(b"real content")
        proposal = {
            "model_url": "http://example/model.bin",
            "model_hash": sha256_of(b"a different blob entirely"),
        }
        reason = validator._check_model_artifact_hash(proposal)
        self.assertIsNotNone(reason)
        self.assertIn("does not match", reason)

    def test_fails_when_model_url_missing(self):
        reason = validator._check_model_artifact_hash({"model_hash": "sha256:" + "a" * 64})
        self.assertEqual(reason, "Missing model_url")

    def test_fails_when_fetch_raises(self):
        def raise_err(url, timeout=None):
            raise ConnectionError("boom")

        validator.requests.get = raise_err
        proposal = {"model_url": "http://example/model.bin", "model_hash": "sha256:" + "a" * 64}
        reason = validator._check_model_artifact_hash(proposal)
        self.assertIn("Could not fetch/hash model_url", reason)


class TestDatasetApprovedCheck(unittest.TestCase):
    def test_passes_when_name_and_hash_match_registry(self):
        proposal = {"dataset_name": "ImageNet", "dataset_hash": "sha256:" + "a" * 64}
        registry = {"ImageNet": "sha256:" + "a" * 64}
        self.assertIsNone(validator._check_dataset_approved(proposal, registry))

    def test_fails_when_dataset_not_in_registry(self):
        reason = validator._check_dataset_approved(
            {"dataset_name": "Unknown", "dataset_hash": "sha256:" + "a" * 64}, {}
        )
        self.assertIn("not in the approved dataset registry", reason)

    def test_fails_when_hash_does_not_match_registry_entry(self):
        proposal = {"dataset_name": "ImageNet", "dataset_hash": "sha256:" + "b" * 64}
        registry = {"ImageNet": "sha256:" + "a" * 64}
        reason = validator._check_dataset_approved(proposal, registry)
        self.assertIn("does not match the approved hash", reason)


class TestValidateDatasetProposal(unittest.TestCase):
    def setUp(self):
        self.original_get = validator.requests.get

    def tearDown(self):
        validator.requests.get = self.original_get

    def _dataset_proposal(self, content: bytes, **overrides):
        proposal = {
            "type": "dataset",
            "dataset_name": "ImageNet-2024-v3",
            "dataset_hash": sha256_of(content),
            "dataset_url": "http://example/dataset.bin",
            "_timestamp": time.time(),
        }
        proposal.update(overrides)
        return proposal

    def test_approves_when_content_matches_and_fresh(self):
        content = b"real dataset bytes"
        validator.requests.get = lambda url, timeout=None: FakeHTTPResponse(content)
        decision, reasons = validator.validate_dataset_proposal(self._dataset_proposal(content))
        self.assertEqual(decision, "approve")

    def test_rejects_when_content_does_not_match_hash(self):
        validator.requests.get = lambda url, timeout=None: FakeHTTPResponse(b"tampered bytes")
        proposal = self._dataset_proposal(b"real dataset bytes")
        decision, reasons = validator.validate_dataset_proposal(proposal)
        self.assertEqual(decision, "reject")
        self.assertTrue(any("does not match" in r for r in reasons))

    def test_rejects_when_stale(self):
        content = b"real dataset bytes"
        validator.requests.get = lambda url, timeout=None: FakeHTTPResponse(content)
        proposal = self._dataset_proposal(content, _timestamp=time.time() - 1000)
        decision, reasons = validator.validate_dataset_proposal(proposal)
        self.assertEqual(decision, "reject")
        self.assertTrue(any("too old" in r for r in reasons))

    def test_rejects_when_missing_fields(self):
        decision, reasons = validator.validate_dataset_proposal({"type": "dataset"})
        self.assertEqual(decision, "reject")
        self.assertTrue(any("Missing fields" in r for r in reasons))


class TestValidateProposalDispatch(unittest.TestCase):
    def setUp(self):
        self.original_get = validator.requests.get

    def tearDown(self):
        validator.requests.get = self.original_get

    def test_dispatches_to_dataset_validation(self):
        decision, reasons = validator.validate_proposal({"type": "dataset"}, {})
        self.assertEqual(decision, "reject")
        self.assertTrue(any("Missing fields" in r for r in reasons))

    def test_defaults_to_model_validation(self):
        validator.requests.get = lambda url, timeout=None: FakeHTTPResponse(b"x")
        proposal = {"training_env": {}, "metrics": {}}
        decision, reasons = validator.validate_proposal(proposal, {})
        self.assertEqual(decision, "reject")
        self.assertTrue(any("Missing fields" in r for r in reasons))


if __name__ == "__main__":
    unittest.main()
