"""Tests for dashboard data compilation, static export, and local HTTP serving."""

import io
import json
from pathlib import Path
import tempfile
import unittest

from benchmark.models import NormalizedReview, ParsedFinding
from benchmark.runner import run_benchmark
from dashboard.build_data import build_dashboard_payload
from dashboard.export import export_static_dashboard
from dashboard.serve import DashboardHandler
from providers.base import ProviderConfig, QuotaExceededError, ReviewRequest, ReviewerAdapter


ROOT = Path(__file__).resolve().parents[1]


class _StubAdapter(ReviewerAdapter):
    def __init__(self, config: ProviderConfig, responses: dict[tuple[str, int], object]) -> None:
        super().__init__(config)
        self.responses = responses

    def review(self, request: ReviewRequest) -> NormalizedReview:
        val = self.responses[(request.case_id, request.attempt)]
        if isinstance(val, Exception):
            raise val
        return val

    def parse_raw_payload(self, raw_payload, request: ReviewRequest) -> NormalizedReview:
        raise NotImplementedError


class DashboardTests(unittest.TestCase):
    def test_build_payload_static_export_and_live_server(self) -> None:
        f_c01 = ParsedFinding(
            finding_id="f1",
            title="Tie collision",
            body="scheduled_at < cursor skips equal scheduled_at ties.",
            file="reports.py",
            severity="high",
            comment_url="https://github.com/org/repo/pull/1#r1",
        )
        r_p1_c01_a1 = NormalizedReview(
            provider="proofline",
            case_id="01",
            context="code-only",
            attempt=1,
            pr_url="https://github.com/org/repo/pull/1",
            comment_urls=["https://github.com/org/repo/pull/1#r1"],
            findings=[f_c01],
            raw_payload={"ok": True, "attempt": 1},
        )
        r_p1_c01_a2 = NormalizedReview(
            provider="proofline",
            case_id="01",
            context="code-only",
            attempt=2,
            pr_url="https://github.com/org/repo/pull/1",
            comment_urls=["https://github.com/org/repo/pull/1#r1"],
            findings=[f_c01],
            raw_payload={"ok": True, "attempt": 2},
        )
        r_p1_c07_a1 = NormalizedReview(
            provider="proofline",
            case_id="07",
            context="code-only",
            attempt=1,
            pr_url="https://github.com/org/repo/pull/7",
            findings=[],
            raw_payload={"ok": True},
        )
        r_p1_c07_a2 = NormalizedReview(
            provider="proofline",
            case_id="07",
            context="code-only",
            attempt=2,
            pr_url="https://github.com/org/repo/pull/7",
            findings=[],
            raw_payload={"ok": True},
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            runs_dir = tmp_dir / "runs"

            run_benchmark(
                repo_root=ROOT,
                runs_dir=runs_dir,
                run_id="dash-run-1",
                providers_filter=["proofline", "greptile"],
                cases_filter=["01", "07"],
                context="code-only",
                repeats=2,
                adapter_overrides={
                    "proofline": _StubAdapter(
                        ProviderConfig(name="proofline", adapter="test"),
                        {
                            ("01", 1): r_p1_c01_a1,
                            ("01", 2): r_p1_c01_a2,
                            ("07", 1): r_p1_c07_a1,
                            ("07", 2): r_p1_c07_a2,
                        },
                    ),
                    "greptile": _StubAdapter(
                        ProviderConfig(name="greptile", adapter="test"),
                        {
                            ("01", 1): QuotaExceededError("Starter credits exhausted"),
                        },
                    ),
                },
            )

            # Include a synthetic AWS receipt inside the run dir to test receipt discovery
            (runs_dir / "dash-run-1" / "aws_receipt.json").write_text(
                json.dumps(
                    {
                        "verified_at_utc": "2026-12-01T20:00:00Z",
                        "commit_sha": "20e72abea9c09d6c7f9d66d47918b7b28b627eaf",
                        "github_actions": {"url": "https://github.com/org/repo/actions/runs/123", "conclusion": "success"},
                        "aws": {
                            "region": "us-east-1",
                            "stack_name": "ai-review-bench",
                            "lambda_response": {"request_id": "req-1", "delivered_this_run": 1, "receipt_at": 101},
                        },
                    }
                ),
                encoding="utf-8",
            )

            payload = build_dashboard_payload(ROOT, runs_dir=runs_dir)
            self.assertEqual(len(payload["runs"]), 1)
            self.assertEqual(len(payload["aws_receipts"]), 1)
            run_data = payload["runs"][0]
            ch = run_data["coverage_honesty"]
            self.assertEqual(ch["distinct_providers_configured"], 2)
            self.assertEqual(ch["distinct_providers_with_completed"], 1)
            self.assertEqual(ch["distinct_cases_with_completed"], 2)
            self.assertEqual(ch["completed_unique_pairs"], 2)
            self.assertEqual(ch["determinism_reruns"], 2)
            self.assertEqual(run_data["matrix"]["proofline"]["01"][0]["verdict"], "CAUGHT")
            self.assertEqual(run_data["matrix"]["proofline"]["07"][0]["verdict"], "QUIET_TN")
            self.assertEqual(run_data["matrix"]["greptile"]["01"][0]["status"], "QUOTA_STOP")

            # Test static bundle export
            dist_dir = tmp_dir / "dist"
            export_static_dashboard(dist_dir, runs_dir=runs_dir)
            for fname in ("index.html", "styles.css", "app.js", "data.json", "data.js"):
                self.assertTrue((dist_dir / fname).exists(), f"Missing exported {fname}")
            self.assertIn("window.__BENCHMARK_DATA__", (dist_dir / "data.js").read_text(encoding="utf-8"))

            # Test DashboardHandler HTTP responses in-memory (no TCP port binding required)
            def _invoke_get(req_path: str) -> bytes:
                out = io.BytesIO()
                handler = DashboardHandler.__new__(DashboardHandler)
                handler.runs_dir = runs_dir
                handler.path = req_path
                handler.request_version = "HTTP/1.1"
                handler.requestline = f"GET {req_path} HTTP/1.1"
                handler.client_address = ("127.0.0.1", 0)
                handler.wfile = out
                handler.do_GET()
                return out.getvalue()

            api_raw = _invoke_get("/api/data.json").decode("utf-8")
            self.assertIn("200 OK", api_raw)
            api_body = json.loads(api_raw.split("\r\n\r\n", 1)[1])
            self.assertEqual(api_body["runs"][0]["run_id"], "dash-run-1")

            data_js_raw = _invoke_get("/data.js").decode("utf-8")
            self.assertIn("200 OK", data_js_raw)
            self.assertIn("window.__BENCHMARK_DATA__", data_js_raw)


if __name__ == "__main__":
    unittest.main()
