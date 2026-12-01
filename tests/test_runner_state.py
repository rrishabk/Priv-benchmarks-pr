"""Tests for crash-safe state, --resume, exponential backoff, quota-halt, and artifact traceability."""

import json
from pathlib import Path
import tempfile
import unittest

from benchmark.models import AttemptStatus, NormalizedReview, ParsedFinding
from benchmark.runner import rescore_run, run_benchmark
from providers.base import (
    ProviderConfig,
    ProviderTimeoutError,
    QuotaExceededError,
    ReviewRequest,
    ReviewerAdapter,
    TransientProviderError,
)


ROOT = Path(__file__).resolve().parents[1]


class ScriptedAdapter(ReviewerAdapter):
    """Test adapter returning scripted responses, transient errors, timeouts, or quota stops."""

    def __init__(self, config: ProviderConfig, script: dict[str, list[object]]) -> None:
        super().__init__(config)
        self.script = {k: list(v) for k, v in script.items()}

    def review(self, request: ReviewRequest) -> NormalizedReview:
        events = self.script[request.case_id]
        outcome = events.pop(0) if len(events) > 1 else events[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def parse_raw_payload(self, raw_payload, request: ReviewRequest) -> NormalizedReview:
        raise NotImplementedError


def _good_review(provider: str, case_id: str, finding: ParsedFinding | None = None) -> NormalizedReview:
    findings = [finding] if finding else []
    urls = [finding.comment_url] if finding and finding.comment_url else []
    return NormalizedReview(
        provider=provider,
        case_id=case_id,
        context="code-only",
        attempt=1,
        pr_url=f"https://github.com/org/bench-{provider}/pull/{int(case_id)}",
        comment_urls=urls,
        findings=findings,
        raw_payload={"provider": provider, "case_id": case_id, "raw": True},
    )


class RunnerStateAndResumeTests(unittest.TestCase):
    def test_retry_backoff_quota_halt_resume_and_traceability(self) -> None:
        sleep_calls: list[float] = []

        f_c01 = ParsedFinding(
            finding_id="f1",
            title="Tie cursor bug",
            body="scheduled_at < cursor skips equal timestamp ties",
            file="reports.py",
            severity="high",
            comment_url="https://github.com/org/bench-proofline/pull/1#r1",
        )
        f_c02 = ParsedFinding(
            finding_id="f2",
            title="Unescaped CSV",
            body="Naive join replaces csv.writer and corrupts commas/quotes in CSV export.",
            file="reports.py",
            severity="high",
            comment_url="https://github.com/org/bench-proofline/pull/2#r2",
        )

        # proofline: 01 transient once then succeeds; 02 times out permanently; 07 quiet review
        # greptile: 01 hits QUOTA_STOP immediately -> 02 and 07 remain UNATTEMPTED
        proofline_adapter = ScriptedAdapter(
            ProviderConfig(name="proofline", adapter="test"),
            script={
                "01": [TransientProviderError("503"), _good_review("proofline", "01", f_c01)],
                "02": [ProviderTimeoutError("timed out")],
                "07": [_good_review("proofline", "07", None)],
            },
        )
        greptile_adapter = ScriptedAdapter(
            ProviderConfig(name="greptile", adapter="test"),
            script={
                "01": [QuotaExceededError("Starter credits exhausted")],
                "02": [_good_review("greptile", "02", f_c02)],
                "07": [_good_review("greptile", "07", None)],
            },
        )

        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            store, report_json, report_md = run_benchmark(
                repo_root=ROOT,
                runs_dir=runs_dir,
                run_id="test-run-1",
                providers_filter=["proofline", "greptile"],
                cases_filter=["01", "02", "07"],
                context="code-only",
                max_retries=2,
                backoff_base=1.0,
                backoff_multiplier=2.0,
                backoff_max=8.0,
                sleep_fn=sleep_calls.append,
                adapter_overrides={"proofline": proofline_adapter, "greptile": greptile_adapter},
            )

            # Backoff was called once for proofline/01 and twice for proofline/02 timeout retries
            self.assertEqual(len(sleep_calls), 3)
            self.assertGreaterEqual(sleep_calls[1], 1.0)
            self.assertGreaterEqual(sleep_calls[2], 2.0)

            state = json.loads((runs_dir / "test-run-1" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["attempts"]["proofline:01:code-only:attempt-1"]["status"], AttemptStatus.COMPLETED.value)
            self.assertEqual(state["attempts"]["proofline:01:code-only:attempt-1"]["retries_used"], 1)
            self.assertEqual(state["attempts"]["proofline:02:code-only:attempt-1"]["status"], AttemptStatus.TIMEOUT.value)
            self.assertEqual(state["attempts"]["proofline:07:code-only:attempt-1"]["status"], AttemptStatus.COMPLETED.value)

            # greptile halted on 01 -> 02 and 07 stayed UNATTEMPTED
            self.assertEqual(state["attempts"]["greptile:01:code-only:attempt-1"]["status"], AttemptStatus.QUOTA_STOP.value)
            self.assertEqual(state["attempts"]["greptile:02:code-only:attempt-1"]["status"], AttemptStatus.UNATTEMPTED.value)
            self.assertEqual(state["attempts"]["greptile:07:code-only:attempt-1"]["status"], AttemptStatus.UNATTEMPTED.value)
            self.assertIn("greptile", state["provider_halted"])

            # Verify end-to-end artifact traceability files exist
            art_01 = runs_dir / "test-run-1" / "artifacts" / "proofline" / "01" / "attempt_1"
            for fname in ("raw_payload.json", "parsed_findings.json", "scoring_evidence.json", "isolation_check.json"):
                self.assertTrue((art_01 / fname).exists(), f"Missing {fname}")
            parsed_01 = json.loads((art_01 / "parsed_findings.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed_01["pr_url"], "https://github.com/org/bench-proofline/pull/1")
            self.assertEqual(parsed_01["comment_urls"], ["https://github.com/org/bench-proofline/pull/1#r1"])

            self.assertTrue(report_json.exists())
            self.assertTrue(report_md.exists())

            # Resume: fix proofline/02, verify proofline/01 is NOT re-run and greptile stays halted
            proofline_resume = ScriptedAdapter(
                ProviderConfig(name="proofline", adapter="test"),
                script={
                    "01": [AssertionError("Should not re-run COMPLETED attempt")],
                    "02": [_good_review("proofline", "02", f_c02)],
                    "07": [AssertionError("Should not re-run COMPLETED attempt")],
                },
            )
            greptile_resume = ScriptedAdapter(
                ProviderConfig(name="greptile", adapter="test"),
                script={
                    "01": [AssertionError("Should remain halted")],
                    "02": [AssertionError("Should remain halted")],
                    "07": [AssertionError("Should remain halted")],
                },
            )
            store2, _, _ = run_benchmark(
                repo_root=ROOT,
                runs_dir=runs_dir,
                resume_run_id="test-run-1",
                sleep_fn=lambda _: None,
                adapter_overrides={"proofline": proofline_resume, "greptile": greptile_resume},
            )
            self.assertEqual(
                store2.attempts["proofline:02:code-only:attempt-1"].status,
                AttemptStatus.COMPLETED.value,
            )

            # Re-score test
            r_json, _ = rescore_run(ROOT, run_id="test-run-1", runs_dir=runs_dir)
            report = json.loads(r_json.read_text(encoding="utf-8"))
            self.assertEqual(report["providers"]["proofline"]["status_counts"]["COMPLETED"], 3)
            self.assertEqual(report["providers"]["proofline"]["aggregate"]["metrics"]["precision"], 1.0)
            self.assertEqual(report["providers"]["proofline"]["aggregate"]["metrics"]["recall"], 1.0)

    def test_resume_rejects_modified_rubric_hash(self) -> None:
        adapter = ScriptedAdapter(
            ProviderConfig(name="proofline", adapter="test"),
            script={"07": [_good_review("proofline", "07", None)]},
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            runs_dir = tmp_dir / "runs"
            rubric_copy = tmp_dir / "rubric.json"
            rubric_data = json.loads((ROOT / "rubric.json").read_text(encoding="utf-8"))
            rubric_copy.write_text(json.dumps(rubric_data), encoding="utf-8")

            run_benchmark(
                repo_root=ROOT,
                runs_dir=runs_dir,
                rubric_path=rubric_copy,
                run_id="lock-test",
                providers_filter=["proofline"],
                cases_filter=["07"],
                adapter_overrides={"proofline": adapter},
            )

            # Mutate locked rubric rule -> resume must fail config hash lock check
            rubric_data["scoring_rules"]["matching"]["minimum_keyword_groups"] = 1
            rubric_copy.write_text(json.dumps(rubric_data), encoding="utf-8")
            with self.assertRaises(ValueError):
                run_benchmark(
                    repo_root=ROOT,
                    runs_dir=runs_dir,
                    rubric_path=rubric_copy,
                    resume_run_id="lock-test",
                    adapter_overrides={"proofline": adapter},
                )


if __name__ == "__main__":
    unittest.main()
