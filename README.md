# AI Review Benchmarks

An isolated, reproducible benchmark harness and editorial monochrome audit console for evaluating AI pull request reviewers across the 8 scheduled-report review cases (`cases/01`–`cases/08`).

---

## 1. Architecture & Isolation Design

```
Priv-benchmarks-pr (Harness & Grading Repo — NEVER shared with AI reviewers)
├── bench.py                  # CLI: validate, prepare-branch, check-isolation, run, score, dashboard
├── rubric.json               # Pre-registered scoring rules (locked via canonical SHA-256)
├── ground_truth.json         # Restricted answer keys for Cases 01–08 (code-only & with-evidence)
├── providers.json            # Declarative provider registry (adapter class, repo, bot logins, quotas)
├── benchmark/
│   ├── rubric.py             # Schema validation, SHA-256 config lock, deterministic scoring engine
│   ├── isolation.py          # App-only path allowlist, leak scanner, isolated branch materializer
│   ├── state.py              # Atomic fsync+replace state (COMPLETED/QUOTA_STOP/ERROR/TIMEOUT/UNATTEMPTED)
│   ├── artifacts.py          # Per-attempt artifact trace, variance/stddev metrics, report.json/md
│   └── runner.py             # Batch runner, --dry-run, --resume, backoff retries, SIGINT safety
├── providers/                # Plugin adapters (base.py, proofline.py, greptile.py, coderabbit.py, template)
├── dashboard/                # Monochrome web UI (serve.py live server + export.py static bundle)
├── scripts/                  # verify-aws.sh (commit->CI->Lambda receipt) & teardown-aws.sh
├── console.py / reports.py   # Sample Python 3.10+ / SQLite 3.35+ report service under test
├── aws/                      # CloudFormation templates (stack.json, github-roles.yaml), handler, deploy.py
└── tests/                    # 19 unittest unit + integration tests
```

### How Answer-Key & Cross-Provider Leakage Are Prevented
1. **Separate Provider Run Repositories from `pilot/base`**:
   - The benchmark harness, `rubric.json`, `ground_truth.json`, `cases/`, and `runs/` stay strictly in this private harness repository.
   - Each provider gets its own dedicated private review repository initialized from `origin/pilot/base` (which contains only `README.md`, `console.py`, `reports.py`, and `migrations/001_initial.sql`).
2. **Pre-PR Isolation Enforcement Gate (`benchmark/isolation.py`)**:
   - Before any PR is opened or any adapter is invoked, `build_isolated_pr_payload()` and `verify_branch_isolation()` verify:
     - Every file in the base branch, head branch, and diff belongs to the strict app-only allowlist (`README.md`, `console.py`, `reports.py`, `migrations/*`).
     - Zero forbidden paths (`cases/`, `rubric.json`, `ground_truth.json`, `runs/`, `benchmark/`, `providers/`, `docs/`, `scripts/`, `tests/`, `bench.py`) appear anywhere in git history or trees.
     - Zero answer-key markers (`C01-F1`, `ground_truth`, `expected_findings`, `rubric_id`) or other providers' names/comments appear in PR titles, PR bodies, commit messages, or diffs.
     - `evidence.md` (Cases `04`–`06`) is excluded in `code-only` runs and injected into PR context only in `with-evidence` runs.
3. **Unavoidable Metadata Exposure Caveats**:
   - Even with strict branch isolation, GitHub Apps can observe PR creation timestamps, PR numbers, branch names, commit author/timestamps, and any cross-PR history retained within the same provider repository.
   - `benchmark/isolation.py` logs these irreducible surfaces in `runs/<run_id>/manifest.json` (`unavoidable_metadata_exposure`) alongside per-`(provider, case)` `isolation_audits`. Always disable shared cross-repo learning/indexing in provider settings where offered.

---

## 2. Reproducibility Guide

### Prerequisites (Zero External Package Dependencies)
- **Python 3.10+** and **SQLite 3.35+** (checked with Python 3.14.0 / SQLite 3.50.4; no `pip install` needed).
- **Git** (for isolated branch/worktree checks and AWS packaging).
- **Node.js** (optional, for `npm run dashboard` / `npm run dashboard:export`; `python3 bench.py` works without Node).
- **GitHub CLI (`gh`)** + **AWS CLI v2 (`aws`)** for live PR capture and AWS deployment.

### Verify Local Baseline & Test Suite
```sh
# 1. Validate locked rubric, ground truth, and provider configs
python3 bench.py validate

# 2. Run all 19 unit & integration tests
python3 -m unittest discover -s tests -t . -v

# 3. Verify the report service & migrations locally (uses a temp DB)
python3 console.py --db /tmp/bench-baseline.sqlite schedule "Weekly orders" 1700000000
python3 console.py --db /tmp/bench-baseline.sqlite work --queue reports --now 1700000001
python3 console.py --db /tmp/bench-baseline.sqlite summary
python3 console.py --db /tmp/bench-baseline.sqlite history --limit 10

# 4. Run the AWS Lambda packager and local smoke check
python3 aws/deploy.py package --output /tmp/report-stack.json
python3 aws/deploy.py smoke --template /tmp/report-stack.json
```

