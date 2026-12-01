"""Template adapter for onboarding additional free-tier AI code reviewers.

How to add a new provider:
1. Copy this file to `providers/<provider_name>.py` and rename `TemplateReviewerAdapter`.
2. Implement `parse_raw_payload` (and `_fetch_live_payload` if not using GitHub PR polling).
3. Add one entry under `providers` in `providers.json` pointing `"adapter"` to your class.
"""

from typing import Any

from benchmark.models import NormalizedReview
from providers.base import ReviewRequest, ReviewerAdapter, collect_github_comment_findings


class TemplateReviewerAdapter(ReviewerAdapter):
    """Generic GitHub-PR-compatible reviewer adapter template."""

    def parse_raw_payload(self, raw_payload: dict[str, Any], request: ReviewRequest) -> NormalizedReview:
        findings, comment_urls, review_url, summary_text = collect_github_comment_findings(
            provider_name=self.config.name,
            raw_payload=raw_payload,
            request=request,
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
