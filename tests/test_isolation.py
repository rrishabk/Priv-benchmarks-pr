"""Tests for isolation enforcement across PR payloads and git branches."""

from pathlib import Path
import subprocess
import tempfile
import unittest

from benchmark.isolation import (
    IsolationViolationError,
    build_isolated_pr_payload,
    prepare_isolated_branch,
    verify_branch_isolation,
)


ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True)


class IsolationTests(unittest.TestCase):
    def test_all_eight_cases_pass_payload_isolation(self) -> None:
        providers = ["proofline", "greptile", "coderabbit"]
        for idx in range(1, 9):
            case_id = f"{idx:02d}"
            for ctx in ("code-only", "with-evidence"):
                payload, audit = build_isolated_pr_payload(ROOT, case_id, ctx, "proofline", providers)
                self.assertTrue(audit["passed"], f"Failed on {case_id}/{ctx}: {audit}")
                if ctx == "code-only":
                    self.assertFalse(payload.evidence_included)
                elif case_id in {"04", "05", "06"}:
                    self.assertTrue(payload.evidence_included)

    def test_branch_isolation_passes_clean_and_rejects_leaks(self) -> None:
        providers = ["proofline", "greptile", "coderabbit"]
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "review-repo"
            repo.mkdir()
            _git(repo, "init", "-b", "pilot/base")
            _git(repo, "config", "user.email", "bench@example.com")
            _git(repo, "config", "user.name", "Bench Runner")

            # Seed clean app-only files from pilot/base
            for rel in ("README.md", "console.py", "reports.py", "migrations/001_initial.sql"):
                dest = repo / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                content = _git(ROOT, "show", f"origin/pilot/base:{rel}")
                dest.write_text(content, encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "Initial baseline")

            payload, _ = build_isolated_pr_payload(ROOT, "01", "code-only", "proofline", providers)
            base_sha, head_sha, audit = prepare_isolated_branch(
                review_repo_path=repo,
                base_ref="pilot/base",
                branch_name="case-01",
                payload=payload,
                provider_name="proofline",
                all_providers=providers,
            )
            self.assertTrue(audit["passed"])
            self.assertNotEqual(base_sha, head_sha)

            # Leak ground_truth.json into the branch -> must fail isolation
            (repo / "ground_truth.json").write_text('{"leaked": true}\n', encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "Oops leaked key")
            with self.assertRaises(IsolationViolationError):
                verify_branch_isolation(repo, "pilot/base", "case-01", "proofline", providers)

            # Reset and inject another provider's name in commit history -> must fail
            _git(repo, "reset", "--hard", head_sha)
            with (repo / "reports.py").open("a", encoding="utf-8") as fh:
                fh.write("\n# note\n")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "Compare against greptile output")
            with self.assertRaises(IsolationViolationError):
                verify_branch_isolation(repo, "pilot/base", "case-01", "proofline", providers)


if __name__ == "__main__":
    unittest.main()
