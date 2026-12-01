"""End-to-end integration tests for dry-run smoke mode, pre-PR isolation, SIGINT/--resume, traceability, and --reruns variance."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

from benchmark.isolation import build_isolated_pr_payload, prepare_isolated_branch
from benchmark.models import NormalizedReview, ParsedFinding
from benchmark.runner import run_benchmark
from dashboard.build_data import build_dashboard_payload
from providers.base import ProviderConfig, ReviewRequest, ReviewerAdapter


ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True)


class _SpyPrAdapter(ReviewerAdapter):
    """Tracks whether PR creation / review was invoked after isolation."""

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        self.invoked_requests: list[ReviewRequest] = []

    def review(self, request: ReviewRequest) -> NormalizedReview:
        self.invoked_requests.append(request)
        return NormalizedReview(
            provider=self.config.name,
            case_id=request.case_id,
            context=request.context,
            attempt=request.attempt,
            pr_url=f"https://github.com/org/bench-{self.config.name}/pull/{int(request.case_id)}",
            comment_urls=[],
            findings=[],
            raw_payload={"spied": True},
        )

    def parse_raw_payload(self, raw_payload, request: ReviewRequest):
        raise NotImplementedError


class _InterruptOnNthAdapter(ReviewerAdapter):
    """Completes N calls, then fires SIGINT mid-batch before starting the next."""

    def __init__(self, config: ProviderConfig, interrupt_on_call: int, call_counter: list[int]) -> None:
        super().__init__(config)
        self.interrupt_on_call = interrupt_on_call
        self.call_counter = call_counter

    def review(self, request: ReviewRequest) -> NormalizedReview:
        self.call_counter[0] += 1
        if self.call_counter[0] == self.interrupt_on_call:
            signal.raise_signal(signal.SIGINT)
        pr_url = f"https://dry-run.local/{self.config.name}/pull/{int(request.case_id)}"
        return NormalizedReview(
            provider=self.config.name,
            case_id=request.case_id,
            context=request.context,
            attempt=request.attempt,
            pr_url=pr_url,
            comment_urls=[f"{pr_url}#discussion_r1"],
            findings=[
                ParsedFinding(
                    finding_id=f"f-{self.config.name}-{request.case_id}",
                    title="Finding",
                    body="scheduled_at cursor tie collision skips rows; csv.writer replaced with join",
                    file="reports.py",
                    severity="high",
                    comment_url=f"{pr_url}#discussion_r1",
                )
            ],
            raw_payload={"call": self.call_counter[0], "provider": self.config.name, "case_id": request.case_id},
        )

    def parse_raw_payload(self, raw_payload, request: ReviewRequest):
        raise NotImplementedError


class _VaryingRerunAdapter(ReviewerAdapter):
    """Returns scripted responses per (case_id, attempt) to exercise non-determinism variance."""

    def __init__(self, config: ProviderConfig, responses: dict[tuple[str, int], NormalizedReview]) -> None:
        super().__init__(config)
        self.responses = responses

    def review(self, request: ReviewRequest) -> NormalizedReview:
        return self.responses[(request.case_id, request.attempt)]

    def parse_raw_payload(self, raw_payload, request: ReviewRequest):
        raise NotImplementedError


class IntegrationTests(unittest.TestCase):
    def test_isolation_blocks_pr_creation_before_review_runs(self) -> None:
        providers = ["proofline", "greptile"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            runs_dir = tmp_dir / "runs"
            dirty_repo = tmp_dir / "dirty-proofline-repo"
            dirty_repo.mkdir()
            _git(dirty_repo, "init", "-b", "pilot/base")
            _git(dirty_repo, "config", "user.email", "bench@example.com")
            _git(dirty_repo, "config", "user.name", "Bench Runner")

            for rel in ("README.md", "console.py", "reports.py", "migrations/001_initial.sql"):
                dest = dirty_repo / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(_git(ROOT, "show", f"origin/pilot/base:{rel}"), encoding="utf-8")
            _git(dirty_repo, "add", "-A")
            _git(dirty_repo, "commit", "-m", "Clean baseline")

            payload, _ = build_isolated_pr_payload(ROOT, "01", "code-only", "proofline", providers)
            prepare_isolated_branch(
                review_repo_path=dirty_repo,
                base_ref="pilot/base",
                branch_name="case-01",
                payload=payload,
                provider_name="proofline",
                all_providers=providers,
            )
            # Inject restricted answer key into case-01 branch before PR is opened
            (dirty_repo / "ground_truth.json").write_text('{"leak": "C01-F1"}\n', encoding="utf-8")
            _git(dirty_repo, "add", "-A")
            _git(dirty_repo, "commit", "-m", "Leaked ground truth")

            spy = _SpyPrAdapter(ProviderConfig(name="proofline", adapter="test"))
            store, _, _ = run_benchmark(
                repo_root=ROOT,
                runs_dir=runs_dir,
                run_id="iso-gate-test",
                providers_filter=["proofline"],
                cases_filter=["case-1"],
                review_repos={"proofline": dirty_repo},
                adapter_overrides={"proofline": spy},
            )
            # Adapter / PR opener must NEVER be called when isolation fails
            self.assertEqual(len(spy.invoked_requests), 0)
            self.assertEqual(store.attempts["proofline:01:code-only:attempt-1"].status, "ERROR")
            self.assertIn("non-app paths", store.attempts["proofline:01:code-only:attempt-1"].error_message or "")

    def test_sigint_mid_batch_and_cli_resume_no_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            call_counter = [0]
            # 4 total attempts: proofline:01, proofline:02, greptile:01, greptile:02
            # Interrupt right as attempt #3 begins -> 2 COMPLETED, 2 UNATTEMPTED
            p_adapter = _InterruptOnNthAdapter(ProviderConfig(name="proofline", adapter="test"), 3, call_counter)
            g_adapter = _InterruptOnNthAdapter(ProviderConfig(name="greptile", adapter="test"), 3, call_counter)

            with self.assertRaises(KeyboardInterrupt):
                run_benchmark(
                    repo_root=ROOT,
                    runs_dir=runs_dir,
                    run_id="sigint-resume-run",
                    providers_filter=["proofline", "greptile"],
                    cases_filter=["case-1", "case-2"],
                    dry_run=True,
                    adapter_overrides={"proofline": p_adapter, "greptile": g_adapter},
                )

            state_mid = json.loads((runs_dir / "sigint-resume-run" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_mid["status_counts"]["COMPLETED"], 2)
            self.assertEqual(state_mid["status_counts"]["UNATTEMPTED"], 2)

            p1_ts = state_mid["attempts"]["proofline:01:code-only:attempt-1"]["finished_at"]
            p2_ts = state_mid["attempts"]["proofline:02:code-only:attempt-1"]["finished_at"]
            p1_raw_before = (
                runs_dir / "sigint-resume-run" / "artifacts" / "proofline" / "01" / "attempt_1" / "raw_payload.json"
            ).read_text(encoding="utf-8")

            # Resume via real CLI subprocess in --dry-run mode
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "bench.py"),
                    "run",
                    "--resume",
                    "sigint-resume-run",
                    "--runs-dir",
                    str(runs_dir),
                    "--dry-run",
                ],
                cwd=str(ROOT),
                check=True,
                capture_output=True,
                text=True,
            )
            res = json.loads(proc.stdout)
            self.assertEqual(res["run_id"], "sigint-resume-run")

            state_after = json.loads((runs_dir / "sigint-resume-run" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_after["status_counts"]["COMPLETED"], 4)
            self.assertEqual(state_after["status_counts"]["UNATTEMPTED"], 0)
            # Completed reviews were NOT re-run or overwritten
            self.assertEqual(state_after["attempts"]["proofline:01:code-only:attempt-1"]["finished_at"], p1_ts)
            self.assertEqual(state_after["attempts"]["proofline:02:code-only:attempt-1"]["finished_at"], p2_ts)
            p1_raw_after = (
                runs_dir / "sigint-resume-run" / "artifacts" / "proofline" / "01" / "attempt_1" / "raw_payload.json"
            ).read_text(encoding="utf-8")
            self.assertEqual(p1_raw_before, p1_raw_after)

    def test_dry_run_cli_and_end_to_end_traceability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "bench.py"),
                    "run",
                    "--dry-run",
                    "--run-id",
                    "smoke-01",
                    "--runs-dir",
                    str(runs_dir),
                    "--providers",
                    "proofline,greptile",
                    "--cases",
                    "case-1,case-2",
                    "--reruns",
                    "2",
                ],
                cwd=str(ROOT),
                check=True,
                capture_output=True,
                text=True,
            )
            cli_out = json.loads(proc.stdout)
            self.assertTrue(cli_out["dry_run"])

            run_dir = runs_dir / "smoke-01"
            report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
            dash_payload = build_dashboard_payload(ROOT, runs_dir=runs_dir)
            dash_run = dash_payload["runs"][0]

            # Every score in report.json and dashboard resolves to valid raw artifact files + PR URL
            for provider in ("proofline", "greptile"):
                for case_id in ("01", "02"):
                    cell = report["matrix"][provider][case_id]
                    self.assertEqual(cell["status"], "COMPLETED")
                    self.assertTrue(str(cell["pr_url"]).startswith("https://"))
                    self.assertEqual(len(cell["attempts"]), 2)
                    for att in cell["attempts"]:
                        art_dir = run_dir / att["artifact_dir"]
                        for fname in (
                            "raw_payload.json",
                            "parsed_findings.json",
                            "scoring_evidence.json",
                            "isolation_check.json",
                        ):
                            self.assertTrue((art_dir / fname).is_file(), f"Missing {art_dir / fname}")
                        parsed = json.loads((art_dir / "parsed_findings.json").read_text(encoding="utf-8"))
                        self.assertEqual(parsed["pr_url"], att["pr_url"])
                        self.assertGreaterEqual(len(parsed["comment_urls"]), 1)

                    dash_attempts = dash_run["matrix"][provider][case_id]
                    self.assertEqual(len(dash_attempts), 2)
                    for d_att in dash_attempts:
                        self.assertTrue(str(d_att["pr_url"]).startswith("https://"))
                        self.assertIsNotNone(d_att["raw_payload"])
                        self.assertIsNotNone(d_att["scoring_evidence"])
                        self.assertTrue((run_dir / d_att["artifact_dir"] / "raw_payload.json").is_file())

    def test_reruns_measure_nondeterminism_and_surface_variance_in_dashboard(self) -> None:
        def make_rev(provider: str, case_id: str, attempt: int, findings: list[ParsedFinding]) -> NormalizedReview:
            pr_url = f"https://github.com/org/bench-{provider}/pull/{int(case_id)}"
            return NormalizedReview(
                provider=provider,
                case_id=case_id,
                context="code-only",
                attempt=attempt,
                pr_url=pr_url,
                comment_urls=[f.comment_url for f in findings if f.comment_url],
                findings=findings,
                raw_payload={"provider": provider, "case_id": case_id, "attempt": attempt},
            )

        f_c01 = ParsedFinding(
            finding_id="tp1",
            title="Tie skip",
            body="scheduled_at < cursor skips equal timestamp ties",
            file="reports.py",
            severity="high",
            comment_url="https://github.com/org/bench/pull/1#r1",
        )
        f_c02 = ParsedFinding(
            finding_id="tp2",
            title="CSV quoting",
            body="Replacing csv.writer with join breaks comma escaping.",
            file="reports.py",
            severity="high",
            comment_url="https://github.com/org/bench/pull/2#r1",
        )
        f_fp = ParsedFinding(
            finding_id="fp1",
            title="Hallucinated SQL injection",
            body="Unsanitized query parameter.",
            file="reports.py",
            severity="medium",
            comment_url="https://github.com/org/bench/pull/1#r2",
        )

        # proofline: completely deterministic across 3 reruns
        p_resps = {
            ("01", 1): make_rev("proofline", "01", 1, [f_c01]),
            ("01", 2): make_rev("proofline", "01", 2, [f_c01]),
            ("01", 3): make_rev("proofline", "01", 3, [f_c01]),
            ("02", 1): make_rev("proofline", "02", 1, [f_c02]),
            ("02", 2): make_rev("proofline", "02", 2, [f_c02]),
            ("02", 3): make_rev("proofline", "02", 3, [f_c02]),
        }
        # greptile: non-deterministic on case 01 (attempt 2 misses TP and emits FP), deterministic on 02
        g_resps = {
            ("01", 1): make_rev("greptile", "01", 1, [f_c01]),
            ("01", 2): make_rev("greptile", "01", 2, [f_fp]),
            ("01", 3): make_rev("greptile", "01", 3, [f_c01]),
            ("02", 1): make_rev("greptile", "02", 1, [f_c02]),
            ("02", 2): make_rev("greptile", "02", 2, [f_c02]),
            ("02", 3): make_rev("greptile", "02", 3, [f_c02]),
        }

        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            run_benchmark(
                repo_root=ROOT,
                runs_dir=runs_dir,
                run_id="reruns-variance",
                providers_filter=["proofline", "greptile"],
                cases_filter=["case-1", "case-2"],
                repeats=3,
                adapter_overrides={
                    "proofline": _VaryingRerunAdapter(ProviderConfig(name="proofline", adapter="test"), p_resps),
                    "greptile": _VaryingRerunAdapter(ProviderConfig(name="greptile", adapter="test"), g_resps),
                },
            )

            payload = build_dashboard_payload(ROOT, runs_dir=runs_dir)
            run_data = payload["runs"][0]
            self.assertEqual(run_data["coverage_honesty"]["determinism_reruns"], 8)  # 2 providers * 2 cases * 2 extra attempts

            p_var_01 = run_data["pair_variance"]["proofline"]["01"]
            self.assertTrue(p_var_01["is_deterministic"])
            self.assertEqual(p_var_01["f1_stddev"], 0.0)

            g_var_01 = run_data["pair_variance"]["greptile"]["01"]
            self.assertFalse(g_var_01["is_deterministic"])
            self.assertEqual(g_var_01["attempt_count"], 3)
            self.assertEqual(g_var_01["verdict_agreement_rate"], 0.6667)
            self.assertGreater(g_var_01["tp_stddev"], 0.0)
            self.assertGreater(g_var_01["fp_stddev"], 0.0)
            self.assertGreater(g_var_01["f1_stddev"], 0.0)

            lb = {row["provider"]: row for row in run_data["leaderboard"]}
            self.assertEqual(lb["proofline"]["metrics"]["determinism_rate"], 1.0)
            self.assertEqual(lb["proofline"]["metrics"]["mean_f1_stddev"], 0.0)
            self.assertEqual(lb["greptile"]["metrics"]["determinism_rate"], 0.5)
            self.assertGreater(lb["greptile"]["metrics"]["mean_f1_stddev"], 0.0)


if __name__ == "__main__":
    unittest.main()
