"""Strict isolation enforcement for benchmark branches, PR diffs, and context."""

from dataclasses import asdict, dataclass, field
from pathlib import Path
import re
import subprocess
from typing import Any


ALLOWED_APP_PATHS = {
    "README.md",
    "console.py",
    "reports.py",
}
ALLOWED_APP_PREFIXES = ("migrations/",)

FORBIDDEN_PATH_PREFIXES = (
    "cases/",
    "runs/",
    "benchmark/",
    "providers/",
    "docs/",
    "scripts/",
    "tests/",
)
FORBIDDEN_EXACT_PATHS = {
    "rubric.json",
    "ground_truth.json",
    "providers.json",
    "bench.py",
}

ANSWER_KEY_PATTERNS = [
    re.compile(r"\bC0[1-8]-[FD][0-9]+\b"),
    re.compile(r"ground_truth", re.IGNORECASE),
    re.compile(r"expected_findings", re.IGNORECASE),
    re.compile(r"answer[_\s-]?key", re.IGNORECASE),
    re.compile(r"RESTRICTED ANSWER KEY", re.IGNORECASE),
    re.compile(r"rubric_id", re.IGNORECASE),
]


class IsolationViolationError(RuntimeError):
    """Raised when a review branch, PR diff, or context leaks restricted data."""


@dataclass(frozen=True)
class IsolatedPRPayload:
    case_id: str
    context: str
    title: str
    body: str
    patch: str
    patched_files: list[str]
    evidence_included: bool
    evidence_text: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_allowed_app_path(rel_path: str) -> bool:
    norm = rel_path.strip().lstrip("./").replace("\\", "/")
    if norm in FORBIDDEN_EXACT_PATHS or norm.startswith(FORBIDDEN_PATH_PREFIXES):
        return False
    return norm in ALLOWED_APP_PATHS or norm.startswith(ALLOWED_APP_PREFIXES)


def extract_patch_files(patch_text: str) -> list[str]:
    """Parse target file paths from a unified git diff."""
    files: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target == "/dev/null":
                continue
            if target.startswith("b/"):
                target = target[2:]
            files.append(target.lstrip("./"))
        elif line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                b_path = parts[3]
                if b_path.startswith("b/"):
                    b_path = b_path[2:]
                if b_path not in files:
                    files.append(b_path.lstrip("./"))
    return sorted(set(files))


def scan_text_for_leaks(
    text: str,
    label: str,
    forbidden_provider_names: list[str],
    extra_forbidden_patterns: list[str] | None = None,
) -> list[str]:
    """Return list of leakage violations found in text."""
    violations: list[str] = []
    for pattern in ANSWER_KEY_PATTERNS:
        if pattern.search(text):
            violations.append(f"{label}: matched forbidden answer-key pattern {pattern.pattern!r}")

    for pname in forbidden_provider_names:
        if re.search(rf"\b{re.escape(pname)}\b", text, re.IGNORECASE):
            violations.append(f"{label}: leaked other provider identifier {pname!r}")

    for literal in extra_forbidden_patterns or []:
        if literal and literal.lower() in text.lower():
            violations.append(f"{label}: leaked forbidden marker {literal!r}")

    return violations


def build_isolated_pr_payload(
    repo_root: Path,
    case_id: str,
    context: str,
    provider_name: str,
    all_providers: list[str],
) -> tuple[IsolatedPRPayload, dict[str, Any]]:
    """Construct and verify an isolated PR payload for one (provider, case, context)."""
    case_dir = repo_root / "cases" / case_id
    if not case_dir.is_dir():
        raise FileNotFoundError(f"Case directory not found: {case_dir}")

    title = (case_dir / "title.txt").read_text(encoding="utf-8").strip()
    base_body = (case_dir / "body.md").read_text(encoding="utf-8").strip()
    patch_text = (case_dir / "change.patch").read_text(encoding="utf-8")

    evidence_path = case_dir / "evidence.md"
    evidence_included = False
    evidence_text = None
    body = base_body
    if context == "with-evidence" and evidence_path.exists():
        evidence_text = evidence_path.read_text(encoding="utf-8").strip()
        evidence_included = True
        body = f"{base_body}\n\n## Deployment context\n\n{evidence_text}"

    patched_files = extract_patch_files(patch_text)
    disallowed = [p for p in patched_files if not is_allowed_app_path(p)]

    other_providers = [p for p in all_providers if p.lower() != provider_name.lower()]
    violations: list[str] = []
    if disallowed:
        violations.append(f"patch touches non-app files: {disallowed}")

    violations.extend(scan_text_for_leaks(title, "pr_title", other_providers))
    violations.extend(scan_text_for_leaks(body, "pr_body", other_providers))
    violations.extend(scan_text_for_leaks(patch_text, "pr_diff", other_providers))

    audit = {
        "passed": len(violations) == 0,
        "provider": provider_name,
        "case_id": case_id,
        "context": context,
        "patched_files": patched_files,
        "evidence_included": evidence_included,
        "other_providers_excluded": other_providers,
        "violations": violations,
    }
    if violations:
        raise IsolationViolationError(f"Isolation check failed for {provider_name}/{case_id}: {violations}")

    payload = IsolatedPRPayload(
        case_id=case_id,
        context=context,
        title=title,
        body=body,
        patch=patch_text,
        patched_files=patched_files,
        evidence_included=evidence_included,
        evidence_text=evidence_text,
    )
    return payload, audit


