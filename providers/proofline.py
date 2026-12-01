"""Proofline AI PR reviewer adapter."""

from typing import Any

from benchmark.models import NormalizedReview, ParsedFinding
from providers.base import (
    ReviewRequest,
    ReviewerAdapter,
    collect_github_comment_findings,
    extract_severity_from_text,
)


class ProoflineAdapter(ReviewerAdapter):
    """Adapter for Proofline PR reviews (structured Proofline payload or GitHub PR comments)."""

    def parse_raw_payload(self, raw_payload: dict[str, Any], request: ReviewRequest) -> NormalizedReview:
        # Support structured Proofline JSON payloads (webhook/API) as well as GitHub PR payloads.
        if "findings" in raw_payload and isinstance(raw_payload["findings"], list):
            findings: list[ParsedFinding] = []
            comment_urls: list[str] = []
            for idx, item in enumerate(raw_payload["findings"], start=1):
                url = item.get("comment_url") or item.get("url")
                if url:
                    comment_urls.append(url)
                body = item.get("description") or item.get("body") or ""
                sev = item.get("severity") or extract_severity_from_text(body)
                findings.append(
                    ParsedFinding(
                        finding_id=str(item.get("id") or f"proofline-{request.case_id}-{idx}"),
                        title=item.get("title") or body.splitlines()[0][:120],
                        body=body,
                        file=item.get("file") or item.get("path"),
                        line=item.get("line"),
                        severity=sev,
                        is_defect_claim=bool(item.get("is_defect_claim", sev != "info")),
                        comment_url=url,
                        raw_comment_id=str(item.get("id", "")),
                    )
                )
            return NormalizedReview(
                provider=self.config.name,
                case_id=request.case_id,
                context=request.context,
                attempt=request.attempt,
                pr_url=raw_payload.get("pr_url") or request.pr_url,
                review_url=raw_payload.get("review_url"),
                comment_urls=comment_urls,
                model_or_plan=raw_payload.get("model") or self.config.model or self.config.plan,
                findings=findings,
                summary_text=raw_payload.get("summary", ""),
                raw_payload=raw_payload,
            )

        findings, comment_urls, review_url, summary_text = collect_github_comment_findings(
            provider_name=self.config.name,
            raw_payload=raw_payload,
            request=request,
            non_defect_markers=("looks good to ship", "no issues found"),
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
            findings=findings,
            summary_text=summary_text,
            raw_payload=raw_payload,
        )
