"""Core benchmark execution, retry/quota handling, and re-scoring orchestration."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from typing import Any, Callable

from benchmark.artifacts import (
    attempt_artifact_dir,
    generate_run_report,
    save_attempt_artifacts,
    save_failure_artifact,
)
from benchmark.isolation import (
    IsolationViolationError,
    build_isolated_pr_payload,
    collect_unavoidable_metadata_exposure,
    verify_branch_isolation,
)
from benchmark.models import AttemptRecord, AttemptStatus, NormalizedReview, ParsedFinding
from benchmark.rubric import load_and_lock_config, score_review
from benchmark.state import RunStateStore, execute_with_backoff, utc_now_iso
from providers import (
    ProviderError,
    ProviderTimeoutError,
    QuotaExceededError,
    ReviewRequest,
    ReviewerAdapter,
    TransientProviderError,
    instantiate_adapter,
    load_provider_configs,
)


def default_run_id() -> str:
    return datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%SZ")


def normalize_case_id(raw: str) -> str:
    """Normalize 'case-1', 'case-01', '1', or '01' to two-digit '01'."""
    cleaned = raw.strip().lower()
    m = re.fullmatch(r"(?:case[-_]?)?(\d+)", cleaned)
    if not m:
        return raw.strip()
    return f"{int(m.group(1)):02d}"


def normalize_case_ids(raw_cases: list[str]) -> list[str]:
    return [normalize_case_id(c) for c in raw_cases]


class DryRunAdapter(ReviewerAdapter):
    """Offline smoke-test adapter that exercises isolation, scoring, and artifacts without external calls."""

    def __init__(self, config, ground_truth: dict[str, Any]) -> None:
        super().__init__(config)
        self.ground_truth = ground_truth

    def review(self, request: ReviewRequest) -> NormalizedReview:
        pr_url = request.pr_url or f"https://dry-run.local/{self.config.name}/pull/{int(request.case_id)}"
        case_spec = self.ground_truth["cases"][request.case_id]
        expected = case_spec["contexts"][request.context]["expected_findings"]

        findings: list[ParsedFinding] = []
        comment_urls: list[str] = []
        for idx, ef in enumerate(expected, start=1):
            c_url = f"{pr_url}#discussion_r{idx}"
            comment_urls.append(c_url)
            keywords_hint = " ".join(group[0] for group in ef["keyword_groups"])
            findings.append(
                ParsedFinding(
                    finding_id=f"dryrun-{self.config.name}-{request.case_id}-{idx}",
                    title=f"[DRY-RUN] {ef['summary'][:80]}",
                    body=f"[DRY-RUN] Simulated finding on {ef['file']}: {ef['summary']} ({keywords_hint})",
                    file=ef["file"],
                    line=1,
                    severity=ef["severity"],
                    is_defect_claim=True,
                    comment_url=c_url,
                    raw_comment_id=f"dryrun-{idx}",
                )
            )

        raw_payload = {
            "dry_run": True,
            "provider": self.config.name,
            "case_id": request.case_id,
            "context": request.context,
            "attempt": request.attempt,
            "pr_url": pr_url,
            "patched_files": request.payload.patched_files,
            "findings": [f.to_dict() for f in findings],
        }
        return NormalizedReview(
            provider=self.config.name,
            case_id=request.case_id,
            context=request.context,
            attempt=request.attempt,
            pr_url=pr_url,
            review_url=f"{pr_url}#pullrequestreview-1",
            comment_urls=comment_urls,
            model_or_plan=f"{self.config.model or self.config.name} (dry-run)",
            findings=findings,
            summary_text=f"Dry-run smoke output for {self.config.name} case {request.case_id}.",
            raw_payload=raw_payload,
        )

    def parse_raw_payload(self, raw_payload: dict[str, Any], request: ReviewRequest) -> NormalizedReview:
        raise NotImplementedError


def _resolve_replay_path(replay_dir: Path | None, provider: str, case_id: str, attempt: int) -> Path | None:
    if replay_dir is None:
        return None
    candidates = [
        replay_dir / provider / case_id / f"attempt_{attempt}.json",
        replay_dir / provider / f"{case_id}.json",
        replay_dir / f"{provider}_{case_id}.json",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def _load_judge_overrides(artifact_dir: Path) -> dict[str, dict[str, Any]]:
    override_path = artifact_dir / "judge_overrides.json"
    if not override_path.exists():
        return {}
    return json.loads(override_path.read_text(encoding="utf-8"))


def run_benchmark(
    repo_root: Path,
    runs_dir: Path | None = None,
    rubric_path: Path | None = None,
    ground_truth_path: Path | None = None,
    providers_path: Path | None = None,
    run_id: str | None = None,
    resume_run_id: str | None = None,
    providers_filter: list[str] | None = None,
    cases_filter: list[str] | None = None,
    context: str = "code-only",
    repeats: int = 1,
    replay_dir: Path | None = None,
    pr_map: dict[str, dict[str, str]] | None = None,
    review_repos: dict[str, Path] | None = None,
    max_retries: int = 2,
    backoff_base: float = 1.0,
    backoff_multiplier: float = 2.0,
    backoff_max: float = 16.0,
    retry_quota: bool = False,
    dry_run: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
    adapter_overrides: dict[str, ReviewerAdapter] | None = None,
) -> tuple[RunStateStore, Path, Path]:
    """Execute a new benchmark run or resume an interrupted one crash-safely."""
    runs_dir = runs_dir or (repo_root / "runs")
    rubric_path = rubric_path or (repo_root / "rubric.json")
    ground_truth_path = ground_truth_path or (repo_root / "ground_truth.json")
    providers_path = providers_path or (repo_root / "providers.json")

    rubric, ground_truth, config_hashes = load_and_lock_config(rubric_path, ground_truth_path)
    all_configs = load_provider_configs(providers_path)
    all_provider_names = list(all_configs.keys())

    if context not in rubric["context_conditions"]:
        raise ValueError(f"Unsupported context {context!r}; expected one of {rubric['context_conditions']}")

    backoff_cfg = {
        "max_retries": max_retries,
        "base_seconds": backoff_base,
        "multiplier": backoff_multiplier,
        "max_seconds": backoff_max,
    }

    if resume_run_id:
        run_dir = runs_dir / resume_run_id
        store = RunStateStore.load_for_resume(run_dir, expected_config_hash=config_hashes["config_hash"])
        if retry_quota:
            store.provider_halted.clear()
            store.save_state()
        context = store.manifest["context"]
        backoff_cfg = store.manifest.get("backoff", backoff_cfg)
        dry_run = dry_run or bool(store.manifest.get("dry_run", False))
    else:
        rid = run_id or default_run_id()
        selected_providers = providers_filter or [
            name for name, cfg in all_configs.items() if cfg.enabled
        ]
        unknown_p = [p for p in selected_providers if p not in all_configs]
        if unknown_p:
            raise ValueError(f"Unknown providers: {unknown_p}")

        selected_cases = normalize_case_ids(cases_filter) if cases_filter else sorted(ground_truth["cases"].keys())
        unknown_c = [c for c in selected_cases if c not in ground_truth["cases"]]
        if unknown_c:
            raise ValueError(f"Unknown cases: {unknown_c}")

        mode_label = "dry-run" if dry_run else ("replay" if replay_dir else "live")
        exposures = collect_unavoidable_metadata_exposure(
            mode=mode_label,
            providers=selected_providers,
            context=context,
        )
        run_dir = runs_dir / rid
        store = RunStateStore.create_new(
            run_dir=run_dir,
            run_id=rid,
            providers=selected_providers,
            cases=selected_cases,
            context=context,
            repeats=repeats,
            config_hashes=config_hashes,
            rubric_id=rubric["rubric_id"],
            dataset_id=ground_truth["dataset_id"],
            backoff_config=backoff_cfg,
            metadata_exposure=exposures,
        )
        store.manifest["dry_run"] = dry_run
        store.save_manifest()

    adapters: dict[str, ReviewerAdapter] = {}
    for pname in store.manifest["providers"]:
        if adapter_overrides and pname in adapter_overrides:
            adapters[pname] = adapter_overrides[pname]
        elif dry_run:
            adapters[pname] = DryRunAdapter(all_configs[pname], ground_truth)
        else:
            adapters[pname] = instantiate_adapter(all_configs[pname])

    pr_map = pr_map or {}
    review_repos = review_repos or {}

    for rec in store.pending_attempts(retry_quota=retry_quota):
        if not retry_quota and store.is_provider_halted(rec.provider):
            continue

        rec.started_at = utc_now_iso()
        isolation_audit: dict[str, Any] | None = None

        try:
            payload, isolation_audit = build_isolated_pr_payload(
                repo_root=repo_root,
                case_id=rec.case_id,
                context=rec.context,
                provider_name=rec.provider,
                all_providers=all_provider_names,
            )

            # Optional git branch/tree isolation audit when a provider review repo checkout is supplied
            if rec.provider in review_repos:
                branch_audit = verify_branch_isolation(
                    repo_path=review_repos[rec.provider],
                    base_ref=all_configs[rec.provider].base_branch,
                    head_ref=f"case-{rec.case_id}",
                    provider_name=rec.provider,
                    all_providers=all_provider_names,
                )
                isolation_audit["branch_audit"] = branch_audit
                rec.base_commit = branch_audit["base_commit"]
                rec.head_commit = branch_audit["head_commit"]

            store.record_isolation_audit(rec.key(), isolation_audit)
            if not isolation_audit.get("passed"):
                raise IsolationViolationError(f"Pre-PR isolation audit failed for {rec.key()}")

            replay_path = _resolve_replay_path(replay_dir, rec.provider, rec.case_id, rec.attempt)
            pr_url = pr_map.get(rec.provider, {}).get(rec.case_id)
            req = ReviewRequest(
                run_id=store.manifest["run_id"],
                case_id=rec.case_id,
                context=rec.context,
                attempt=rec.attempt,
                payload=payload,
                base_commit=rec.base_commit,
                head_commit=rec.head_commit,
                pr_url=pr_url,
                replay_payload_path=replay_path,
            )

            adapter = adapters[rec.provider]
            review, retries_used = execute_with_backoff(
                fn=lambda: adapter.review(req),
                max_retries=int(backoff_cfg["max_retries"]),
                base_seconds=float(backoff_cfg["base_seconds"]),
                multiplier=float(backoff_cfg["multiplier"]),
                max_seconds=float(backoff_cfg["max_seconds"]),
                sleep_fn=sleep_fn,
                transient_exceptions=(TransientProviderError,),
            )

            art_dir = attempt_artifact_dir(run_dir, rec.provider, rec.case_id, rec.attempt)
            overrides = _load_judge_overrides(art_dir)
            score = score_review(
                review=review,
                rubric=rubric,
                ground_truth=ground_truth,
                config_hash=config_hashes["config_hash"],
                overrides=overrides,
            )

            rec.status = AttemptStatus.COMPLETED.value
            rec.retries_used = retries_used
            rec.finished_at = utc_now_iso()
            rec.pr_url = review.pr_url
            rec.comment_urls = review.comment_urls
            rec.error_message = None
            rec.artifact_dir = str(art_dir.relative_to(run_dir)).replace("\\", "/")
            rec.score_summary = score["metrics"]

            save_attempt_artifacts(run_dir, rec, review, score, isolation_audit)
            store.update_attempt(rec)

        except KeyboardInterrupt:
            # Leave interrupted attempt UNATTEMPTED and persist partial progress cleanly
            rec.started_at = None
            rec.status = AttemptStatus.UNATTEMPTED.value
            store.save_state()
            generate_run_report(run_dir, store.manifest, store.attempts)
            raise

        except QuotaExceededError as err:
            rec.status = AttemptStatus.QUOTA_STOP.value
            rec.finished_at = utc_now_iso()
            rec.error_message = str(err)
            art_dir = save_failure_artifact(
                run_dir,
                rec,
                AttemptStatus.QUOTA_STOP,
                {"error_type": type(err).__name__, "message": str(err)},
                isolation_audit,
            )
            rec.artifact_dir = str(art_dir.relative_to(run_dir)).replace("\\", "/")
            store.update_attempt(rec)
            store.halt_provider_on_quota(rec.provider, rec.case_id, str(err))

        except ProviderTimeoutError as err:
            rec.status = AttemptStatus.TIMEOUT.value
            rec.retries_used = int(backoff_cfg["max_retries"])
            rec.finished_at = utc_now_iso()
            rec.error_message = str(err)
            art_dir = save_failure_artifact(
                run_dir,
                rec,
                AttemptStatus.TIMEOUT,
                {"error_type": type(err).__name__, "message": str(err), "retries_used": rec.retries_used},
                isolation_audit,
            )
            rec.artifact_dir = str(art_dir.relative_to(run_dir)).replace("\\", "/")
            store.update_attempt(rec)

        except (TransientProviderError, ProviderError, IsolationViolationError, Exception) as err:
            rec.status = AttemptStatus.ERROR.value
            if isinstance(err, TransientProviderError):
                rec.retries_used = int(backoff_cfg["max_retries"])
            rec.finished_at = utc_now_iso()
            rec.error_message = str(err)
            art_dir = save_failure_artifact(
                run_dir,
                rec,
                AttemptStatus.ERROR,
                {"error_type": type(err).__name__, "message": str(err), "retries_used": rec.retries_used},
                isolation_audit,
            )
            rec.artifact_dir = str(art_dir.relative_to(run_dir)).replace("\\", "/")
            store.update_attempt(rec)

    report_json, report_md = generate_run_report(run_dir, store.manifest, store.attempts)
    return store, report_json, report_md


def rescore_run(
    repo_root: Path,
    run_id: str,
    runs_dir: Path | None = None,
    rubric_path: Path | None = None,
    ground_truth_path: Path | None = None,
) -> tuple[Path, Path]:
    """Re-score completed attempts from saved parsed_findings.json under the locked rubric."""
    runs_dir = runs_dir or (repo_root / "runs")
    rubric_path = rubric_path or (repo_root / "rubric.json")
    ground_truth_path = ground_truth_path or (repo_root / "ground_truth.json")

    rubric, ground_truth, config_hashes = load_and_lock_config(rubric_path, ground_truth_path)
    run_dir = runs_dir / run_id
    store = RunStateStore.load_for_resume(run_dir, expected_config_hash=config_hashes["config_hash"])

    for rec in store.attempts.values():
        if rec.status != AttemptStatus.COMPLETED.value or not rec.artifact_dir:
            continue
        art_dir = run_dir / rec.artifact_dir
        parsed_data = json.loads((art_dir / "parsed_findings.json").read_text(encoding="utf-8"))
        raw_payload = json.loads((art_dir / "raw_payload.json").read_text(encoding="utf-8"))
        findings = [ParsedFinding(**f) for f in parsed_data.get("findings", [])]
        review = NormalizedReview(
            provider=parsed_data["provider"],
            case_id=parsed_data["case_id"],
            context=parsed_data["context"],
            attempt=parsed_data["attempt"],
            pr_url=parsed_data.get("pr_url"),
            review_url=parsed_data.get("review_url"),
            comment_urls=parsed_data.get("comment_urls", []),
            model_or_plan=parsed_data.get("model_or_plan"),
            findings=findings,
            summary_text=parsed_data.get("summary_text", ""),
            raw_payload=raw_payload,
        )
        overrides = _load_judge_overrides(art_dir)
        score = score_review(review, rubric, ground_truth, config_hashes["config_hash"], overrides=overrides)
        isolation_audit = json.loads((art_dir / "isolation_check.json").read_text(encoding="utf-8"))
        save_attempt_artifacts(run_dir, rec, review, score, isolation_audit)
        rec.score_summary = score["metrics"]
        store.update_attempt(rec)

    return generate_run_report(run_dir, store.manifest, store.attempts)
