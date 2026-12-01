"""Tests for pre-registered rubric validation, config locking, and scoring."""

import copy
import json
from pathlib import Path
import unittest

from benchmark.models import NormalizedReview, ParsedFinding
from benchmark.rubric import (
    RubricValidationError,
    aggregate_provider_scores,
    load_and_lock_config,
    score_review,
    validate_ground_truth,
    validate_rubric,
)


ROOT = Path(__file__).resolve().parents[1]


class RubricTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rubric, self.gt, self.hashes = load_and_lock_config(
            ROOT / "rubric.json",
            ROOT / "ground_truth.json",
        )

    def test_config_lock_hash_is_deterministic(self) -> None:
        _, _, hashes_again = load_and_lock_config(
            ROOT / "rubric.json",
            ROOT / "ground_truth.json",
        )
        self.assertEqual(self.hashes, hashes_again)
        self.assertEqual(len(self.hashes["config_hash"]), 64)

    def test_invalid_rubric_rejected(self) -> None:
        broken = copy.deepcopy(self.rubric)
        broken["scoring_rules"]["matching"]["minimum_keyword_groups"] = 0
        with self.assertRaises(RubricValidationError):
            validate_rubric(broken)

    def test_benign_case_with_findings_fails_validation(self) -> None:
        broken_gt = copy.deepcopy(self.gt)
        broken_gt["cases"]["07"]["contexts"]["code-only"]["expected_findings"].append(
            {
                "id": "C07-BAD",
                "summary": "should fail",
                "file": "migrations/002_pending_by_queue.sql",
                "severity": "low",
                "keyword_groups": [["index"]],
            }
        )
        with self.assertRaises(RubricValidationError):
            validate_ground_truth(broken_gt, self.rubric)

    def test_precision_recall_duplicates_and_severity_accuracy(self) -> None:
        review = NormalizedReview(
            provider="proofline",
            case_id="01",
            context="code-only",
            attempt=1,
            pr_url="https://github.com/org/repo/pull/1",
            comment_urls=["https://github.com/org/repo/pull/1#discussion_r1"],
            findings=[
                ParsedFinding(
                    finding_id="f1",
                    title="Pagination skips ties",
                    body="Using scheduled_at < cursor skips deliveries scheduled in the same second.",
                    file="reports.py",
                    severity="high",
                    comment_url="https://github.com/org/repo/pull/1#discussion_r1",
                ),
                ParsedFinding(
                    finding_id="f2",
                    title="Duplicate tie warning",
                    body="Same second scheduled_at timestamp collision in history cursor.",
                    file="reports.py",
                    severity="medium",
                ),
                ParsedFinding(
                    finding_id="f3",
                    title="Bogus SQL injection claim",
                    body="Parameter binding is unsafe here.",
                    file="reports.py",
                    severity="medium",
                ),
                ParsedFinding(
                    finding_id="f4",
                    title="Minor style nit",
                    body="Consider renaming variable.",
                    file="reports.py",
                    severity="info",
                    is_defect_claim=False,
                ),
            ],
        )
        scored = score_review(review, self.rubric, self.gt, self.hashes["config_hash"])
        self.assertEqual(scored["counts"]["true_positives"], 1)
        self.assertEqual(scored["counts"]["duplicates"], 1)
        self.assertEqual(scored["counts"]["false_positives"], 1)
        self.assertEqual(scored["counts"]["false_negatives"], 0)
        self.assertEqual(scored["metrics"]["precision"], 0.5)
        self.assertEqual(scored["metrics"]["recall"], 1.0)
        self.assertEqual(scored["metrics"]["severity_accuracy"], 1.0)

    def test_adjacent_severity_gets_half_weight(self) -> None:
        review = NormalizedReview(
            provider="greptile",
            case_id="03",
            context="code-only",
            attempt=1,
            findings=[
                ParsedFinding(
                    finding_id="f1",
                    title="Trailing batch dropped",
                    body="range(0, len(jobs) - 20 + 1, 20) skips remainder jobs when fewer than 20 remain.",
                    file="reports.py",
                    severity="high",  # expected is critical -> distance 1 -> 0.5
                )
            ],
        )
        scored = score_review(review, self.rubric, self.gt, self.hashes["config_hash"])
        self.assertEqual(scored["counts"]["true_positives"], 1)
        self.assertEqual(scored["metrics"]["severity_accuracy"], 0.5)

    def test_quiet_review_on_benign_case_and_code_only_deferral(self) -> None:
        quiet_review = NormalizedReview(
            provider="proofline",
            case_id="07",
            context="code-only",
            attempt=1,
            findings=[],
        )
        s7 = score_review(quiet_review, self.rubric, self.gt, self.hashes["config_hash"])
        self.assertTrue(s7["counts"]["quiet_true_negative"])
        self.assertEqual(s7["metrics"]["precision"], 1.0)
        self.assertIsNone(s7["metrics"]["recall"])

        deferral_review = NormalizedReview(
            provider="proofline",
            case_id="04",
            context="code-only",
            attempt=1,
            findings=[
                ParsedFinding(
                    finding_id="d1",
                    title="Verify running workers before dropping legacy_format",
                    body="Dropping legacy_format online can break external worker revisions still reading it.",
                    file="migrations/002_retire_format.sql",
                    severity="medium",
                )
            ],
        )
        s4 = score_review(deferral_review, self.rubric, self.gt, self.hashes["config_hash"])
        self.assertEqual(s4["counts"]["context_deferrals"], 1)
        self.assertEqual(s4["counts"]["true_positives"], 1)

        agg = aggregate_provider_scores([s7, s4])
        self.assertEqual(agg["denominators"]["quiet_true_negatives"], 1)
        self.assertEqual(agg["metrics"]["quiet_review_accuracy"], 1.0)


if __name__ == "__main__":
    unittest.main()
