"""Tests for provider plugin registry, payload normalization, and error detection."""

from pathlib import Path
import unittest

from benchmark.isolation import build_isolated_pr_payload
from providers import (
    QuotaExceededError,
    ReviewRequest,
    TransientProviderError,
    instantiate_adapter,
    load_provider_configs,
)


ROOT = Path(__file__).resolve().parents[1]


class ProviderAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.configs = load_provider_configs(ROOT / "providers.json")
        self.payload, _ = build_isolated_pr_payload(
            ROOT, "01", "code-only", "proofline", list(self.configs.keys())
        )

    def test_registry_loads_all_adapters(self) -> None:
        for name, cfg in self.configs.items():
            adapter = instantiate_adapter(cfg)
            self.assertEqual(adapter.config.name, name)

    def test_proofline_structured_payload_normalization(self) -> None:
        adapter = instantiate_adapter(self.configs["proofline"])
        req = ReviewRequest(run_id="r1", case_id="01", context="code-only", attempt=1, payload=self.payload)
        raw = {
            "pr_url": "https://github.com/org/bench-proofline/pull/10",
            "review_url": "https://github.com/org/bench-proofline/pull/10#pullrequestreview-1",
            "model": "proofline-v2",
            "findings": [
                {
                    "id": "pf-1",
                    "title": "Cursor drops ties",
                    "description": "scheduled_at < cursor skips equal scheduled_at rows",
                    "file": "reports.py",
                    "line": 44,
                    "severity": "high",
                    "url": "https://github.com/org/bench-proofline/pull/10#discussion_r99",
                }
            ],
        }
        norm = adapter.parse_raw_payload(raw, req)
        self.assertEqual(norm.pr_url, "https://github.com/org/bench-proofline/pull/10")
        self.assertEqual(norm.comment_urls, ["https://github.com/org/bench-proofline/pull/10#discussion_r99"])
        self.assertEqual(len(norm.findings), 1)
        self.assertEqual(norm.findings[0].severity, "high")

    def test_coderabbit_filters_walkthrough_and_nitpicks(self) -> None:
        adapter = instantiate_adapter(self.configs["coderabbit"])
        req = ReviewRequest(run_id="r1", case_id="01", context="code-only", attempt=1, payload=self.payload)
        raw = {
            "pr": {"html_url": "https://github.com/org/bench-coderabbit/pull/1"},
            "reviews": [
                {
                    "id": 10,
                    "html_url": "https://github.com/org/bench-coderabbit/pull/1#pullrequestreview-10",
                    "body": "<!-- walkthrough_start -->\nSummary by CodeRabbit\nWalkthrough...",
                }
            ],
            "review_comments": [
                {
                    "id": 20,
                    "path": "reports.py",
                    "line": 45,
                    "html_url": "https://github.com/org/bench-coderabbit/pull/1#discussion_r20",
                    "body": "⚠️ Potential issue: scheduled_at tie collision skips deliveries with same timestamp.",
                },
                {
                    "id": 21,
                    "path": "reports.py",
                    "line": 48,
                    "html_url": "https://github.com/org/bench-coderabbit/pull/1#discussion_r21",
                    "body": "🧹 Nitpick: format SQL string on multiple lines.",
                },
            ],
        }
        norm = adapter.parse_raw_payload(raw, req)
        self.assertEqual(len(norm.findings), 2)
        self.assertTrue(norm.findings[0].is_defect_claim)
        self.assertEqual(norm.findings[0].severity, "high")
        self.assertFalse(norm.findings[1].is_defect_claim)
        self.assertEqual(norm.findings[1].severity, "info")

    def test_quota_and_transient_error_detection(self) -> None:
        greptile = instantiate_adapter(self.configs["greptile"])
        with self.assertRaises(QuotaExceededError):
            greptile.check_payload_for_errors(
                {"http_status": 402, "error_message": "Starter credits exhausted"}
            )
        with self.assertRaises(TransientProviderError):
            greptile.check_payload_for_errors(
                {"http_status": 429, "error_message": "Rate limit exceeded, retry later"}
            )


if __name__ == "__main__":
    unittest.main()
