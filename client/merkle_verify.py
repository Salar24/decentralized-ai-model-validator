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
