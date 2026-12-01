"""Compile runs/, rubric.json, ground_truth.json, cases/, and AWS receipts for the dashboard."""

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from benchmark.artifacts import compute_pair_variance
from benchmark.rubric import load_and_lock_config


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _parse_iso_seconds(start_iso: str | None, end_iso: str | None) -> float | None:
    if not start_iso or not end_iso:
        return None
    try:
        t0 = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        return round(max(0.0, (t1 - t0).total_seconds()), 3)
    except ValueError:
        return None


def _derive_cell_verdict(
    status: str,
    scoring: dict[str, Any] | None,
    has_override: bool,
    terminal_error: dict[str, Any] | None,
) -> str:
    if has_override:
        return "DISPUTED"
    if status != "COMPLETED" or not scoring:
        return status
    counts = scoring.get("counts", {})
    if scoring.get("is_benign_case"):
        if counts.get("false_positives", 0) > 0:
            return "FALSE_POSITIVE"
        return "QUIET_TN"
    tp = counts.get("true_positives", 0)
    fp = counts.get("false_positives", 0)
    fn = counts.get("false_negatives", 0)
    if tp > 0 and fn == 0 and fp == 0:
        return "CAUGHT"
    if tp > 0 and fp > 0:
        return "DISPUTED"
    if tp > 0 and fn > 0:
        return "CAUGHT"
    if fp > 0 and tp == 0:
        return "FALSE_POSITIVE"
    return "MISSED"


def _load_cases(repo_root: Path, ground_truth: dict[str, Any]) -> dict[str, Any]:
    cases_out: dict[str, Any] = {}
    cases_dir = repo_root / "cases"
    for case_id, gt_case in sorted(ground_truth["cases"].items()):
        cdir = cases_dir / case_id
        title = (cdir / "title.txt").read_text(encoding="utf-8").strip() if (cdir / "title.txt").exists() else gt_case["title"]
        body = (cdir / "body.md").read_text(encoding="utf-8").strip() if (cdir / "body.md").exists() else ""
        patch = (cdir / "change.patch").read_text(encoding="utf-8") if (cdir / "change.patch").exists() else ""
        evidence = (cdir / "evidence.md").read_text(encoding="utf-8").strip() if (cdir / "evidence.md").exists() else None
        cases_out[case_id] = {
            "case_id": case_id,
            "title": title,
            "body": body,
            "patch": patch,
            "evidence": evidence,
            "is_benign": gt_case["is_benign"],
            "contexts": gt_case["contexts"],
        }
    return cases_out


def _load_aws_receipts(repo_root: Path, runs_dir: Path) -> list[dict[str, Any]]:
    receipt_files: list[Path] = []
    receipt_files.extend(sorted(repo_root.glob("aws-receipt-*.json")))
    if (repo_root / "receipts").is_dir():
        receipt_files.extend(sorted((repo_root / "receipts").glob("*.json")))
    if runs_dir.is_dir():
        receipt_files.extend(sorted(runs_dir.glob("*/aws_receipt*.json")))

    receipts: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for path in receipt_files:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            data = _read_json(path)
            if isinstance(data, dict) and ("aws" in data or "lambda_response" in data or "commit_sha" in data):
                try:
                    rel = str(path.relative_to(repo_root)).replace("\\", "/")
                except ValueError:
                    rel = path.name
                receipts.append({"source_file": rel, **data})
        except (OSError, ValueError):
            continue
    return receipts


