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
