"""Greptile AI PR reviewer adapter."""

from typing import Any

from benchmark.models import NormalizedReview, ParsedFinding
from providers.base import (
    ReviewRequest,
    ReviewerAdapter,
    collect_github_comment_findings,
    extract_severity_from_text,
)


class GreptileAdapter(ReviewerAdapter):
    """Adapter for Greptile PR reviews (GitHub PR comments/summary or Greptile API JSON)."""

    def parse_raw_payload(self, raw_payload: dict[str, Any], request: ReviewRequest) -> NormalizedReview:
        if "comments" in raw_payload and isinstance(raw_payload["comments"], list):
            findings: list[ParsedFinding] = []
            comment_urls: list[str] = []
            for idx, item in enumerate(raw_payload["comments"], start=1):
                body = (item.get("body") or item.get("comment") or "").strip()
                if not body:
                    continue
                url = item.get("html_url") or item.get("url")
                if url:
                    comment_urls.append(url)
                sev = item.get("severity") or extract_severity_from_text(body)
                findings.append(
                    ParsedFinding(
                        finding_id=f"greptile-{request.case_id}-{idx}",
                        title=body.splitlines()[0][:120],
                        body=body,
                        file=item.get("file") or item.get("path"),
                        line=item.get("line"),
                        severity=sev,
                        is_defect_claim=sev != "info",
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
            non_defect_markers=("confidence score: 5/5", "no major issues found"),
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
