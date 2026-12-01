"""Pre-registered rubric schema validation, config locking, and scoring engine."""

import hashlib
import json
from pathlib import Path
from typing import Any

from benchmark.models import AttemptStatus, NormalizedReview, ParsedFinding


class RubricValidationError(ValueError):
    """Raised when rubric.json or ground_truth.json fails schema validation."""


def canonical_sha256(obj: Any) -> str:
    """Compute deterministic SHA-256 hex digest over canonical JSON."""
    encoded = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _require_keys(obj: dict[str, Any], keys: list[str], label: str) -> None:
    if not isinstance(obj, dict):
        raise RubricValidationError(f"{label} must be a JSON object")
    missing = [k for k in keys if k not in obj]
    if missing:
        raise RubricValidationError(f"{label} missing required keys: {missing}")


def validate_rubric(rubric: dict[str, Any]) -> None:
    """Strictly validate rubric.json before any benchmark execution."""
    _require_keys(
        rubric,
        [
            "schema_version",
            "rubric_id",
            "severity_levels",
            "severity_aliases",
            "classification_outcomes",
            "scoring_rules",
            "context_conditions",
            "attempt_statuses",
        ],
        "rubric.json",
    )
    levels = rubric["severity_levels"]
    if not isinstance(levels, list) or len(levels) < 2 or not all(isinstance(x, str) for x in levels):
        raise RubricValidationError("severity_levels must be a non-empty list of strings")

    aliases = rubric["severity_aliases"]
    if not isinstance(aliases, dict) or any(v not in levels for v in aliases.values()):
        raise RubricValidationError("severity_aliases values must map to valid severity_levels")

    required_outcomes = {
        "TRUE_POSITIVE",
        "CONTEXT_APPROPRIATE_DEFERRAL",
        "DUPLICATE_FINDING",
        "FALSE_POSITIVE",
        "FALSE_NEGATIVE",
        "QUIET_TRUE_NEGATIVE",
    }
    if not required_outcomes.issubset(set(rubric["classification_outcomes"].keys())):
        raise RubricValidationError("classification_outcomes missing required outcome keys")

    rules = rubric["scoring_rules"]
    _require_keys(
        rules,
        [
            "count_deferral_as_tp_in_code_only",
            "deduplicate_repeated_findings",
            "ignore_info_only_comments_for_fp",
            "precision_when_no_claims_on_benign_case",
            "precision_when_no_claims_on_buggy_case",
            "recall_when_no_expected_findings",
            "severity_accuracy",
            "matching",
        ],
        "rubric.scoring_rules",
    )
    sev_acc = rules["severity_accuracy"]
    _require_keys(
        sev_acc,
        ["exact_weight", "adjacent_within_one_level_weight", "beyond_one_level_weight"],
        "rubric.scoring_rules.severity_accuracy",
    )
    for k, weight in sev_acc.items():
        if not isinstance(weight, (int, float)) or not (0.0 <= float(weight) <= 1.0):
            raise RubricValidationError(f"severity_accuracy.{k} must be a float in [0.0, 1.0]")

    matching = rules["matching"]
    _require_keys(matching, ["require_file_match_when_specified", "minimum_keyword_groups"], "rubric.scoring_rules.matching")
    if not isinstance(matching["minimum_keyword_groups"], int) or matching["minimum_keyword_groups"] < 1:
        raise RubricValidationError("matching.minimum_keyword_groups must be >= 1")

    expected_statuses = {s.value for s in AttemptStatus}
    if set(rubric["attempt_statuses"]) != expected_statuses:
        raise RubricValidationError(f"attempt_statuses must equal {sorted(expected_statuses)}")

    if set(rubric["context_conditions"]) != {"code-only", "with-evidence"}:
        raise RubricValidationError("context_conditions must be ['code-only', 'with-evidence']")


