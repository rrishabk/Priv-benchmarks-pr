"""CLI entrypoint for the AI Review Benchmark harness."""

import argparse
import json
from pathlib import Path
import sys

from benchmark.isolation import (
    IsolationViolationError,
    build_isolated_pr_payload,
    prepare_isolated_branch,
    verify_branch_isolation,
)
from benchmark.rubric import RubricValidationError, load_and_lock_config
from benchmark.runner import rescore_run, run_benchmark
from dashboard.export import export_static_dashboard
from dashboard.serve import serve_dashboard
from providers import load_provider_configs


ROOT = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI Review Benchmark harness.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("validate", help="Validate rubric.json, ground_truth.json, and providers.json.")

    run_cmd = sub.add_parser("run", help="Start a new benchmark run or resume an interrupted one.")
    run_cmd.add_argument("--run-id", help="Explicit run identifier (for new runs)")
    run_cmd.add_argument("--runs-dir", type=Path, default=ROOT / "runs", help="Directory for run outputs (default: runs/)")
    run_cmd.add_argument("--resume", dest="resume_run_id", help="Resume an existing run ID")
    run_cmd.add_argument("--providers", help="Comma-separated provider names (default: all enabled)")
    run_cmd.add_argument("--cases", help="Comma-separated case IDs, e.g. 01,02 or case-1,case-2")
    run_cmd.add_argument("--context", choices=["code-only", "with-evidence"], default="code-only")
    run_cmd.add_argument("--reruns", "--repeats", dest="reruns", type=int, default=1, help="Total attempts per (provider, case) pair to measure non-determinism (default: 1)")
    run_cmd.add_argument("--dry-run", action="store_true", help="Run pre-PR isolation checks and simulate provider reviews locally at $0")
    run_cmd.add_argument("--replay-dir", type=Path, help="Directory of captured raw webhook/API payloads")
    run_cmd.add_argument("--pr-map", type=Path, help="JSON mapping {provider: {case_id: pr_url}}")
    run_cmd.add_argument("--max-retries", type=int, default=2)
    run_cmd.add_argument("--backoff-base", type=float, default=1.0)
    run_cmd.add_argument("--backoff-multiplier", type=float, default=2.0)
    run_cmd.add_argument("--backoff-max", type=float, default=16.0)
    run_cmd.add_argument("--retry-quota", action="store_true", help="Retry previously QUOTA_STOP attempts on resume")

    score_cmd = sub.add_parser("score", help="Re-score an existing run from saved parsed findings.")
    score_cmd.add_argument("--run-id", required=True)

    iso_cmd = sub.add_parser("check-isolation", help="Audit an isolated git branch before triggering a review.")
    iso_cmd.add_argument("--repo-path", type=Path, required=True)
    iso_cmd.add_argument("--base-ref", required=True)
    iso_cmd.add_argument("--head-ref", required=True)
    iso_cmd.add_argument("--provider", required=True)

    prep_cmd = sub.add_parser("prepare-branch", help="Create and audit an isolated branch for one (provider, case).")
    prep_cmd.add_argument("--repo-path", type=Path, required=True)
    prep_cmd.add_argument("--base-ref", default="pilot/base")
    prep_cmd.add_argument("--branch", required=True)
    prep_cmd.add_argument("--provider", required=True)
    prep_cmd.add_argument("--case", required=True)
    prep_cmd.add_argument("--context", choices=["code-only", "with-evidence"], default="code-only")

    dash_cmd = sub.add_parser("dashboard", help="Serve the local monochrome benchmark dashboard.")
    dash_cmd.add_argument("--port", type=int, default=8787)
    dash_cmd.add_argument("--runs-dir", type=Path, default=ROOT / "runs")
    dash_cmd.add_argument("--open", action="store_true")

    exp_cmd = sub.add_parser("export-dashboard", help="Export a self-contained static dashboard bundle.")
    exp_cmd.add_argument("--out", type=Path, default=ROOT / "dist" / "dashboard")
    exp_cmd.add_argument("--runs-dir", type=Path, default=ROOT / "runs")

    args = parser.parse_args(argv)

    try:
        if args.command == "validate":
            rubric, gt, hashes = load_and_lock_config(ROOT / "rubric.json", ROOT / "ground_truth.json")
            providers = load_provider_configs(ROOT / "providers.json")
            print(
                json.dumps(
                    {
                        "valid": True,
                        "rubric_id": rubric["rubric_id"],
                        "dataset_id": gt["dataset_id"],
                        "cases": sorted(gt["cases"].keys()),
                        "providers": list(providers.keys()),
                        **hashes,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "run":
            if args.reruns < 1:
                raise ValueError("--reruns must be >= 1")
            pr_map = json.loads(args.pr_map.read_text(encoding="utf-8")) if args.pr_map else None
            store, report_json, report_md = run_benchmark(
                repo_root=ROOT,
                runs_dir=args.runs_dir,
                run_id=args.run_id,
                resume_run_id=args.resume_run_id,
                providers_filter=[p.strip() for p in args.providers.split(",") if p.strip()] if args.providers else None,
                cases_filter=[c.strip() for c in args.cases.split(",") if c.strip()] if args.cases else None,
                context=args.context,
                repeats=args.reruns,
                replay_dir=args.replay_dir,
                pr_map=pr_map,
                max_retries=args.max_retries,
                backoff_base=args.backoff_base,
                backoff_multiplier=args.backoff_multiplier,
                backoff_max=args.backoff_max,
                retry_quota=args.retry_quota,
                dry_run=args.dry_run,
            )
            print(
                json.dumps(
                    {
                        "run_id": store.manifest["run_id"],
                        "dry_run": store.manifest.get("dry_run", False),
                        "config_hash": store.manifest["config_hash"],
                        "report_json": str(report_json),
                        "report_md": str(report_md),
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "score":
            report_json, report_md = rescore_run(ROOT, run_id=args.run_id)
            print(json.dumps({"report_json": str(report_json), "report_md": str(report_md)}, indent=2))
            return 0

        if args.command == "check-isolation":
            providers = list(load_provider_configs(ROOT / "providers.json").keys())
            audit = verify_branch_isolation(
                repo_path=args.repo_path,
                base_ref=args.base_ref,
                head_ref=args.head_ref,
                provider_name=args.provider,
                all_providers=providers,
            )
            print(json.dumps(audit, indent=2))
            return 0

        if args.command == "prepare-branch":
            providers = list(load_provider_configs(ROOT / "providers.json").keys())
            payload, payload_audit = build_isolated_pr_payload(
                repo_root=ROOT,
                case_id=args.case,
                context=args.context,
                provider_name=args.provider,
                all_providers=providers,
            )
            base_sha, head_sha, branch_audit = prepare_isolated_branch(
                review_repo_path=args.repo_path,
                base_ref=args.base_ref,
                branch_name=args.branch,
                payload=payload,
                provider_name=args.provider,
                all_providers=providers,
            )
            print(
                json.dumps(
                    {
                        "base_commit": base_sha,
                        "head_commit": head_sha,
                        "pr_title": payload.title,
                        "pr_body": payload.body,
                        "payload_audit": payload_audit,
                        "branch_audit": branch_audit,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "dashboard":
            serve_dashboard(port=args.port, runs_dir=args.runs_dir, open_browser=args.open)
            return 0

        if args.command == "export-dashboard":
            dest = export_static_dashboard(out_dir=args.out, runs_dir=args.runs_dir)
            print(json.dumps({"exported_to": str(dest)}, indent=2))
            return 0

    except KeyboardInterrupt:
        print("Interrupted (SIGINT); state saved cleanly. Resume with --resume <run_id>.", file=sys.stderr)
        return 130
    except (RubricValidationError, IsolationViolationError, ValueError, FileNotFoundError, FileExistsError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
