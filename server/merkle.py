import hashlib
import json


class MerkleTree:
    def __init__(self):
        self.leaves = []

    def add(self, data: dict) -> str:
        leaf_hash = hashlib.sha256(
            json.dumps(data, sort_keys=True).encode()
        ).hexdigest()
        self.leaves.append({"data": data, "hash": leaf_hash})
        return leaf_hash

    def root(self) -> str | None:
        if not self.leaves:
            return None
        hashes = [leaf["hash"] for leaf in self.leaves]
        while len(hashes) > 1:
            if len(hashes) % 2 != 0:
                hashes.append(hashes[-1])
            hashes = [
                hashlib.sha256((hashes[i] + hashes[i + 1]).encode()).hexdigest()
                for i in range(0, len(hashes), 2)
            ]
        return hashes[0]

    def get_all(self) -> list:
        return self.leaves