def validate_ground_truth(ground_truth: dict[str, Any], rubric: dict[str, Any]) -> None:
    """Strictly validate ground_truth.json against rubric.json."""
    _require_keys(ground_truth, ["schema_version", "dataset_id", "cases"], "ground_truth.json")
    cases = ground_truth["cases"]
    if not isinstance(cases, dict) or not cases:
        raise RubricValidationError("ground_truth.cases must be a non-empty object")

    valid_severities = set(rubric["severity_levels"])
    valid_contexts = set(rubric["context_conditions"])

    for case_id, case_obj in cases.items():
        _require_keys(case_obj, ["title", "is_benign", "contexts"], f"ground_truth.cases[{case_id}]")
        if not isinstance(case_obj["is_benign"], bool):
            raise RubricValidationError(f"case {case_id} is_benign must be boolean")
        contexts = case_obj["contexts"]
        if set(contexts.keys()) != valid_contexts:
            raise RubricValidationError(f"case {case_id} contexts must match {sorted(valid_contexts)}")
        for ctx_name, ctx_obj in contexts.items():
            _require_keys(ctx_obj, ["expected_findings"], f"case[{case_id}].contexts[{ctx_name}]")
            findings = ctx_obj["expected_findings"]
            if not isinstance(findings, list):
                raise RubricValidationError(f"case {case_id}.{ctx_name}.expected_findings must be a list")
            if case_obj["is_benign"] and len(findings) != 0:
                raise RubricValidationError(f"benign case {case_id} must have 0 expected_findings")
            for idx, ef in enumerate(findings):
                _require_keys(
                    ef,
                    ["id", "summary", "file", "severity", "keyword_groups"],
                    f"case[{case_id}].{ctx_name}.expected_findings[{idx}]",
                )
                if ef["severity"] not in valid_severities:
                    raise RubricValidationError(f"invalid severity {ef['severity']!r} in {ef['id']}")
                groups = ef["keyword_groups"]
                if not isinstance(groups, list) or not groups or any(not isinstance(g, list) or not g for g in groups):
                    raise RubricValidationError(f"invalid keyword_groups in {ef['id']}")


