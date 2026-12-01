"""CodeRabbit AI PR reviewer adapter."""

import re
from typing import Any

from benchmark.models import NormalizedReview, ParsedFinding
from providers.base import (
    ReviewRequest,
    ReviewerAdapter,
    collect_github_comment_findings,
    extract_severity_from_text,
)


CODERABBIT_WALKTHROUGH_MARKERS = (
    "<!-- walkthrough_start -->",
    "summary by coderabbit",
    "walkthrough",
    "poem",
    "actionable comments posted: 0",
)


class CodeRabbitAdapter(ReviewerAdapter):
    """Adapter for CodeRabbit PR reviews, filtering boilerplate walkthrough summaries."""

    def parse_raw_payload(self, raw_payload: dict[str, Any], request: ReviewRequest) -> NormalizedReview:
        findings, comment_urls, review_url, summary_text = collect_github_comment_findings(
            provider_name=self.config.name,
            raw_payload=raw_payload,
            request=request,
            non_defect_markers=CODERABBIT_WALKTHROUGH_MARKERS,
        )

        # Normalize CodeRabbit-specific severity emojis/callouts (e.g. ⚠️ Potential issue, 🛠️ Refactor)
        normalized_findings: list[ParsedFinding] = []
        for f in findings:
            lowered = f.body.lower()
            if "nitpick" in lowered or "🧹" in f.body:
                sev = "info"
                is_defect = False
            elif "potential issue" in lowered or "⚠️" in f.body or "🔴" in f.body:
                sev = extract_severity_from_text(re.sub(r"potential issue", "high", f.body, flags=re.IGNORECASE))
                is_defect = True
            else:
                sev = f.severity
                is_defect = f.is_defect_claim
            normalized_findings.append(
                ParsedFinding(
                    finding_id=f.finding_id,
                    title=f.title,
                    body=f.body,
                    file=f.file,
                    line=f.line,
                    severity=sev,
                    is_defect_claim=is_defect,
                    comment_url=f.comment_url,
                    raw_comment_id=f.raw_comment_id,
                )
            )

        return NormalizedReview(
            provider=self.config.name,
            case_id=request.case_id,
            context=request.context,
            attempt=request.attempt,
            pr_url=raw_payload.get("pr", {}).get("html_url") or request.pr_url,
            review_url=review_url,
            comment_urls=comment_urls,
            model_or_plan=raw_payload.get("model") or self.config.model or self.config.plan,
            findings=normalized_findings,
            summary_text=summary_text,
            raw_payload=raw_payload,
        )