### Add a New Provider in Under 5 Minutes
1. **Create the adapter module** by copying `providers/template_adapter.py` to `providers/<name>.py` and subclassing `ReviewerAdapter` (`providers/base.py`):
   - If the reviewer posts GitHub PR reviews/comments, reuse `collect_github_comment_findings(...)` and override only `non_defect_markers` or severity normalization in `parse_raw_payload()`.
   - If the reviewer uses a direct HTTP/API endpoint, also override `_fetch_live_payload(self, request)`.
2. **Register one entry in `providers.json`**:
   ```json
   "my-reviewer": {
     "adapter": "providers.my_reviewer:MyReviewerAdapter",
     "enabled": true,
     "mode": "github-pr",
     "repo": "YOUR_ORG/bench-my-reviewer",
     "base_branch": "pilot/base",
     "plan": "free-tier",
     "model": "my-reviewer-v1",
     "poll_interval_seconds": 10,
     "timeout_seconds": 300,
     "bot_logins": ["my-reviewer[bot]"],
     "quota_patterns": ["monthly limit exceeded"]
   }
   ```
3. **Validate** with `python3 bench.py validate`.

### Run, Interrupt & Resume Benchmarks
```sh
# Offline dry-run smoke test (pre-PR isolation + artifacts + scoring at $0)
python3 bench.py run --dry-run --providers proofline,greptile --cases case-1,case-2 --reruns 2

# Prepare an isolated branch in a provider's dedicated review repo
python3 bench.py prepare-branch \
  --repo-path ../bench-proofline \
  --base-ref pilot/base \
  --branch case-01 \
  --provider proofline \
  --case 01 \
  --context code-only

# Run against live PRs (using a JSON map {provider: {case_id: pr_url}})
python3 bench.py run \
  --run-id live-code-only-01 \
  --providers proofline,greptile,coderabbit \
  --cases 01,02,03,04,05,06,07,08 \
  --context code-only \
  --reruns 2 \
  --pr-map pr_urls.json

# Or replay captured raw webhook/API JSON payloads offline
python3 bench.py run --run-id replay-01 --replay-dir ./captured_payloads --reruns 2

# Resume cleanly after SIGINT / transient errors / quota top-up (verifies locked config_hash)
python3 bench.py run --resume live-code-only-01
# (Add --retry-quota if you topped up credits and want to retry QUOTA_STOP pairs)

# Re-score after adding judge_overrides.json audit notes
python3 bench.py score --run-id live-code-only-01
```

### Launch the Monochrome Dashboard & Export Static Bundle
```sh
# Live local dashboard (reads runs/ dynamically on every refresh)
npm run dashboard
# or: python3 bench.py dashboard --port 8787

# Self-contained static bundle (works directly via file:// with zero server)
npm run dashboard:export
# or: python3 bench.py export-dashboard --out dist/dashboard
```

### Reproduce AWS Deployment, Receipt Verification & Clean Teardown
1. **One-time OIDC & IAM bootstrap** (requires 0 GitHub Secrets; sets 3 Repository Variables `AWS_REGION`, `AWS_DEPLOY_ROLE_ARN`, `AWS_LAMBDA_ROLE_ARN`):
   ```sh
   export AWS_REGION=us-east-1
   repo=$(gh repo view --json nameWithOwner --jq .nameWithOwner)
   subject=$(gh api "repos/$repo" --jq '"repo:\(.owner.login)@\(.owner.id)/\(.name)@\(.id):ref:refs/heads/main"')

   aws cloudformation deploy --region "$AWS_REGION" \
     --stack-name ai-review-bench-github \
     --template-file aws/github-roles.yaml \
     --capabilities CAPABILITY_IAM \
     --parameter-overrides GitHubSubject="$subject"

   stack_output() {
     aws cloudformation describe-stacks --region "$AWS_REGION" --stack-name ai-review-bench-github \
       --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" --output text
   }
   gh variable set AWS_REGION --repo "$repo" --body "$AWS_REGION"
   gh variable set AWS_DEPLOY_ROLE_ARN --repo "$repo" --body "$(stack_output DeploymentRoleArn)"
   gh variable set AWS_LAMBDA_ROLE_ARN --repo "$repo" --body "$(stack_output RuntimeRoleArn)"
   ```
2. **Deploy via GitHub Actions & record timestamped receipt**:
   ```sh
   gh workflow run aws.yml --repo "$repo" --ref main -f operation=deploy
   gh run watch --repo "$repo" --exit-status
   ./scripts/verify-aws.sh --region "$AWS_REGION" --out receipts/aws-verify.json
   ```
3. **Clean teardown & zero-resource verification**:
   ```sh
   ./scripts/teardown-aws.sh --region "$AWS_REGION"
   ```
   (`teardown-aws.sh` removes `ai-review-bench`, cleans any orphaned Lambda/LogGroup, removes `ai-review-bench-github`, and asserts zero remaining stacks, functions, log groups, or `Application=ai-review-benchmarks` tagged resources.)

---

## 3. Additional Documentation
- [FINDINGS.md](FINDINGS.md) — Coverage matrix, rubric configuration, case-level audit & dispute analysis, and live AWS vs. static snapshot evidence ledger.
- [PROOFLINE_SELF_REVIEW.md](PROOFLINE_SELF_REVIEW.md) — Self-review log documenting findings, fixes, and reasoned pushbacks on our own PR.
- [docs/experiment.md](docs/experiment.md) · [docs/aws.md](docs/aws.md) · [docs/github-aws.md](docs/github-aws.md) · [docs/report-service.md](docs/report-service.md)