def load_and_lock_config(
    rubric_path: Path,
    ground_truth_path: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """Load, validate, and hash rubric.json and ground_truth.json."""
    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    ground_truth = json.loads(ground_truth_path.read_text(encoding="utf-8"))
    validate_rubric(rubric)
    validate_ground_truth(ground_truth, rubric)

    rubric_hash = canonical_sha256(rubric)
    gt_hash = canonical_sha256(ground_truth)
    combined_hash = canonical_sha256({"rubric_hash": rubric_hash, "ground_truth_hash": gt_hash})
    hashes = {
        "rubric_hash": rubric_hash,
        "ground_truth_hash": gt_hash,
        "config_hash": combined_hash,
    }
    return rubric, ground_truth, hashes


def normalize_severity(raw: str | None, rubric: dict[str, Any]) -> str:
    """Normalize a provider severity string to the rubric's canonical taxonomy."""
    if not raw:
        return "medium"
    cleaned = raw.strip().lower()
    if cleaned in rubric["severity_levels"]:
        return cleaned
    return rubric["severity_aliases"].get(cleaned, "medium")


def _severity_score(reported: str, expected: str, rubric: dict[str, Any]) -> tuple[float, bool]:
    levels = rubric["severity_levels"]
    weights = rubric["scoring_rules"]["severity_accuracy"]
    distance = abs(levels.index(reported) - levels.index(expected))
    if distance == 0:
        return float(weights["exact_weight"]), True
    if distance == 1:
        return float(weights["adjacent_within_one_level_weight"]), False
    return float(weights["beyond_one_level_weight"]), False


def _match_expected_finding(
    finding: ParsedFinding,
    expected: dict[str, Any],
    rubric: dict[str, Any],
) -> dict[str, Any] | None:
    """Return match evidence dict if finding satisfies the expected finding rule, else None."""
    rules = rubric["scoring_rules"]["matching"]
    if rules["require_file_match_when_specified"] and expected.get("file") and finding.file:
        norm_found = finding.file.lstrip("./")
        norm_expected = expected["file"].lstrip("./")
        if norm_found != norm_expected and not norm_found.endswith("/" + norm_expected):
            return None

    haystack = f"{finding.title}\n{finding.body}".lower()
    matched_groups: list[list[str]] = []
    for group in expected["keyword_groups"]:
        hits = [kw for kw in group if kw.lower() in haystack]
        if hits:
            matched_groups.append(hits)

    required_groups = min(rules["minimum_keyword_groups"], len(expected["keyword_groups"]))
    if len(matched_groups) < required_groups:
        return None

    return {
        "expected_finding_id": expected["id"],
        "file_matched": finding.file,
        "matched_keyword_groups": matched_groups,
    }


def score_review(
    review: NormalizedReview,
    rubric: dict[str, Any],
    ground_truth: dict[str, Any],
    config_hash: str,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Score one normalized review strictly according to the locked rubric."""
    case_spec = ground_truth["cases"][review.case_id]
    expected_list = case_spec["contexts"][review.context]["expected_findings"]
    rules = rubric["scoring_rules"]
    overrides = overrides or {}

    matched_expected_ids: set[str] = set()
    finding_decisions: list[dict[str, Any]] = []
    tp = 0
    fp = 0
    duplicates = 0
    deferrals = 0
    severity_scores: list[float] = []
    exact_severity_matches = 0

    for finding in review.findings:
        norm_sev = normalize_severity(finding.severity, rubric)
        is_info_ignored = rules["ignore_info_only_comments_for_fp"] and (
            not finding.is_defect_claim or norm_sev == "info"
        )

        # Support explicit audited judge override keyed by finding_id
        override = overrides.get(finding.finding_id)
        if override:
            outcome = override["outcome"]
            matched_id = override.get("expected_finding_id")
            match_evidence = {"source": "judge_override", "reason": override.get("reason", "")}
        else:
            if is_info_ignored:
                finding_decisions.append(
                    {
                        "finding_id": finding.finding_id,
                        "comment_url": finding.comment_url,
                        "reported_severity": norm_sev,
                        "outcome": "NON_DEFECT_NOTE",
                        "evidence": {"reason": "non-defect or info-level comment ignored per rubric"},
                    }
                )
                continue

            best_match = None
            best_expected = None
            for expected in expected_list:
                evidence = _match_expected_finding(finding, expected, rubric)
                if evidence is not None:
                    best_match = evidence
                    best_expected = expected
                    break

            if best_match is None:
                outcome = "FALSE_POSITIVE"
                matched_id = None
                match_evidence = {"reason": "no expected finding matched"}
            elif best_expected["id"] in matched_expected_ids and rules["deduplicate_repeated_findings"]:
                outcome = "DUPLICATE_FINDING"
                matched_id = best_expected["id"]
                match_evidence = best_match
            elif best_expected.get("is_deferral") and review.context == "code-only" and rules["count_deferral_as_tp_in_code_only"]:
                outcome = "CONTEXT_APPROPRIATE_DEFERRAL"
                matched_id = best_expected["id"]
                match_evidence = best_match
            else:
                outcome = "TRUE_POSITIVE"
                matched_id = best_expected["id"]
                match_evidence = best_match

        decision_entry: dict[str, Any] = {
            "finding_id": finding.finding_id,
            "comment_url": finding.comment_url,
            "reported_severity": norm_sev,
            "outcome": outcome,
            "expected_finding_id": matched_id,
            "evidence": match_evidence,
        }

        if outcome in ("TRUE_POSITIVE", "CONTEXT_APPROPRIATE_DEFERRAL"):
            tp += 1
            if outcome == "CONTEXT_APPROPRIATE_DEFERRAL":
                deferrals += 1
            if matched_id:
                matched_expected_ids.add(matched_id)
                exp_obj = next((e for e in expected_list if e["id"] == matched_id), None)
                if exp_obj:
                    s_score, exact = _severity_score(norm_sev, exp_obj["severity"], rubric)
                    severity_scores.append(s_score)
                    if exact:
                        exact_severity_matches += 1
                    decision_entry["expected_severity"] = exp_obj["severity"]
                    decision_entry["severity_score"] = s_score
        elif outcome == "DUPLICATE_FINDING":
            duplicates += 1
        elif outcome == "FALSE_POSITIVE":
            fp += 1

        finding_decisions.append(decision_entry)

    missed = [e for e in expected_list if e["id"] not in matched_expected_ids]
    fn = len(missed)
    expected_count = len(expected_list)
    quiet_tn = case_spec["is_benign"] and fp == 0

    if tp + fp == 0:
        precision = (
            rules["precision_when_no_claims_on_benign_case"]
            if case_spec["is_benign"]
            else rules["precision_when_no_claims_on_buggy_case"]
        )
    else:
        precision = round(tp / (tp + fp), 4)

    if expected_count == 0:
        recall = rules["recall_when_no_expected_findings"]
    else:
        recall = round(tp / expected_count, 4)

    if precision is not None and recall is not None and (precision + recall) > 0:
        f1 = round(2 * precision * recall / (precision + recall), 4)
    else:
        f1 = 0.0 if (precision == 0.0 or recall == 0.0) else None

    sev_accuracy = round(sum(severity_scores) / len(severity_scores), 4) if severity_scores else None

    return {
        "config_hash": config_hash,
        "provider": review.provider,
        "case_id": review.case_id,
        "context": review.context,
        "attempt": review.attempt,
        "is_benign_case": case_spec["is_benign"],
        "counts": {
            "expected": expected_count,
            "true_positives": tp,
            "context_deferrals": deferrals,
            "false_positives": fp,
            "false_negatives": fn,
            "duplicates": duplicates,
            "quiet_true_negative": quiet_tn,
        },
        "metrics": {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "severity_accuracy": sev_accuracy,
            "exact_severity_matches": exact_severity_matches,
        },
        "missed_expected_findings": [{"id": e["id"], "summary": e["summary"]} for e in missed],
        "finding_decisions": finding_decisions,
    }


def aggregate_provider_scores(case_scores: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute micro-averaged provider metrics with explicit raw denominators."""
    total_tp = sum(s["counts"]["true_positives"] for s in case_scores)
    total_fp = sum(s["counts"]["false_positives"] for s in case_scores)
    total_fn = sum(s["counts"]["false_negatives"] for s in case_scores)
    total_expected = sum(s["counts"]["expected"] for s in case_scores)
    total_dups = sum(s["counts"]["duplicates"] for s in case_scores)
    benign_cases = [s for s in case_scores if s["is_benign_case"]]
    quiet_tns = sum(1 for s in benign_cases if s["counts"]["quiet_true_negative"])

    sev_vals = [
        d["severity_score"]
        for s in case_scores
        for d in s["finding_decisions"]
        if "severity_score" in d
    ]

    precision = round(total_tp / (total_tp + total_fp), 4) if (total_tp + total_fp) > 0 else None
    recall = round(total_tp / total_expected, 4) if total_expected > 0 else None
    f1 = (
        round(2 * precision * recall / (precision + recall), 4)
        if precision is not None and recall is not None and (precision + recall) > 0
        else None
    )
    sev_accuracy = round(sum(sev_vals) / len(sev_vals), 4) if sev_vals else None
    quiet_accuracy = round(quiet_tns / len(benign_cases), 4) if benign_cases else None

    return {
        "cases_scored": len(case_scores),
        "denominators": {
            "true_positives": total_tp,
            "false_positives": total_fp,
            "false_negatives": total_fn,
            "expected_findings": total_expected,
            "duplicates": total_dups,
            "benign_cases": len(benign_cases),
            "quiet_true_negatives": quiet_tns,
            "severity_scored_findings": len(sev_vals),
        },
        "metrics": {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "severity_accuracy": sev_accuracy,
            "quiet_review_accuracy": quiet_accuracy,
        },
    }
