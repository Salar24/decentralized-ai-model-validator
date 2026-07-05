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
