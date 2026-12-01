"""Base plugin interface, error taxonomy, and GitHub PR capture helpers."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from benchmark.isolation import IsolatedPRPayload
from benchmark.models import NormalizedReview, ParsedFinding


class ProviderError(RuntimeError):
    """Base error for provider execution failures."""


class QuotaExceededError(ProviderError):
    """Non-retryable quota/allowance exhaustion; halts remaining cases for this provider."""


class TransientProviderError(ProviderError):
    """Retryable transport/API/server failure."""


class ProviderTimeoutError(TransientProviderError):
    """Retryable timeout waiting for a provider review."""


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    adapter: str
    enabled: bool = True
    mode: str = "github-pr"
    repo: str | None = None
    base_branch: str = "pilot/base"
    plan: str | None = None
    model: str | None = None
    poll_interval_seconds: float = 10.0
    timeout_seconds: float = 300.0
    bot_logins: list[str] = field(default_factory=list)
    quota_patterns: list[str] = field(default_factory=list)
    settings: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ReviewRequest:
    run_id: str
    case_id: str
    context: str
    attempt: int
    payload: IsolatedPRPayload
    base_commit: str | None = None
    head_commit: str | None = None
    pr_url: str | None = None
    replay_payload_path: Path | None = None


DEFAULT_QUOTA_PATTERNS = [
    r"quota\s*(exceeded|exhausted|limit)",
    r"out of credits",
    r"credit(s)?\s*(exhausted|depleted|limit)",
    r"trial\s*(expired|limit)",
    r"free\s*tier\s*limit",
    r"billing\s*limit",
    r"monthly\s*review\s*limit",
]

DEFAULT_TRANSIENT_PATTERNS = [
    r"rate\s*limit",
    r"too many requests",
    r"502 bad gateway",
    r"503 service unavailable",
    r"temporarily unavailable",
]


class ReviewerAdapter(ABC):
    """Base class for AI PR reviewer adapters.

    To add a new reviewer, subclass ReviewerAdapter in providers/<name>.py
    implementing `parse_raw_payload` (and optionally overriding `_fetch_live_payload`)
    and register one entry in `providers.json`.
    """

    def __init__(self, config: ProviderConfig) -> None:
        self.config = config

    def review(self, request: ReviewRequest) -> NormalizedReview:
        """Execute or replay one review and return a normalized result with raw payload."""
        if request.replay_payload_path is not None:
            raw_payload = json.loads(request.replay_payload_path.read_text(encoding="utf-8"))
        elif self.config.mode == "webhook-replay":
            raise ProviderError(
                f"Provider {self.config.name} is in 'webhook-replay' mode but no replay payload was provided "
                f"for case {request.case_id}."
            )
        elif self.config.mode == "github-pr":
            raw_payload = self._fetch_github_pr_payload(request)
        else:
            raw_payload = self._fetch_live_payload(request)

        self.check_payload_for_errors(raw_payload)
        return self.parse_raw_payload(raw_payload, request)

    def _fetch_live_payload(self, request: ReviewRequest) -> dict[str, Any]:
        """Override for non-GitHub-PR direct API providers."""
        raise NotImplementedError(
            f"Adapter {self.__class__.__name__} does not implement direct API mode {self.config.mode!r}."
        )

    def _fetch_github_pr_payload(self, request: ReviewRequest) -> dict[str, Any]:
        """Poll GitHub PR review comments & issue comments via GitHub CLI (`gh`) or REST API."""
        pr_url = request.pr_url
        if not pr_url:
            raise ProviderError(
                f"Live github-pr mode for {self.config.name}/{request.case_id} requires an isolated PR URL "
                f"(or supply --replay-dir for captured webhook/API payloads)."
            )

        owner, repo, pr_number = parse_github_pr_url(pr_url)
        deadline = time.monotonic() + self.config.timeout_seconds
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

        while True:
            pr_meta = github_api_get(f"/repos/{owner}/{repo}/pulls/{pr_number}", token=token)
            reviews = github_api_get(f"/repos/{owner}/{repo}/pulls/{pr_number}/reviews", token=token)
            review_comments = github_api_get(f"/repos/{owner}/{repo}/pulls/{pr_number}/comments", token=token)
            issue_comments = github_api_get(f"/repos/{owner}/{repo}/issues/{pr_number}/comments", token=token)

            bot_logins = {b.lower() for b in self.config.bot_logins}
            matched_reviews = [
                r for r in reviews
                if not bot_logins or (r.get("user", {}).get("login", "").lower() in bot_logins)
            ]
            matched_review_comments = [
                c for c in review_comments
                if not bot_logins or (c.get("user", {}).get("login", "").lower() in bot_logins)
            ]
            matched_issue_comments = [
                c for c in issue_comments
                if not bot_logins or (c.get("user", {}).get("login", "").lower() in bot_logins)
            ]

            if matched_reviews or matched_review_comments or matched_issue_comments:
                return {
                    "source": "github-pr",
                    "pr": pr_meta,
                    "reviews": matched_reviews,
                    "review_comments": matched_review_comments,
                    "issue_comments": matched_issue_comments,
                }

            if time.monotonic() >= deadline:
                raise ProviderTimeoutError(
                    f"Timed out after {self.config.timeout_seconds}s waiting for {self.config.name} on {pr_url}"
                )
            time.sleep(self.config.poll_interval_seconds)

    def check_payload_for_errors(self, raw_payload: dict[str, Any]) -> None:
        """Detect quota exhaustion, timeouts, and transient provider errors in raw payloads."""
        status_code = raw_payload.get("http_status") or raw_payload.get("status_code")
        error_code = str(raw_payload.get("error_code", "")).lower()
        if status_code == 402 or error_code in {"quota_exceeded", "insufficient_credits", "payment_required"}:
            raise QuotaExceededError(
                raw_payload.get("error_message") or f"{self.config.name} reported quota/credit exhaustion"
            )
        if status_code == 504 or error_code in {"timeout", "gateway_timeout"}:
            raise ProviderTimeoutError(raw_payload.get("error_message") or f"{self.config.name} timed out")
        if isinstance(status_code, int) and status_code in {429, 500, 502, 503}:
            raise TransientProviderError(
                raw_payload.get("error_message") or f"{self.config.name} returned HTTP {status_code}"
            )

        texts = [
            str(raw_payload.get("error_message", "")),
            str(raw_payload.get("summary", "")),
        ]
        for key in ("reviews", "review_comments", "issue_comments", "comments"):
            for item in raw_payload.get(key, []) or []:
                if isinstance(item, dict):
                    texts.append(str(item.get("body", "")))
        combined = "\n".join(texts)

        for pattern in [*DEFAULT_QUOTA_PATTERNS, *self.config.quota_patterns]:
            if re.search(pattern, combined, re.IGNORECASE):
                raise QuotaExceededError(
                    f"{self.config.name} hit quota/allowance limit matching {pattern!r}"
                )

        for pattern in DEFAULT_TRANSIENT_PATTERNS:
            if raw_payload.get("error_message") and re.search(pattern, combined, re.IGNORECASE):
                raise TransientProviderError(
                    f"{self.config.name} encountered transient error matching {pattern!r}"
                )

    @abstractmethod
    def parse_raw_payload(self, raw_payload: dict[str, Any], request: ReviewRequest) -> NormalizedReview:
        """Convert raw webhook/API/GitHub payload into NormalizedReview."""


def extract_severity_from_text(text: str, default: str = "medium") -> str:
    """Heuristically extract severity tag from markdown/badge prefixes in a comment."""
    patterns = [
        (r"\[?(critical|blocker|p0)\]?", "critical"),
        (r"\[?(high|major|error|p1)\]?", "high"),
        (r"\[?(medium|moderate|warning|p2)\]?", "medium"),
        (r"\[?(low|minor|p3)\]?", "low"),
        (r"\[?(info|nit|nitpick|suggestion|note)\]?", "info"),
    ]
    head = "\n".join(text.splitlines()[:4])
    for pat, canonical in patterns:
        if re.search(rf"(?:^|\b|\*|_){pat}(?:\b|\*|:|\s|\])", head, re.IGNORECASE):
            return canonical
    return default


def parse_github_pr_url(pr_url: str) -> tuple[str, str, int]:
    m = re.match(r"https?://github\.com/([^/]+)/([^/]+)/pull/(\d+)", pr_url.strip())
    if not m:
        raise ValueError(f"Unsupported GitHub PR URL: {pr_url!r}")
    return m.group(1), m.group(2), int(m.group(3))


def github_api_get(endpoint: str, token: str | None = None) -> Any:
    """Query GitHub REST API via token or fallback to `gh api`."""
    if token:
        req = Request(
            f"https://api.github.com{endpoint}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "User-Agent": "ai-review-benchmarks",
            },
        )
        try:
            with urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            if err.code in (429, 500, 502, 503):
                raise TransientProviderError(f"GitHub API HTTP {err.code} on {endpoint}") from err
            if err.code == 403 and "rate limit" in (err.read().decode("utf-8", errors="ignore")).lower():
                raise TransientProviderError(f"GitHub API rate limited on {endpoint}") from err
            raise ProviderError(f"GitHub API error {err.code} on {endpoint}") from err
        except URLError as err:
            raise TransientProviderError(f"Network error calling GitHub API: {err}") from err

    try:
        out = subprocess.check_output(["gh", "api", endpoint], text=True)
        return json.loads(out)
    except subprocess.CalledProcessError as err:
        raise TransientProviderError(f"gh api {endpoint} failed: {err}") from err


def collect_github_comment_findings(
    provider_name: str,
    raw_payload: dict[str, Any],
    request: ReviewRequest,
    non_defect_markers: tuple[str, ...] = (),
) -> tuple[list[ParsedFinding], list[str], str | None, str]:
    """Shared GitHub PR review & comment extractor used by GitHub-based adapters."""
    pr_url = raw_payload.get("pr", {}).get("html_url") or request.pr_url
    comment_urls: list[str] = []
    findings: list[ParsedFinding] = []
    summary_parts: list[str] = []
    review_url: str | None = None

    for idx, review in enumerate(raw_payload.get("reviews", []) or [], start=1):
        if review.get("html_url") and review_url is None:
            review_url = review["html_url"]
        body = (review.get("body") or "").strip()
        if body:
            summary_parts.append(body)
            lowered = body.lower()
            if not any(m in lowered for m in non_defect_markers):
                # Only treat substantive review bodies as findings if no inline comments exist or explicitly marked
                if not raw_payload.get("review_comments") and any(
                    k in lowered for k in ("bug", "issue", "fail", "error", "warning", "risk", "skip", "drop", "reject", "stall")
                ):
                    if review.get("html_url"):
                        comment_urls.append(review["html_url"])
                    findings.append(
                        ParsedFinding(
                            finding_id=f"{provider_name}-{request.case_id}-R{idx}",
                            title=body.splitlines()[0][:120],
                            body=body,
                            severity=extract_severity_from_text(body),
                            is_defect_claim=True,
                            comment_url=review.get("html_url"),
                            raw_comment_id=str(review.get("id", "")),
                        )
                    )

    for idx, comment in enumerate(raw_payload.get("review_comments", []) or [], start=1):
        body = (comment.get("body") or "").strip()
        if not body:
            continue
        url = comment.get("html_url")
        if url:
            comment_urls.append(url)
        sev = comment.get("severity") or extract_severity_from_text(body)
        is_defect = not any(m in body.lower() for m in non_defect_markers) and sev != "info"
        findings.append(
            ParsedFinding(
                finding_id=f"{provider_name}-{request.case_id}-C{idx}",
                title=body.splitlines()[0][:120],
                body=body,
                file=comment.get("path"),
                line=comment.get("line") or comment.get("original_line"),
                severity=sev,
                is_defect_claim=is_defect,
                comment_url=url,
                raw_comment_id=str(comment.get("id", "")),
            )
        )

    return findings, comment_urls, review_url, "\n\n".join(summary_parts)