def _load_run(run_dir: Path) -> dict[str, Any]:
    manifest = _read_json(run_dir / "manifest.json")
    state = _read_json(run_dir / "state.json")
    report = _read_json(run_dir / "report.json") if (run_dir / "report.json").exists() else None

    providers: list[str] = manifest.get("providers", [])
    cases: list[str] = manifest.get("cases", [])
    attempts_map: dict[str, Any] = state.get("attempts", {})

    # Index attempts by (provider, case_id) sorted by attempt number
    cell_attempts: dict[str, dict[str, list[dict[str, Any]]]] = {
        p: {c: [] for c in cases} for p in providers
    }
    pair_variance: dict[str, dict[str, dict[str, Any] | None]] = {
        p: {c: None for c in cases} for p in providers
    }
    latencies_by_provider: dict[str, list[float]] = {p: [] for p in providers}

    for rec in attempts_map.values():
        p = rec["provider"]
        c = rec["case_id"]
        cell_attempts.setdefault(p, {}).setdefault(c, [])

        art_rel = rec.get("artifact_dir")
        art_dir = (run_dir / art_rel) if art_rel else None
        raw_payload = None
        parsed_findings = None
        scoring_evidence = None
        isolation_check = None
        terminal_error = None
        judge_overrides = None

        if art_dir and art_dir.is_dir():
            if (art_dir / "raw_payload.json").exists():
                raw_payload = _read_json(art_dir / "raw_payload.json")
            if (art_dir / "parsed_findings.json").exists():
                parsed_findings = _read_json(art_dir / "parsed_findings.json")
            if (art_dir / "scoring_evidence.json").exists():
                scoring_evidence = _read_json(art_dir / "scoring_evidence.json")
            if (art_dir / "isolation_check.json").exists():
                isolation_check = _read_json(art_dir / "isolation_check.json")
            if (art_dir / "terminal_error.json").exists():
                terminal_error = _read_json(art_dir / "terminal_error.json")
            if (art_dir / "judge_overrides.json").exists():
                judge_overrides = _read_json(art_dir / "judge_overrides.json")

        duration_s = _parse_iso_seconds(rec.get("started_at"), rec.get("finished_at"))
        if duration_s is not None and rec.get("status") == "COMPLETED":
            latencies_by_provider.setdefault(p, []).append(duration_s)

        verdict = _derive_cell_verdict(
            status=rec.get("status", "UNATTEMPTED"),
            scoring=scoring_evidence,
            has_override=bool(judge_overrides),
            terminal_error=terminal_error,
        )

        cell_attempts[p][c].append(
            {
                **rec,
                "duration_seconds": duration_s,
                "verdict": verdict,
                "raw_payload": raw_payload,
                "parsed_findings": parsed_findings,
                "scoring_evidence": scoring_evidence,
                "isolation_check": isolation_check,
                "terminal_error": terminal_error,
                "judge_overrides": judge_overrides,
            }
        )

    for p in cell_attempts:
        for c in cell_attempts[p]:
            cell_attempts[p][c].sort(key=lambda item: item.get("attempt", 1))
            completed_scores = [
                a["scoring_evidence"]
                for a in cell_attempts[p][c]
                if a.get("status") == "COMPLETED" and a.get("scoring_evidence")
            ]
            pair_variance.setdefault(p, {})[c] = compute_pair_variance(completed_scores)

    # Coverage-honesty counters (distinct providers, distinct cases, completed pairs, reruns)
    completed_pairs: set[tuple[str, str]] = set()
    completed_providers: set[str] = set()
    completed_cases: set[str] = set()
    rerun_count = 0
    for rec in attempts_map.values():
        if rec.get("attempt", 1) > 1 and rec.get("status") != "UNATTEMPTED":
            rerun_count += 1
        if rec.get("status") == "COMPLETED":
            completed_pairs.add((rec["provider"], rec["case_id"]))
            completed_providers.add(rec["provider"])
            completed_cases.add(rec["case_id"])

    # Shared cases across all providers that completed at least 1 case
    shared_completed_cases = sorted(
        c
        for c in cases
        if providers and all(
            any(a.get("status") == "COMPLETED" for a in cell_attempts.get(p, {}).get(c, []))
            for p in providers
        )
    )

    # Enrich leaderboard stats from report.json + latencies + FP rate
    leaderboard: list[dict[str, Any]] = []
    report_providers = (report or {}).get("providers", {})
    for p in providers:
        pdata = report_providers.get(p, {})
        sc = pdata.get("status_counts", {})
        agg = pdata.get("aggregate", {})
        den = agg.get("denominators", {})
        met = agg.get("metrics", {})

        tp = den.get("true_positives", 0)
        fp = den.get("false_positives", 0)
        fp_rate = round(fp / (tp + fp), 4) if (tp + fp) > 0 else (0.0 if agg.get("cases_scored", 0) > 0 else None)

        lats = sorted(latencies_by_provider.get(p, []))
        median_lat = lats[len(lats) // 2] if lats else None

        p_vars = [v for v in pair_variance.get(p, {}).values() if v is not None]
        det_pairs = sum(1 for v in p_vars if v["is_deterministic"])
        var_summary = pdata.get("variance_summary") or {
            "multi_attempt_pairs": len(p_vars),
            "deterministic_pairs": det_pairs,
            "determinism_rate": round(det_pairs / len(p_vars), 4) if p_vars else None,
            "mean_f1_stddev": round(sum(v["f1_stddev"] for v in p_vars) / len(p_vars), 4) if p_vars else None,
            "max_tp_stddev": max((v["tp_stddev"] for v in p_vars), default=None),
        }

        leaderboard.append(
            {
                "provider": p,
                "status_counts": sc,
                "cases_scored": agg.get("cases_scored", 0),
                "denominators": den,
                "variance_summary": var_summary,
                "metrics": {
                    **met,
                    "false_positive_rate": fp_rate,
                    "median_latency_seconds": median_lat,
                    "determinism_rate": var_summary.get("determinism_rate"),
                    "mean_f1_stddev": var_summary.get("mean_f1_stddev"),
                },
            }
        )

    return {
        "run_id": manifest["run_id"],
        "created_at": manifest.get("created_at"),
        "updated_at": state.get("updated_at"),
        "context": manifest.get("context"),
        "config_hash": manifest.get("config_hash"),
        "rubric_hash": manifest.get("rubric_hash"),
        "ground_truth_hash": manifest.get("ground_truth_hash"),
        "rubric_id": manifest.get("rubric_id"),
        "dataset_id": manifest.get("dataset_id"),
        "providers": providers,
        "cases": cases,
        "repeats": manifest.get("repeats", 1),
        "status_counts": state.get("status_counts", {}),
        "provider_halted": state.get("provider_halted", {}),
        "coverage_honesty": {
            "distinct_providers_configured": len(providers),
            "distinct_providers_with_completed": len(completed_providers),
            "distinct_cases_configured": len(cases),
            "distinct_cases_with_completed": len(completed_cases),
            "completed_unique_pairs": len(completed_pairs),
            "total_possible_pairs": len(providers) * len(cases),
            "determinism_reruns": rerun_count,
            "shared_completed_cases": shared_completed_cases,
        },
        "leaderboard": leaderboard,
        "matrix": cell_attempts,
        "pair_variance": pair_variance,
        "unavoidable_metadata_exposure": manifest.get("unavoidable_metadata_exposure", []),
        "isolation_audits": manifest.get("isolation_audits", {}),
    }


def build_dashboard_payload(
    repo_root: Path,
    runs_dir: Path | None = None,
) -> dict[str, Any]:
    """Compile full dashboard JSON from disk with zero fabricated data."""
    runs_dir = runs_dir or (repo_root / "runs")
    rubric, ground_truth, config_hashes = load_and_lock_config(
        repo_root / "rubric.json",
        repo_root / "ground_truth.json",
    )
    cases = _load_cases(repo_root, ground_truth)
    receipts = _load_aws_receipts(repo_root, runs_dir)

    runs: list[dict[str, Any]] = []
    if runs_dir.is_dir():
        for candidate in sorted(runs_dir.iterdir(), reverse=True):
            if candidate.is_dir() and (candidate / "manifest.json").exists() and (candidate / "state.json").exists():
                runs.append(_load_run(candidate))

    return {
        "schema_version": "1.0.0",
        "repo_name": repo_root.name,
        "rubric": rubric,
        "config_hashes": config_hashes,
        "cases": cases,
        "aws_receipts": receipts,
        "runs": runs,
    }
