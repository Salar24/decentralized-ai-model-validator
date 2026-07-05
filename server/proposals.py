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

    def resolved(self) -> dict:
        return {
            pid: record
            for pid, record in self._proposals.items()
            if record["status"] != "pending"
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