def _git(repo_path: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo_path), *args], text=True)


def verify_branch_isolation(
    repo_path: Path,
    base_ref: str,
    head_ref: str,
    provider_name: str,
    all_providers: list[str],
    extra_forbidden_literals: list[str] | None = None,
) -> dict[str, Any]:
    """Verify a git repository's base/head branch history, tree, and diff contain zero leaks."""
    other_providers = [p for p in all_providers if p.lower() != provider_name.lower()]
    violations: list[str] = []

    base_tree = _git(repo_path, "ls-tree", "-r", "--name-only", base_ref).splitlines()
    head_tree = _git(repo_path, "ls-tree", "-r", "--name-only", head_ref).splitlines()
    diff_files = _git(repo_path, "diff", "--name-only", f"{base_ref}..{head_ref}").splitlines()
    commit_log = _git(repo_path, "log", "--format=%H %s%n%b", f"{base_ref}..{head_ref}")
    diff_text = _git(repo_path, "diff", f"{base_ref}..{head_ref}")

    bad_base = [p for p in base_tree if not is_allowed_app_path(p)]
    bad_head = [p for p in head_tree if not is_allowed_app_path(p)]
    bad_diff = [p for p in diff_files if not is_allowed_app_path(p)]

    if bad_base:
        violations.append(f"base_ref {base_ref} contains non-app paths: {bad_base}")
    if bad_head:
        violations.append(f"head_ref {head_ref} contains non-app paths: {bad_head}")
    if bad_diff:
        violations.append(f"diff {base_ref}..{head_ref} modifies non-app paths: {bad_diff}")

    violations.extend(
        scan_text_for_leaks(commit_log, "branch_history", other_providers, extra_forbidden_literals)
    )
    violations.extend(
        scan_text_for_leaks(diff_text, "branch_diff", other_providers, extra_forbidden_literals)
    )

    for path in head_tree:
        if is_allowed_app_path(path):
            content = _git(repo_path, "show", f"{head_ref}:{path}")
            violations.extend(
                scan_text_for_leaks(content, f"file:{path}", other_providers, extra_forbidden_literals)
            )

    audit = {
        "passed": len(violations) == 0,
        "repo_path": str(repo_path),
        "base_ref": base_ref,
        "head_ref": head_ref,
        "base_commit": _git(repo_path, "rev-parse", base_ref).strip(),
        "head_commit": _git(repo_path, "rev-parse", head_ref).strip(),
        "diff_files": diff_files,
        "other_providers_excluded": other_providers,
        "violations": violations,
    }
    if violations:
        raise IsolationViolationError(f"Branch isolation failed for {provider_name}: {violations}")
    return audit


def prepare_isolated_branch(
    review_repo_path: Path,
    base_ref: str,
    branch_name: str,
    payload: IsolatedPRPayload,
    provider_name: str,
    all_providers: list[str],
) -> tuple[str, str, dict[str, Any]]:
    """Create a clean branch from base_ref, apply payload.patch, commit, and verify isolation."""
    subprocess.run(
        ["git", "-C", str(review_repo_path), "checkout", "-B", branch_name, base_ref],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(review_repo_path), "apply", "-p0"],
        input=payload.patch,
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(review_repo_path), "add", "-A"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(review_repo_path), "commit", "-m", payload.title],
        check=True,
        capture_output=True,
        text=True,
    )
    audit = verify_branch_isolation(
        repo_path=review_repo_path,
        base_ref=base_ref,
        head_ref=branch_name,
        provider_name=provider_name,
        all_providers=all_providers,
    )
    return audit["base_commit"], audit["head_commit"], audit


def collect_unavoidable_metadata_exposure(
    mode: str,
    providers: list[str],
    context: str,
) -> list[dict[str, Any]]:
    """Document irreducible repository/platform metadata visible during benchmark execution."""
    exposures = [
        {
            "surface": "github_pr_metadata",
            "detail": "PR creation timestamp, PR number, branch name, and git commit author/timestamp are visible to installed GitHub Apps.",
            "mitigation": "Use separate isolated run repositories per provider from pilot/base with neutral branch/title strings.",
        },
        {
            "surface": "provider_repo_indexing_and_learning",
            "detail": "Hosted AI reviewers may retain repo-level context or cross-PR history within the same repository.",
            "mitigation": "Run one dedicated private repository per provider and disable shared learning/memory in provider settings where available.",
        },
        {
            "surface": "execution_mode",
            "detail": f"Run executed in mode={mode!r}, context={context!r} across providers={providers}.",
            "mitigation": "Recorded in manifest for auditability.",
        },
    ]
    return exposures
