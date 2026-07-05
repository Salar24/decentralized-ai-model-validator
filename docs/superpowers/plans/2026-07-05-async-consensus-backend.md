# Async Human-in-the-Loop Consensus Backend Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the synchronous, fully-automatic consensus flow with async human-in-the-loop voting: proposals go pending, validators cast explicit votes informed by (but not bound to) automatic checks, quorum resolves with a bundled certificate, the Merkle log persists to disk, and every validator periodically cross-signs the root — then deploy all of it to the live 5-node cluster.

**Architecture:** The server becomes the single source of truth for in-flight proposals (`server/proposals.py`'s `ProposalStore`); validators poll it rather than receiving pushed copies. Casting a vote still goes through `client/app.py` (the only place holding this node's private key), which re-derives the automatic check's `reasons` itself rather than trusting the caller. A background thread on the server periodically ships the full Merkle leaf set to every validator, who independently recomputes the root and checks history is an unchanged prefix before signing (`client/merkle_verify.py`).

**Tech Stack:** Python 3, Flask, `cryptography` (RSA/SHA-256, already a dependency), `requests`, stdlib `unittest` for tests (no new test framework — matches the project's existing zero-extra-dependency style), `paramiko` for the deploy script (already installed locally this session).

## Global Constraints

- No timeout on pending proposals — copied verbatim from the spec's Goals: "no timeout, no auto-decision."
- Automatic checks are advisory only; a human's cast vote is what counts, copied from the spec's Goals.
- No new runtime dependencies on the 5 nodes beyond what's already installed (`flask`, `cryptography`, `requests`) — the spec's Non-goals rule out a scheme change or new infra.
- `client/app.py`'s new `/cast-vote` never accepts `reasons` from its caller — it always recomputes them itself, per the spec's Client changes section.
- Every module gets stdlib-`unittest` tests before being wired into Flask routes.

---

## Task 1: Merkle persistence + a reusable root-computation function

**Files:**
- Modify: `server/merkle.py` (currently 31 lines, no persistence)
- Test: `server/tests/test_merkle.py` (new)
- Create: `server/tests/__init__.py` (empty, new — makes `tests` a package for `python -m unittest`)

**Interfaces:**
- Produces: `MerkleTree(log_path: str | None = None)` — `log_path=None` behaves exactly as today (in-memory only); `add(data: dict) -> str` now also appends to `log_path` if set; `root() -> str | None` unchanged behavior; `get_all() -> list` unchanged; new `MerkleTree.compute_root(leaves: list) -> str | None` static method, used internally by `root()` and by Task 3's server routes.

- [ ] **Step 1: Write the failing tests**

Create `server/tests/__init__.py` (empty file).

Create `server/tests/test_merkle.py`:

```python
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from merkle import MerkleTree


class TestMerklePersistence(unittest.TestCase):
    def test_add_without_log_path_behaves_as_before(self):
        tree = MerkleTree()
        tree.add({"type": "proposal", "id": "1"})
        tree.add({"type": "decision", "id": "1"})
        self.assertEqual(len(tree.get_all()), 2)
        self.assertIsNotNone(tree.root())

    def test_add_with_log_path_persists_to_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "merkle_log.jsonl")
            tree = MerkleTree(log_path=log_path)
            tree.add({"type": "proposal", "id": "1"})
            tree.add({"type": "decision", "id": "1"})

            with open(log_path) as f:
                lines = [line for line in f if line.strip()]
            self.assertEqual(len(lines), 2)

    def test_restart_replays_log_and_matches_original_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "merkle_log.jsonl")
            original = MerkleTree(log_path=log_path)
            original.add({"type": "proposal", "id": "1"})
            original.add({"type": "decision", "id": "1"})
            original_root = original.root()

            restarted = MerkleTree(log_path=log_path)
            self.assertEqual(restarted.get_all(), original.get_all())
            self.assertEqual(restarted.root(), original_root)

    def test_compute_root_matches_instance_root(self):
        tree = MerkleTree()
        tree.add({"a": 1})
        tree.add({"b": 2})
        tree.add({"c": 3})
        self.assertEqual(MerkleTree.compute_root(tree.get_all()), tree.root())

    def test_compute_root_of_empty_leaves_is_none(self):
        self.assertIsNone(MerkleTree.compute_root([]))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd server && python -m unittest tests.test_merkle -v`
Expected: FAIL — `MerkleTree() takes no arguments` / `AttributeError: type object 'MerkleTree' has no attribute 'compute_root'`

- [ ] **Step 3: Write the implementation**

Replace `server/merkle.py` in full:

```python
import hashlib
import json
import os


class MerkleTree:
    def __init__(self, log_path: str | None = None):
        self.leaves = []
        self.log_path = log_path
        if self.log_path and os.path.exists(self.log_path):
            with open(self.log_path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        self.leaves.append(json.loads(line))

    def add(self, data: dict) -> str:
        leaf_hash = hashlib.sha256(
            json.dumps(data, sort_keys=True).encode()
        ).hexdigest()
        leaf = {"data": data, "hash": leaf_hash}
        self.leaves.append(leaf)
        if self.log_path:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(leaf, sort_keys=True) + "\n")
        return leaf_hash

    def root(self) -> str | None:
        return MerkleTree.compute_root(self.leaves)

    def get_all(self) -> list:
        return self.leaves

    @staticmethod
    def compute_root(leaves: list) -> str | None:
        """Recompute a root from an arbitrary leaves list. Used internally
        by root(), and by validators to independently verify a root the
        server claims during a Merkle sync."""
        if not leaves:
            return None
        hashes = [leaf["hash"] for leaf in leaves]
        while len(hashes) > 1:
            if len(hashes) % 2 != 0:
                hashes.append(hashes[-1])
            hashes = [
                hashlib.sha256((hashes[i] + hashes[i + 1]).encode()).hexdigest()
                for i in range(0, len(hashes), 2)
            ]
        return hashes[0]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd server && python -m unittest tests.test_merkle -v`
Expected: `Ran 5 tests ... OK`

- [ ] **Step 5: Commit**

```bash
git add server/merkle.py server/tests/__init__.py server/tests/test_merkle.py
git commit -m "feat: persist Merkle log to disk, add compute_root static method"
```

---

## Task 2: In-flight proposal store, early-exit resolution, and certificate bundling

**Files:**
- Create: `server/proposals.py`
- Test: `server/tests/test_proposals.py` (new)

**Interfaces:**
- Consumes: nothing from Task 1 (this module is pure state/logic, no crypto, no Merkle).
- Produces: `ProposalStore(total_validators: int, threshold: int)` with `add(proposal_id: str, proposal: dict) -> None`, `get(proposal_id: str) -> dict | None`, `pending() -> dict[str, dict]`, `record_vote(proposal_id: str, node_id: str, vote: str, reasons: list, signature: str) -> str` (returns one of `"recorded"`, `"unknown_proposal"`, `"not_pending"`, `"already_voted"`). Each stored record has shape `{"proposal": dict, "status": "pending"|"deployed"|"rejected", "votes": {node_id: {"vote":.., "reasons":.., "signature":..}}, "certificate": dict|None}`. Also produces module-level `build_certificate(proposal_id: str, proposal: dict, votes: dict, threshold: int) -> dict`, consumed directly by Task 3.

- [ ] **Step 1: Write the failing tests**

Create `server/tests/test_proposals.py`:

```python
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from proposals import ProposalStore, build_certificate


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
        self.assertEqual(cert["model_hash"], "sha256:abc")
        self.assertEqual(cert["threshold"], 3)
        self.assertTrue(cert["certificate_hash"].startswith("sha256:"))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd server && python -m unittest tests.test_proposals -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'proposals'`

- [ ] **Step 3: Write the implementation**

Create `server/proposals.py`:

```python
"""In-flight proposal store and quorum resolution logic.

Deliberately has no Flask, no crypto, and no I/O side effects (deploy.sh,
Merkle logging) — server/app.py owns those, so this module stays a pure
state machine that's trivial to unit test.
"""
import hashlib
import json
import time


class ProposalStore:
    def __init__(self, total_validators: int, threshold: int):
        self.total_validators = total_validators
        self.threshold = threshold
        self._proposals = {}

    def add(self, proposal_id: str, proposal: dict) -> None:
        self._proposals[proposal_id] = {
            "proposal": proposal,
            "status": "pending",
            "votes": {},
            "certificate": None,
        }

    def get(self, proposal_id: str) -> dict | None:
        return self._proposals.get(proposal_id)

    def pending(self) -> dict:
        return {
            pid: record
            for pid, record in self._proposals.items()
            if record["status"] == "pending"
        }

    def record_vote(
        self, proposal_id: str, node_id: str, vote: str, reasons: list, signature: str
    ) -> str:
        record = self._proposals.get(proposal_id)
        if record is None:
            return "unknown_proposal"
        if record["status"] != "pending":
            return "not_pending"
        if node_id in record["votes"]:
            return "already_voted"

        record["votes"][node_id] = {
            "vote": vote,
            "reasons": reasons,
            "signature": signature,
        }
        self._try_resolve(record, proposal_id)
        return "recorded"

    def _try_resolve(self, record: dict, proposal_id: str) -> None:
        votes = record["votes"]
        approvals = sum(1 for v in votes.values() if v["vote"] == "approve")
        remaining = self.total_validators - len(votes)

        if approvals >= self.threshold:
            record["status"] = "deployed"
            record["certificate"] = build_certificate(
                proposal_id, record["proposal"], votes, self.threshold
            )
        elif approvals + remaining < self.threshold:
            record["status"] = "rejected"


def build_certificate(proposal_id: str, proposal: dict, votes: dict, threshold: int) -> dict:
    approving_votes = [
        {"node_id": node_id, "signature": v["signature"]}
        for node_id, v in votes.items()
        if v["vote"] == "approve"
    ]
    bundle = {
        "proposal_id": proposal_id,
        "model_hash": proposal.get("model_hash"),
        "approving_votes": approving_votes,
        "threshold": threshold,
        "resolved_at": time.time(),
    }
    bundle_bytes = json.dumps(bundle, sort_keys=True).encode()
    bundle["certificate_hash"] = "sha256:" + hashlib.sha256(bundle_bytes).hexdigest()
    return bundle
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd server && python -m unittest tests.test_proposals -v`
Expected: `Ran 11 tests ... OK`

- [ ] **Step 5: Commit**

```bash
git add server/proposals.py server/tests/test_proposals.py
git commit -m "feat: add ProposalStore with early-exit resolution and certificate bundling"
```

---

## Task 3: Server routes — pending/cast-vote/proposal lookup, remove blocking broadcast, wire up periodic Merkle sync

**Files:**
- Modify: `server/app.py` (currently 152 lines)
- Modify: `server/config.py` (currently 10 lines)
- Test: `server/tests/keys_fixture.py` (new, shared RSA key-generation helper)
- Test: `server/tests/test_app.py` (new)

**Interfaces:**
- Consumes: `MerkleTree(log_path=...)` and `MerkleTree.compute_root` from Task 1; `ProposalStore`, `build_certificate` from Task 2.
- Produces: routes `POST /propose` (now returns `{"proposal_id", "status": "pending"}` immediately), `GET /pending`, `POST /cast-vote`, `GET /proposal/<proposal_id>`, `POST /merkle-sync` is sent **by** this module via `send_merkle_sync_tick()` (also exported for testing, called on a timer by `_merkle_sync_loop()`). `/validate` broadcast loop is removed entirely — nothing calls client `/validate` anymore.

- [ ] **Step 1: Write the failing tests**

Create `server/tests/keys_fixture.py`:

```python
"""Shared RSA key-generation helper for tests."""
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def generate_keypair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_key, private_pem, public_pem
```

Create `server/tests/test_app.py`:

```python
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

    def _cast_vote(self, proposal_id, node_id, vote, reasons=None):
        vote_data = json.dumps({"proposal_id": proposal_id, "vote": vote}, sort_keys=True).encode()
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd server && python -m unittest tests.test_app -v`
Expected: FAIL — routes like `/pending`, `/cast-vote` don't exist yet (404s / AttributeErrors on `app_module.ProposalStore`, `app_module.send_merkle_sync_tick`)

- [ ] **Step 3: Write the implementation**

Add to `server/config.py` (append these two lines):

```python
MERKLE_LOG_PATH        = "/home/server/app/merkle_log.jsonl"
MERKLE_SYNC_INTERVAL_S = 60
```

Replace `server/app.py` in full:

```python
import json
import os
import subprocess
import threading
import time
import uuid

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
from flask import Flask, jsonify, request

from config import (
    CLIENTS, KEY_DIR, MERKLE_LOG_PATH, MERKLE_SYNC_INTERVAL_S,
    NODE_ID, SERVER_PORT, THRESHOLD,
)
from merkle import MerkleTree
from proposals import ProposalStore

app    = Flask(__name__)
merkle = MerkleTree(log_path=MERKLE_LOG_PATH)
store  = ProposalStore(total_validators=len(CLIENTS), threshold=THRESHOLD)

DEPLOY_SCRIPT = os.path.expanduser("~/app/deploy.sh")


def _private_key():
    with open(os.path.join(KEY_DIR, "private.pem"), "rb") as f:
        return load_pem_private_key(f.read(), password=None)


def _public_keys():
    with open(os.path.join(KEY_DIR, "public_keys.json"), encoding="utf-8-sig") as f:
        return json.load(f)


def sign(data: bytes) -> str:
    return _private_key().sign(data, padding.PKCS1v15(), hashes.SHA256()).hex()


def verify(node_id: str, data: bytes, sig_hex: str) -> bool:
    try:
        pub_pem = _public_keys()[node_id].encode()
        load_pem_public_key(pub_pem).verify(
            bytes.fromhex(sig_hex), data, padding.PKCS1v15(), hashes.SHA256()
        )
        return True
    except Exception:
        return False


def run_deploy(proposal: dict) -> str:
    """Execute deploy.sh with proposal JSON as stdin. Returns stdout output."""
    if not os.path.exists(DEPLOY_SCRIPT):
        return "deploy.sh not found — skipped"
    try:
        result = subprocess.run(
            ["bash", DEPLOY_SCRIPT],
            input=json.dumps(proposal),
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result.stdout.strip() or result.stderr.strip() or "deploy.sh ran with no output"
    except Exception as e:
        return f"deploy error: {e}"


@app.route("/health")
def health():
    return jsonify({"node": NODE_ID, "status": "ok", "merkle_root": merkle.root()})


@app.route("/propose", methods=["POST"])
def propose():
    body        = request.get_json(force=True)
    proposer_id = body.get("proposer_id")
    proposal    = body.get("proposal")
    signature   = body.get("signature")

    if not all([proposer_id, proposal, signature]):
        return jsonify({"error": "Missing fields: proposer_id, proposal, signature"}), 400

    proposal_bytes = json.dumps(proposal, sort_keys=True).encode()
    if not verify(proposer_id, proposal_bytes, signature):
        return jsonify({"error": "Invalid proposer signature"}), 403

    proposal_id            = str(uuid.uuid4())
    proposal["_id"]        = proposal_id
    proposal["_proposer"]  = proposer_id
    proposal["_timestamp"] = time.time()

    store.add(proposal_id, proposal)

    merkle.add({"type": "proposal", "id": proposal_id, "proposer": proposer_id,
                "model": proposal.get("name"), "version": proposal.get("version")})

    return jsonify({"proposal_id": proposal_id, "status": "pending"})


@app.route("/pending")
def get_pending():
    return jsonify(store.pending())


@app.route("/proposal/<proposal_id>")
def get_proposal(proposal_id):
    record = store.get(proposal_id)
    if record is None:
        return jsonify({"error": "not found"}), 404
    return jsonify(record)


@app.route("/cast-vote", methods=["POST"])
def cast_vote():
    body        = request.get_json(force=True)
    node_id     = body.get("node_id")
    proposal_id = body.get("proposal_id")
    vote        = body.get("vote")
    reasons     = body.get("reasons", [])
    signature   = body.get("signature")

    if not all([node_id, proposal_id, vote, signature]):
        return jsonify({"error": "Missing node_id, proposal_id, vote, or signature"}), 400

    vote_data = json.dumps({"proposal_id": proposal_id, "vote": vote}, sort_keys=True).encode()
    if not verify(node_id, vote_data, signature):
        return jsonify({"error": "Invalid vote signature"}), 403

    result = store.record_vote(proposal_id, node_id, vote, reasons, signature)

    if result == "unknown_proposal":
        return jsonify({"error": "Unknown proposal_id"}), 404
    if result in ("not_pending", "already_voted"):
        return jsonify({"error": result}), 409

    record        = store.get(proposal_id)
    deploy_output = None

    if record["status"] == "deployed":
        deploy_output = run_deploy(record["proposal"])
        merkle.add({
            "type":        "decision",
            "proposal_id": proposal_id,
            "decision":    "deployed",
            "votes":       record["votes"],
            "certificate": record["certificate"],
        })
    elif record["status"] == "rejected":
        merkle.add({
            "type":        "decision",
            "proposal_id": proposal_id,
            "decision":    "rejected",
            "votes":       record["votes"],
        })

    return jsonify({
        "proposal_id":   proposal_id,
        "status":        record["status"],
        "votes":         record["votes"],
        "certificate":   record["certificate"],
        "deploy_output": deploy_output,
    })


@app.route("/merkle")
def get_merkle():
    return jsonify({"root": merkle.root(), "entries": merkle.get_all()})


def send_merkle_sync_tick():
    """One round of pushing the full current leaf set + root to every
    validator. Sending full state (not a delta) means a validator that
    missed one tick is fully caught up by the next — no retry logic
    needed. Separated from the sleep loop so it's independently testable."""
    payload = {"leaves": merkle.get_all(), "root": merkle.root()}
    for client_id, info in CLIENTS.items():
        try:
            requests.post(
                f"http://{info['ip']}:{info['port']}/merkle-sync",
                json=payload,
                timeout=30,
            )
        except Exception:
            pass


def _merkle_sync_loop():
    while True:
        time.sleep(MERKLE_SYNC_INTERVAL_S)
        send_merkle_sync_tick()


if __name__ == "__main__":
    threading.Thread(target=_merkle_sync_loop, daemon=True).start()
    app.run(host="0.0.0.0", port=SERVER_PORT)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd server && python -m unittest tests.test_app -v`
Expected: `Ran 8 tests ... OK`

Run the full server test suite to confirm nothing regressed:
Run: `cd server && python -m unittest discover tests -v`
Expected: `Ran 24 tests ... OK`

- [ ] **Step 5: Commit**

```bash
git add server/app.py server/config.py server/tests/keys_fixture.py server/tests/test_app.py
git commit -m "feat: async pending/cast-vote consensus flow, remove blocking broadcast loop"
```

---

## Task 4: Client-side Merkle verification (recompute, prefix-check, sign, persist)

**Files:**
- Create: `client/merkle_verify.py`
- Test: `client/tests/__init__.py` (empty, new)
- Test: `client/tests/test_merkle_verify.py` (new)

**Interfaces:**
- Produces: `MerkleVerifier(state_path: str, sign_fn: Callable[[bytes], str])` with `process_sync(leaves: list, claimed_root: str) -> dict` (returns `{"accepted": bool, "signature": str|None, "alert": str|None}`) and `status() -> dict` (returns `{"last_signed_root": str|None, "last_signed_at": float|None, "alert": str|None}`). Also produces module-level `compute_root(leaves: list) -> str | None` — a standalone copy of the same algorithm as `server/merkle.py`'s, duplicated deliberately because `client/` has no `merkle.py` today and is deployed as an independent directory (matches the existing duplication of `sign()`/`verify()` between `server/app.py` and `client/app.py`).
- Consumed by: Task 5's `client/app.py`.

- [ ] **Step 1: Write the failing tests**

Create `client/tests/__init__.py` (empty file).

Create `client/tests/test_merkle_verify.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd client && python -m unittest tests.test_merkle_verify -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'merkle_verify'`

- [ ] **Step 3: Write the implementation**

Create `client/merkle_verify.py`:

```python
"""Independent verification and cross-signing of the server's Merkle root.

Deliberately duplicates the small root-computation algorithm from
server/merkle.py rather than importing across the server/client directory
boundary — the two directories are deployed independently to different
machines, matching the existing duplication of sign()/verify() between
server/app.py and client/app.py.
"""
import hashlib
import json
import os
import time
from typing import Callable


def compute_root(leaves: list) -> str | None:
    if not leaves:
        return None
    hashes = [leaf["hash"] for leaf in leaves]
    while len(hashes) > 1:
        if len(hashes) % 2 != 0:
            hashes.append(hashes[-1])
        hashes = [
            hashlib.sha256((hashes[i] + hashes[i + 1]).encode()).hexdigest()
            for i in range(0, len(hashes), 2)
        ]
    return hashes[0]


class MerkleVerifier:
    def __init__(self, state_path: str, sign_fn: Callable[[bytes], str]):
        self.state_path = state_path
        self.sign_fn = sign_fn
        self.known_leaves = []
        self.last_signed_root = None
        self.last_signed_at = None
        self.alert = None
        self._load_state()

    def _load_state(self):
        if not os.path.exists(self.state_path):
            return
        with open(self.state_path, encoding="utf-8") as f:
            state = json.load(f)
        self.known_leaves     = state.get("known_leaves", [])
        self.last_signed_root = state.get("last_signed_root")
        self.last_signed_at   = state.get("last_signed_at")
        self.alert            = state.get("alert")

    def _save_state(self):
        state = {
            "known_leaves":     self.known_leaves,
            "last_signed_root": self.last_signed_root,
            "last_signed_at":   self.last_signed_at,
            "alert":            self.alert,
        }
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(state, f)

    def process_sync(self, leaves: list, claimed_root: str) -> dict:
        recomputed_root = compute_root(leaves)
        if recomputed_root != claimed_root:
            self.alert = (
                f"root mismatch: server claimed {claimed_root}, "
                f"recomputed {recomputed_root}"
            )
            self._save_state()
            return {"accepted": False, "signature": None, "alert": self.alert}

        if leaves[: len(self.known_leaves)] != self.known_leaves:
            self.alert = (
                "history mismatch: previously seen leaves are not an "
                "unchanged prefix of the new leaves"
            )
            self._save_state()
            return {"accepted": False, "signature": None, "alert": self.alert}

        signature = self.sign_fn(claimed_root.encode())
        self.known_leaves     = leaves
        self.last_signed_root = claimed_root
        self.last_signed_at   = time.time()
        self.alert            = None
        self._save_state()
        return {"accepted": True, "signature": signature, "alert": None}

    def status(self) -> dict:
        return {
            "last_signed_root": self.last_signed_root,
            "last_signed_at":   self.last_signed_at,
            "alert":            self.alert,
        }
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd client && python -m unittest tests.test_merkle_verify -v`
Expected: `Ran 7 tests ... OK`

- [ ] **Step 5: Commit**

```bash
git add client/merkle_verify.py client/tests/__init__.py client/tests/test_merkle_verify.py
git commit -m "feat: add independent Merkle root verification and cross-signing for validators"
```

---

## Task 5: Client routes — cast-vote (re-derives reasons itself), merkle-sync, integrity-status; remove dead /validate

**Files:**
- Modify: `client/app.py` (currently 98 lines)
- Modify: `client/config.py` (currently 9 lines)
- Test: `client/tests/keys_fixture.py` (new — same content as `server/tests/keys_fixture.py`, duplicated per the directory-independence convention already established)
- Test: `client/tests/test_app.py` (new)

**Interfaces:**
- Consumes: `MerkleVerifier` from Task 4; `validate_proposal` from the existing `client/validator.py` (unchanged).
- Produces: routes `POST /cast-vote` (local, port 5001 — takes `{proposal_id, vote}`, fetches the proposal from the server, recomputes `reasons` itself, signs, forwards to the server's `/cast-vote`), `POST /merkle-sync` (receives `{leaves, root}` from the server, delegates to `MerkleVerifier.process_sync`), `GET /integrity-status` (delegates to `MerkleVerifier.status`). The old `/validate` route is deleted — nothing calls it anymore now that the server no longer broadcasts.

- [ ] **Step 1: Write the failing tests**

Create `client/tests/keys_fixture.py` (identical content to `server/tests/keys_fixture.py`):

```python
"""Shared RSA key-generation helper for tests."""
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def generate_keypair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_key, private_pem, public_pem
```

Create `client/tests/test_app.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd client && python -m unittest tests.test_app -v`
Expected: FAIL — `/cast-vote`, `/merkle-sync`, `/integrity-status` don't exist yet (404s), and `/validate` still exists (so `test_validate_route_removed` fails differently, expecting 404 but getting 400)

- [ ] **Step 3: Write the implementation**

Add to `client/config.py` (append this line):

```python
MERKLE_STATE_PATH = os.path.expanduser("~/app/merkle_verify_state.json")
```

Replace `client/app.py` in full:

```python
import json
import os

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
from flask import Flask, jsonify, request

from config import CLIENT_PORT, KEY_DIR, MERKLE_STATE_PATH, NODE_ID, SERVER_IP, SERVER_PORT
from merkle_verify import MerkleVerifier
from validator import validate_proposal

app = Flask(__name__)


def _private_key():
    with open(os.path.join(KEY_DIR, "private.pem"), "rb") as f:
        return load_pem_private_key(f.read(), password=None)


def _public_keys():
    with open(os.path.join(KEY_DIR, "public_keys.json"), encoding="utf-8-sig") as f:
        return json.load(f)


def sign(data: bytes) -> str:
    return _private_key().sign(data, padding.PKCS1v15(), hashes.SHA256()).hex()


def verify(node_id: str, data: bytes, sig_hex: str) -> bool:
    try:
        pub_pem = _public_keys()[node_id].encode()
        load_pem_public_key(pub_pem).verify(
            bytes.fromhex(sig_hex), data, padding.PKCS1v15(), hashes.SHA256()
        )
        return True
    except Exception:
        return False


verifier = MerkleVerifier(MERKLE_STATE_PATH, sign_fn=sign)


@app.route("/health")
def health():
    return jsonify({"node": NODE_ID, "status": "ok"})


@app.route("/propose", methods=["POST"])
def propose():
    """Submit a proposal to the server on behalf of this client."""
    body     = request.get_json(force=True)
    proposal = body.get("proposal")

    if not proposal:
        return jsonify({"error": "Missing proposal"}), 400

    proposal_bytes = json.dumps(proposal, sort_keys=True).encode()
    signature      = sign(proposal_bytes)

    try:
        resp = requests.post(
            f"http://{SERVER_IP}:{SERVER_PORT}/propose",
            json={"proposer_id": NODE_ID, "proposal": proposal, "signature": signature},
            timeout=60,
        )
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502


@app.route("/cast-vote", methods=["POST"])
def cast_vote():
    """Human clicks Approve/Reject in the dashboard, which calls this.
    Deliberately ignores any `reasons` the caller supplies — the dashboard
    is just a UI, not a trust boundary for what gets recorded as the
    automatic check's findings, so this re-derives them fresh."""
    body        = request.get_json(force=True)
    proposal_id = body.get("proposal_id")
    vote        = body.get("vote")

    if not proposal_id or vote not in ("approve", "reject"):
        return jsonify({"error": "Missing proposal_id or invalid vote"}), 400

    try:
        proposal_resp = requests.get(
            f"http://{SERVER_IP}:{SERVER_PORT}/proposal/{proposal_id}", timeout=30
        )
    except Exception as exc:
        return jsonify({"error": f"Could not reach server: {exc}"}), 502

    if proposal_resp.status_code != 200:
        return jsonify({"error": "Proposal not found on server"}), 404

    proposal = proposal_resp.json()["proposal"]
    _, reasons = validate_proposal(proposal, _public_keys())

    vote_data = json.dumps({"proposal_id": proposal_id, "vote": vote}, sort_keys=True).encode()
    signature = sign(vote_data)

    try:
        server_resp = requests.post(
            f"http://{SERVER_IP}:{SERVER_PORT}/cast-vote",
            json={
                "node_id":     NODE_ID,
                "proposal_id": proposal_id,
                "vote":        vote,
                "reasons":     reasons,
                "signature":   signature,
            },
            timeout=30,
        )
        return jsonify(server_resp.json()), server_resp.status_code
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502


@app.route("/merkle-sync", methods=["POST"])
def merkle_sync():
    body   = request.get_json(force=True)
    leaves = body.get("leaves")
    root   = body.get("root")

    if leaves is None or root is None:
        return jsonify({"error": "Missing leaves or root"}), 400

    result = verifier.process_sync(leaves, root)
    return jsonify(result)


@app.route("/integrity-status")
def integrity_status():
    return jsonify(verifier.status())


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=CLIENT_PORT)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd client && python -m unittest tests.test_app -v`
Expected: `Ran 5 tests ... OK`

Run the full client test suite to confirm nothing regressed:
Run: `cd client && python -m unittest discover tests -v`
Expected: `Ran 12 tests ... OK`

- [ ] **Step 5: Commit**

```bash
git add client/app.py client/config.py client/tests/keys_fixture.py client/tests/test_app.py
git commit -m "feat: add client cast-vote/merkle-sync/integrity-status routes, remove dead /validate"
```

---

## Task 6: Reusable cluster deploy script

**Files:**
- Create: `deploy_cluster.py` (repo root)
- Create: `cluster_nodes.example.json` (repo root, committed — placeholder template)
- Modify: `.gitignore` (add `cluster_nodes.json`, the real-data file, alongside the
  existing `SENSITIVE_NOTES.md`/`public_keys.json`/`*.pem` entries)

**Interfaces:**
- Consumes: a gitignored `cluster_nodes.json` at the repo root (real IPs/users/app
  dirs — same sensitivity class as `SENSITIVE_NOTES.md`, never committed) and the
  `CLUSTER_PASSWORD` environment variable (never hardcoded).
- Produces: a CLI runnable as `python deploy_cluster.py`, reusable for this and
  every future change.

Real node IPs must never land in a committed file — `SENSITIVE_NOTES.md` is
gitignored specifically to keep them out of git, and `server/config.py` /
`client/config.py` only ever hold placeholders in the repo, with real values filled
in per-node at deploy time. `deploy_cluster.py` follows the same rule: it reads
addresses from gitignored `cluster_nodes.json` rather than hardcoding them. The
committed `cluster_nodes.example.json` documents the shape with placeholders, the
same way `server/config.py` uses `CLIENT1_IP` placeholders today.

There's no meaningful "failing test" for a deploy script whose job is talking to real remote servers — the verification for this task is a real, live dry run against the actual 5-node cluster, which doubles as Task 7's first step.

- [ ] **Step 1: Write the example config and update .gitignore**

Create `cluster_nodes.example.json`:

```json
{
  "server":  {"ip": "SERVER_IP",  "user": "server",  "app_dir": "/home/server/app"},
  "client1": {"ip": "CLIENT1_IP", "user": "client1", "app_dir": "/home/client1/app"},
  "client2": {"ip": "CLIENT2_IP", "user": "client2", "app_dir": "/home/client2/app"},
  "client3": {"ip": "CLIENT3_IP", "user": "client3", "app_dir": "/home/client3/app"},
  "client4": {"ip": "CLIENT4_IP", "user": "client4", "app_dir": "/home/client4/app"}
}
```

Add `cluster_nodes.json` to `.gitignore`, in the same "Sensitive — credentials and
keys" section as the existing `SENSITIVE_NOTES.md`/`public_keys.json` entries.

The real `cluster_nodes.json` (filled in with actual IPs from `SENSITIVE_NOTES.md`)
is created separately by whoever has access to that file — not part of this task's
commit, since it must never be checked into git.

- [ ] **Step 2: Write the script**

Create `deploy_cluster.py`:

```python
"""Reusable deploy script for the 5-node validator cluster.

Usage:
    CLUSTER_PASSWORD=... python deploy_cluster.py

Uploads the current server/ and client/ code plus public_keys.json to all
5 nodes and restarts each Flask process. Reads the password from the
CLUSTER_PASSWORD environment variable, and node addresses from a gitignored
cluster_nodes.json (see cluster_nodes.example.json for the shape) — neither
is ever hardcoded here, so this script is safe to commit even though the
cluster itself is credentialed via SENSITIVE_NOTES.md (also gitignored).
"""
import json
import os
import sys
import time

import paramiko

PW = os.environ.get("CLUSTER_PASSWORD")
if not PW:
    print("Set CLUSTER_PASSWORD in the environment before running this script.")
    sys.exit(1)

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
NODES_CONFIG_PATH = os.path.join(REPO_ROOT, "cluster_nodes.json")

if not os.path.exists(NODES_CONFIG_PATH):
    print(
        f"Missing {NODES_CONFIG_PATH}. Copy cluster_nodes.example.json to "
        "cluster_nodes.json and fill in real IPs (see SENSITIVE_NOTES.md)."
    )
    sys.exit(1)

with open(NODES_CONFIG_PATH) as f:
    NODE_ADDRESSES = json.load(f)

SERVER_FILES = {
    "server/app.py": "app.py",
    "server/config.py": "config.py",
    "server/merkle.py": "merkle.py",
    "server/proposals.py": "proposals.py",
    "server/deploy.sh": "deploy.sh",
}
CLIENT_FILES = {
    "client/app.py": "app.py",
    "client/config.py": "config.py",
    "client/merkle_verify.py": "merkle_verify.py",
    "client/validator.py": "validator.py",
}

NODES = []
for name, address in NODE_ADDRESSES.items():
    is_server = name == "server"
    NODES.append({
        "name": name,
        "ip": address["ip"],
        "user": address["user"],
        "app_dir": address["app_dir"],
        "files": SERVER_FILES if is_server else CLIENT_FILES,
        "port": 5000 if is_server else 5001,
    })


def deploy_node(node: dict) -> None:
    print(f"--- {node['name']} ---")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(node["ip"], username=node["user"], password=PW, timeout=15)

    sftp = client.open_sftp()
    for local_rel, remote_name in node["files"].items():
        local_path = os.path.join(REPO_ROOT, local_rel.replace("/", os.sep))
        sftp.put(local_path, f"{node['app_dir']}/{remote_name}")
        print(f"  uploaded {remote_name}")
    sftp.put(os.path.join(REPO_ROOT, "public_keys.json"), f"{node['app_dir']}/keys/public_keys.json")
    sftp.close()

    def run(cmd, timeout=20):
        _, stdout, stderr = client.exec_command(cmd, timeout=timeout)
        return (stdout.read().decode(errors="replace") + stderr.read().decode(errors="replace")).strip()

    run("pkill -f 'python3 app.py'; fuser -k %d/tcp 2>/dev/null; true" % node["port"])
    time.sleep(1)

    if node["name"] == "server":
        launch = (
            f"cd {node['app_dir']} && "
            "bash -c './venv/bin/python3 app.py </dev/null >>server.log 2>&1 &'; "
            "sleep 1; echo LAUNCHED"
        )
    else:
        launch = (
            f"cd {node['app_dir']} && export NODE_ID={node['name']} && "
            f"bash -c 'NODE_ID={node['name']} ./venv/bin/python3 app.py "
            "</dev/null >>client.log 2>&1 &'; sleep 1; echo LAUNCHED"
        )
    print("  ", run(launch))

    time.sleep(1)
    health = run(f"curl -s -m 5 http://127.0.0.1:{node['port']}/health")
    print("  health:", health)
    client.close()


if __name__ == "__main__":
    for node in NODES:
        deploy_node(node)
    print("done")
```

- [ ] **Step 3: Commit**

```bash
git add deploy_cluster.py cluster_nodes.example.json .gitignore
git commit -m "feat: add reusable paramiko-based cluster deploy script"
```

Do not add `cluster_nodes.json` itself — it must stay untracked, matching
`SENSITIVE_NOTES.md`.

---

## Task 7: Deploy to the live cluster and verify end-to-end

**Files:** none created — this task exercises Tasks 1–6 against the real 5 nodes.

- [ ] **Step 1: Deploy**

Run: `CLUSTER_PASSWORD='<the password from SENSITIVE_NOTES.md>' python deploy_cluster.py`
Expected: every node prints `LAUNCHED` and a `health` line with `{"status": "ok", ...}`.

- [ ] **Step 2: Submit a real proposal and confirm it's pending**

Run (from any machine that can reach the server, e.g. via SSH to client1 as in earlier sessions): a `POST /propose` through client1's `/propose` route with a real signed proposal (same shape `test_proposal.py` already builds), then `GET http://<server-ip>:5000/pending` and confirm the new `proposal_id` appears with `"status": "pending"`.

- [ ] **Step 3: Cast votes and confirm the deploy path**

`POST /cast-vote` on 3 of the 4 clients' local `:5001/cast-vote` with `{"proposal_id": "<id>", "vote": "approve"}` for a proposal that passes the automatic checks. Confirm the 3rd call's response shows `"status": "deployed"`, a non-null `"certificate"` with 3 entries in `approving_votes`, and `deploy_output` shows `deploy.sh` ran.

- [ ] **Step 4: Confirm the reject path resolves early**

Submit a second proposal with accuracy below threshold. Cast `"reject"` votes from only 2 clients. Confirm the response after the 2nd vote already shows `"status": "rejected"` — the 3rd and 4th clients were never needed.

- [ ] **Step 5: Confirm Merkle persistence survives a restart**

SSH to the server, note the current `GET /merkle` root, restart the server process (same technique as Task 1's design called for — kill and relaunch via `deploy_cluster.py` or a manual `pkill`+relaunch), then `GET /merkle` again and confirm the root is unchanged and both proposals from Steps 2–4 are still present in `entries`.

- [ ] **Step 6: Confirm Merkle sync and cross-signing**

Wait at least `MERKLE_SYNC_INTERVAL_S` (60s) after Step 5's restart, then `GET http://<a-client-ip>:5001/integrity-status` on each of the 4 clients and confirm `last_signed_root` matches the server's current `GET /merkle` root and `alert` is `null` on all 4.

- [ ] **Step 7: Confirm tamper detection actually triggers**

On one client (e.g. client1), directly `POST` a fabricated `/merkle-sync` payload that doesn't match its real history — e.g. reuse the real current leaves but change one entry's `"data"` field before recomputing a (self-consistent but historically-wrong) root, simulating what a compromised server might send:

```bash
curl -s -X POST http://<client1-ip>:5001/merkle-sync \
  -H "Content-Type: application/json" \
  -d '{"leaves": [{"data": {"type": "proposal", "id": "tampered"}, "hash": "0000000000000000000000000000000000000000000000000000000000000000"}], "root": "0000000000000000000000000000000000000000000000000000000000000000"}'
```

Expected: `{"accepted": false, "signature": null, "alert": "root mismatch: ..."}`. Then `GET http://<client1-ip>:5001/integrity-status` and confirm `alert` is now non-null and `last_signed_root` still shows the last *good* root from Step 6 — proving a bad sync doesn't overwrite good history, and is visibly flagged rather than silently accepted.
