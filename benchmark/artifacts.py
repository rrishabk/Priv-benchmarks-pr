"""End-to-end artifact persistence and run report generation."""

import json
import math
from pathlib import Path
from typing import Any

from benchmark.models import AttemptRecord, AttemptStatus, NormalizedReview
from benchmark.rubric import aggregate_provider_scores
from benchmark.state import atomic_write_json


def _stddev(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    return round(math.sqrt(var), 4)


def compute_pair_variance(attempt_scores: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Measure non-determinism across repeated completed attempts for one (provider, case) pair."""
    if len(attempt_scores) < 2:
        return None

    tps = [float(s["counts"]["true_positives"]) for s in attempt_scores]
    fps = [float(s["counts"]["false_positives"]) for s in attempt_scores]
    f1s = [
        float(s["metrics"]["f1"])
        for s in attempt_scores
        if s["metrics"].get("f1") is not None
    ]

    signatures: list[tuple[tuple[str, ...], int]] = []
    for s in attempt_scores:
        matched_ids = tuple(
            sorted(
                {
                    d["expected_finding_id"]
                    for d in s.get("finding_decisions", [])
                    if d.get("outcome") in ("TRUE_POSITIVE", "CONTEXT_APPROPRIATE_DEFERRAL")
                    and d.get("expected_finding_id")
                }
            )
        )
        signatures.append((matched_ids, int(s["counts"]["false_positives"])))

    counts_by_sig: dict[tuple[tuple[str, ...], int], int] = {}
    for sig in signatures:
        counts_by_sig[sig] = counts_by_sig.get(sig, 0) + 1
    modal_count = max(counts_by_sig.values())

    return {
        "attempt_count": len(attempt_scores),
        "is_deterministic": len(counts_by_sig) == 1,
        "verdict_agreement_rate": round(modal_count / len(attempt_scores), 4),
        "tp_stddev": _stddev(tps),
        "fp_stddev": _stddev(fps),
        "f1_stddev": _stddev(f1s) if len(f1s) >= 2 else 0.0,
    }


def attempt_artifact_dir(run_dir: Path, provider: str, case_id: str, attempt: int) -> Path:
    """Return deterministic artifact directory runs/<run_id>/artifacts/<provider>/<case>/attempt_<n>."""
    return run_dir / "artifacts" / provider / case_id / f"attempt_{attempt}"


def save_attempt_artifacts(
    run_dir: Path,
    record: AttemptRecord,
    review: NormalizedReview,
    score: dict[str, Any],
    isolation_audit: dict[str, Any],
) -> Path:
    """Persist raw payload, parsed findings, judge/rubric evidence, and isolation check."""
    out_dir = attempt_artifact_dir(run_dir, record.provider, record.case_id, record.attempt)
    out_dir.mkdir(parents=True, exist_ok=True)

    atomic_write_json(out_dir / "raw_payload.json", review.raw_payload)
    atomic_write_json(
        out_dir / "parsed_findings.json",
        {
            "provider": review.provider,
            "case_id": review.case_id,
            "context": review.context,
            "attempt": review.attempt,
            "model_or_plan": review.model_or_plan,
            "pr_url": review.pr_url,
            "review_url": review.review_url,
            "comment_urls": review.comment_urls,
            "summary_text": review.summary_text,
            "findings": [f.to_dict() for f in review.findings],
        },
    )
    atomic_write_json(out_dir / "scoring_evidence.json", score)
    atomic_write_json(out_dir / "isolation_check.json", isolation_audit)

    # Also write a concise pointer file at <provider>/<case>/latest.json for quick lookup
    case_root = out_dir.parent
    atomic_write_json(
        case_root / "latest.json",
        {
            "latest_attempt": record.attempt,
            "status": record.status,
            "artifact_dir": str(out_dir.relative_to(run_dir)).replace("\\", "/"),
            "pr_url": review.pr_url,
            "comment_urls": review.comment_urls,
            "metrics": score["metrics"],
            "counts": score["counts"],
        },
    )
    return out_dir


def save_failure_artifact(
    run_dir: Path,
    record: AttemptRecord,
    status: AttemptStatus,
    error_detail: dict[str, Any],
    isolation_audit: dict[str, Any] | None = None,
) -> Path:
    """Persist error/quota/timeout raw diagnostics so non-completed attempts stay traceable."""
    out_dir = attempt_artifact_dir(run_dir, record.provider, record.case_id, record.attempt)
    out_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        out_dir / "terminal_error.json",
        {
            "provider": record.provider,
            "case_id": record.case_id,
            "context": record.context,
            "attempt": record.attempt,
            "status": status.value,
            **error_detail,
        },
    )
    if isolation_audit is not None:
        atomic_write_json(out_dir / "isolation_check.json", isolation_audit)
    return out_dir


def generate_run_report(run_dir: Path, manifest: dict[str, Any], attempts: dict[str, AttemptRecord]) -> tuple[Path, Path]:
    """Generate machine-readable report.json and human-readable report.md with traceability links."""
    providers: list[str] = manifest["providers"]
    cases: list[str] = manifest["cases"]

    provider_summaries: dict[str, Any] = {}
    matrix: dict[str, dict[str, Any]] = {}

    for provider in providers:
        matrix[provider] = {}
        completed_scores: list[dict[str, Any]] = []
        status_counts = {s.value: 0 for s in AttemptStatus}

        for rec in attempts.values():
            if rec.provider != provider:
                continue
            status_counts[rec.status] = status_counts.get(rec.status, 0) + 1

        for case_id in cases:
            case_recs = [
                r for r in attempts.values()
                if r.provider == provider and r.case_id == case_id
            ]
            case_recs.sort(key=lambda r: r.attempt)
            latest = case_recs[-1] if case_recs else None

            pair_scores: list[dict[str, Any]] = []
            attempt_refs: list[dict[str, Any]] = []
            for rec in case_recs:
                attempt_refs.append(
                    {
                        "attempt": rec.attempt,
                        "status": rec.status,
                        "pr_url": rec.pr_url,
                        "artifact_dir": rec.artifact_dir,
                    }
                )
                if rec.status == AttemptStatus.COMPLETED.value and rec.artifact_dir:
                    sp = run_dir / rec.artifact_dir / "scoring_evidence.json"
                    if sp.exists():
                        pair_scores.append(json.loads(sp.read_text(encoding="utf-8")))

            pair_variance = compute_pair_variance(pair_scores)

            if latest and latest.status == AttemptStatus.COMPLETED.value and latest.artifact_dir:
                score_path = run_dir / latest.artifact_dir / "scoring_evidence.json"
                if score_path.exists():
                    score_obj = json.loads(score_path.read_text(encoding="utf-8"))
                    completed_scores.append(score_obj)
                    matrix[provider][case_id] = {
                        "status": latest.status,
                        "attempt": latest.attempt,
                        "pr_url": latest.pr_url,
                        "artifact_dir": latest.artifact_dir,
                        "counts": score_obj["counts"],
                        "metrics": score_obj["metrics"],
                        "variance": pair_variance,
                        "attempts": attempt_refs,
                    }
                    continue
            matrix[provider][case_id] = {
                "status": latest.status if latest else AttemptStatus.UNATTEMPTED.value,
                "attempt": latest.attempt if latest else 0,
                "pr_url": latest.pr_url if latest else None,
                "artifact_dir": latest.artifact_dir if latest else None,
                "error": latest.error_message if latest else None,
                "variance": pair_variance,
                "attempts": attempt_refs,
            }

        pair_variances = [
            cell["variance"]
            for cell in matrix[provider].values()
            if cell.get("variance") is not None
        ]
        det_pairs = sum(1 for v in pair_variances if v["is_deterministic"])
        variance_summary = {
            "multi_attempt_pairs": len(pair_variances),
            "deterministic_pairs": det_pairs,
            "determinism_rate": round(det_pairs / len(pair_variances), 4) if pair_variances else None,
            "mean_f1_stddev": round(sum(v["f1_stddev"] for v in pair_variances) / len(pair_variances), 4)
            if pair_variances
            else None,
            "max_tp_stddev": max((v["tp_stddev"] for v in pair_variances), default=None),
        }

        provider_summaries[provider] = {
            "status_counts": status_counts,
            "aggregate": aggregate_provider_scores(completed_scores),
            "variance_summary": variance_summary,
        }

    report_obj = {
        "schema_version": "1.0.0",
        "run_id": manifest["run_id"],
        "config_hash": manifest["config_hash"],
        "rubric_hash": manifest["rubric_hash"],
        "ground_truth_hash": manifest["ground_truth_hash"],
        "context": manifest["context"],
        "providers": provider_summaries,
        "matrix": matrix,
    }
    report_json_path = run_dir / "report.json"
    atomic_write_json(report_json_path, report_obj)

    lines = [
        f"# Benchmark Run `{manifest['run_id']}`",
        "",
        f"- **Context**: `{manifest['context']}`",
        f"- **Locked Config Hash**: `{manifest['config_hash']}`",
        f"- **Rubric Hash**: `{manifest['rubric_hash']}`",
        f"- **Ground Truth Hash**: `{manifest['ground_truth_hash']}`",
        "",
        "## Provider Coverage & Metrics",
        "",
        "| Provider | Completed | Quota Stop | Error | Timeout | Unattempted | Precision | Recall | F1 | Sev Acc | Quiet Acc |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for provider in providers:
        ps = provider_summaries[provider]
        sc = ps["status_counts"]
        m = ps["aggregate"]["metrics"]
        fmt = lambda v: "-" if v is None else f"{v:.3f}"
        lines.append(
            f"| `{provider}` | {sc['COMPLETED']} | {sc['QUOTA_STOP']} | {sc['ERROR']} | "
            f"{sc['TIMEOUT']} | {sc['UNATTEMPTED']} | {fmt(m['precision'])} | {fmt(m['recall'])} | "
            f"{fmt(m['f1'])} | {fmt(m['severity_accuracy'])} | {fmt(m['quiet_review_accuracy'])} |"
        )

    lines.extend(["", "## Provider-by-Case Matrix", ""])
    header = "| Provider | " + " | ".join(cases) + " |"
    sep = "| --- | " + " | ".join(["---"] * len(cases)) + " |"
    lines.extend([header, sep])
    for provider in providers:
        cells = []
        for case_id in cases:
            cell = matrix[provider][case_id]
            status = cell["status"]
            if status == "COMPLETED" and cell.get("artifact_dir"):
                c = cell["counts"]
                label = f"TP:{c['true_positives']} FP:{c['false_positives']} FN:{c['false_negatives']}"
                cells.append(f"[{label}]({cell['artifact_dir']}/scoring_evidence.json)")
            elif cell.get("artifact_dir"):
                cells.append(f"[{status}]({cell['artifact_dir']}/terminal_error.json)")
            else:
                cells.append(status)
        lines.append(f"| `{provider}` | " + " | ".join(cells) + " |")

    report_md_path = run_dir / "report.md"
    report_md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_json_path, report_md_path
