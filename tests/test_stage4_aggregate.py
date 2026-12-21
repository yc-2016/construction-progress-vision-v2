import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cpv.domain.aggregate import aggregate


class Stage4AggregateTests(unittest.TestCase):
    @staticmethod
    def _sample(done, status="in_progress", tower="T1", before=4, total=10):
        return {
            "stages": [{
                "id": "structure",
                "status": status,
                "count_detail": [{
                    "tower_id": tower,
                    "done": done,
                    "before": before,
                    "inc": done - before,
                    "total": total,
                }],
            }],
        }

    def test_count_uses_low_median_and_recomputes_increment(self):
        merged, details = aggregate(
            [self._sample(6), self._sample(8), self._sample(7)],
            tower_ids={"T1"},
        )

        structure = merged["stages"][0]
        self.assertEqual(structure["count_detail"][0]["done"], 7)
        self.assertEqual(structure["count_detail"][0]["before"], 4)
        self.assertEqual(structure["count_detail"][0]["inc"], 3)
        self.assertEqual(details["agreement"]["structure:floors"], "T1 [6, 7, 8]")

    def test_disagreement_is_reported_for_wide_floor_range(self):
        _, details = aggregate(
            [self._sample(4), self._sample(8), self._sample(10)],
            tower_ids={"T1"},
        )

        self.assertIn("塔楼 T1 楼层判读范围为 4–10 层", details["review_reasons"])
        self.assertEqual(details["tower_samples"]["T1"]["floors"], [4, 8, 10])

    def test_missing_tower_ids_require_manual_review(self):
        samples = [{"stages": [{"id": "structure", "status": "done", "count": {"done": value}}]}
                   for value in (5, 6, 7)]

        merged, details = aggregate(samples, count_enabled=True)

        self.assertEqual(merged["stages"][0]["count"]["done"], 6)
        self.assertIsNone(merged["stages"][0]["count"]["inc"])
        self.assertIn("缺少可匹配的塔楼编号，请复核楼层与增量", details["review_reasons"])


if __name__ == "__main__":
    unittest.main()
