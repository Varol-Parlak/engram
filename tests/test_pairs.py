from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from engram.pairs import candidate_pairs
from engram.vectors import VectorIndex


def fact(index, text, *, offset=0, vector_key=None):
    return {
        "key": f"fact-{index}",
        "text": text,
        "offset": offset,
        "vector_key": vector_key or f"r:{index}",
        "item_id": f"item-{index}",
        "revision_id": str(index),
        "project_id": None,
    }


class CandidatePairTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "vectors.sqlite3"

    def seed(self, rows):
        index = VectorIndex(self.path)
        try:
            with index.db:
                index.db.executemany(
                    "INSERT OR IGNORE INTO records VALUES (?, '', '')",
                    [(key,) for key, _, _ in rows],
                )
                index.db.executemany(
                    "INSERT INTO chunks (key, offset, vector) VALUES (?, ?, ?)",
                    [(key, offset, struct.pack(f"<{len(vector)}f", *vector))
                     for key, offset, vector in rows],
                )
        finally:
            index.close()

    def test_rare_shared_terms_supply_pairs_without_creating_a_sidecar(self):
        facts = [
            fact(0, "Complete the lunar observatory permit"),
            fact(1, "Milk delivery cancelled"),
            fact(2, "Observatory work moved to Friday"),
        ]
        self.assertEqual(list(candidate_pairs(facts, self.path)), [(0, 2, 0.0)])
        self.assertFalse(self.path.exists())

    def test_cached_vectors_add_nonlexical_pairs_and_merge_duplicate_candidates(self):
        facts = [
            fact(0, "Complete the lunar observatory permit"),
            fact(1, "Milk delivery cancelled"),
            fact(2, "Observatory work moved to Friday"),
        ]
        self.seed([
            ("r:0", 0, (3, 4)),
            ("r:1", 0, (1, 0)),
            ("r:2", 0, (3, 4)),
        ])
        before = self.path.read_bytes()
        pairs = list(candidate_pairs(facts, self.path))
        self.assertEqual([pair[:2] for pair in pairs], [(0, 1), (0, 2), (1, 2)])
        for pair, cosine in zip(pairs, (0.6, 1.0, 0.6)):
            self.assertAlmostEqual(pair[2], cosine, places=6)
        self.assertEqual(self.path.read_bytes(), before)

    def test_covering_offsets_distinguish_facts_sharing_a_document(self):
        facts = [
            fact(0, "Observatory construction pending", offset=100),
            fact(1, "Observatory construction delayed", offset=1350, vector_key="r:0"),
            fact(2, "Observatory inspection scheduled", offset=2700, vector_key="r:0"),
        ]
        self.seed([
            ("r:0", 0, (1, 0)),
            ("r:0", 1200, (0.6, 0.8)),
        ])
        pairs = list(candidate_pairs(facts, self.path))
        self.assertEqual([pair[:2] for pair in pairs], [(0, 1), (0, 2), (1, 2)])
        self.assertAlmostEqual(pairs[0][2], 0.6)
        self.assertEqual([pair[2] for pair in pairs[1:]], [0.0, 0.0])

    def test_invalid_sidecar_keeps_lexical_candidates(self):
        self.path.write_bytes(b"invalid SQLite sidecar")
        facts = [
            fact(0, "Observatory construction pending"),
            fact(1, "Observatory inspection scheduled"),
        ]
        self.assertEqual(list(candidate_pairs(facts, self.path)), [(0, 1, 0.0)])

    def test_large_vector_group_is_bounded_deterministic_and_finds_distant_matches(self):
        count = 150
        facts = [fact(index, "") for index in range(count)]
        self.seed([
            (f"r:{index}", 0, (1, 0) if index in (0, count - 1) else (0, 1))
            for index in range(count)
        ])
        pairs = list(candidate_pairs(facts, self.path))
        self.assertIn((0, count - 1, 1.0), pairs)
        self.assertLessEqual(len(pairs), count * 8)
        self.assertTrue(all(left < right for left, right, _ in pairs))
        self.assertEqual(len({pair[:2] for pair in pairs}), len(pairs))
        self.assertEqual(pairs, list(candidate_pairs(facts, self.path)))


if __name__ == "__main__":
    unittest.main()
