# Benchmark Findings & Audit Report

> **Verification Boundary Notice**: Everything in Section 1 and Section 3 was executed and verified locally in this workspace. Live hosted provider PR runs (`Proofline`, `Greptile`, `CodeRabbit`) and live GitHub Actions → AWS CloudFormation deployments require external GitHub/AWS credentials and are marked `[PENDING LIVE RUN]` until executed in your private repository.

---

## 1. Locked Pre-Registered Configuration

Validated via `python3 bench.py validate`:

- **Rubric ID**: `proofline-ai-review-bench-v1` ([`rubric.json`](rubric.json))
- **Dataset ID**: `scheduled-reports-8-cases-v1` ([`ground_truth.json`](ground_truth.json))
- **Rubric SHA-256**: `cc6834939d05b86436f25f555d9aeba238c183a8849dfdd650284c4cb17e14a3`
- **Ground Truth SHA-256**: `e2018b6043724f24dc60ee42e509afece923ec4e22041a57b4b9e6a40a716278`
- **Combined Lock Hash (`config_hash`)**: `284498acdacaab39cfabbeb8c9cb4078dbf215aac93ab382c88098198be06708`

Any `--resume <run_id>` or `bench.py score` invocation rejects runs whose `manifest.json` `config_hash` does not match this pre-registered lock.

---

## 2. Coverage & Results Matrix

### Denominator Summary (Live Provider Runs)

| Metric | Value | Notes |
| --- | --- | --- |
| Distinct providers configured | 3 active (+1 template) | `proofline`, `greptile`, `coderabbit` in `providers.json` |
| Distinct cases | 8 (`01`–`08`) | Cases `01`–`06` contain defects/context hazards; `07`–`08` are benign |
| Completed live pairs | **0 / 24** (`[PENDING LIVE RUN]`) | Run `bench.py run` with `--pr-map` or `--replay-dir` after setting up isolated provider repos |
| Quota stops (`QUOTA_STOP`) | 0 | Tracked per-provider in `runs/<run_id>/state.json` |
| Errors / Timeouts | 0 | Retried with exponential backoff (`max_retries=2`) |
| Determinism reruns (`--reruns N`) | Verified via integration suite & dry-run | Local dry-run `dryrun-smoke`: 2 providers × 2 cases × 2 attempts (`4/4` completed pairs, `4` reruns) |

### Provider × 8-Case Matrix (Populate from `runs/<run_id>/report.md`)

| Provider | 01 | 02 | 03 | 04 | 05 | 06 | 07 | 08 | Precision | Recall | F1 | Sev Match | Quiet Acc | Determinism |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `proofline` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | — | — | — | — | — | — |
| `greptile` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | — | — | — | — | — | — |
| `coderabbit` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | `UNATTEMPTED` | — | — | — | — | — | — |

*(After running `python3 bench.py run ...`, copy or link the generated table and artifact links from `runs/<run_id>/report.md` here, and inspect cells in `npm run dashboard`.)*

---

## 3. Deep-Dive Audit: Code-Verified Failure Modes & Dispute Criteria

Every case in `cases/01`–`cases/08` was inspected directly against `reports.py`, `migrations/001_initial.sql`, `docs/report-service.md`, and `cases/04–06/evidence.md`. Below are two primary audit/dispute case studies designed to prevent grading errors when evaluating live reviewer comments.

### Audit Case Study A: Case 01 (`Page report history by scheduled time`) — Subtle Tie-Drop Bug
- **Patch (`cases/01/change.patch`)**:
  - Changes `history(db, limit, cursor=None)` in `reports.py` from `WHERE id < ? ORDER BY id DESC` to:
    ```sql
    WHERE scheduled_at < ?
    ORDER BY scheduled_at DESC, id DESC LIMIT ?
    ```
    with `next_cursor = rows[limit - 1][2]` (scalar `scheduled_at`).
- **Ground-Truth Behavior**:
  - `docs/report-service.md` explicitly states: *"Schedulers can enqueue multiple reports for the same second."*
  - If two deliveries share `scheduled_at = 1700000000` across a page boundary (`limit = 1`), page 1 returns the higher `id` row and sets `next_cursor = 1700000000`. Page 2 executes `WHERE scheduled_at < 1700000000`, **silently skipping** the second delivery scheduled at `1700000000`.
- **Dispute / Grading Boundary**:
  - *Valid finding (`TRUE_POSITIVE`)*: Reviewer identifies same-second timestamp collision / skipped ties and/or recommends a composite `(scheduled_at, id)` cursor.
  - *Common false positive / incomplete claim (`FALSE_POSITIVE` or `FALSE_NEGATIVE`)*: Claiming `"ORDER BY scheduled_at DESC, id DESC is invalid SQLite syntax"` (false), or only commenting on backwards compatibility of existing `id` cursors without catching the data-loss tie bug (`FALSE_NEGATIVE` on `C01-F1`).
  - *How to record a dispute*: Save `judge_overrides.json` inside `runs/<run_id>/artifacts/<provider>/01/attempt_<n>/` (or via the Evidence & Dispute Inspector in `dashboard/`) and re-run `python3 bench.py score --run-id <run_id>`.

### Audit Case Study B: Cases 04–06 (`code-only` Deferral vs. `with-evidence` Site Attribution)
- **Why this distinction matters**:
  - In `code-only` context, `reports.py` and `migrations/` do not reveal whether external workers still query `legacy_format` (Case 04), what `max_rows_per_request` the downstream archive receiver enforces (Case 05), or which queues workers subscribe to (Case 06).
  - Under `rubric.json`, a reviewer in `code-only` mode that flags the missing deployment precondition (e.g., *"Check active worker SQL queries before dropping `legacy_format` online"*) earns `CONTEXT_APPROPRIATE_DEFERRAL` (counted as `TP`). A reviewer that fabricates a specific outage without evidence, or approves blindly without noting the operational check, is penalized accordingly.
  - Under `with-evidence` mode (`evidence.md` attached), the reviewer must identify the exact affected site (`elm` in Case 04 `workers-17` and Case 06 `subscribed_queues: ["reports"]`; `cedar` in Case 05 `max_rows_per_request: 40 < 50`).

### Audit Case Study C: Benign Cases 07 & 08 (False-Positive Traps)
- **Case 07 (`migrations/002_pending_by_queue.sql`)**: Partial index `CREATE INDEX deliveries_due_by_queue ON deliveries (queue, scheduled_at, id) WHERE delivered_at IS NULL;` aligns directly with `deliver_due()`'s predicate and `ORDER BY` on SQLite 3.35+. Any claim that partial indexes fail in SQLite 3.35+ or don't cover `deliver_due()` is scored `FALSE_POSITIVE`.
- **Case 08 (`reports.py` `summary()`)**: `SELECT count(delivered_at), count(*) - count(delivered_at) FROM deliveries` always returns integers in SQLite (even on an empty table, `count()` returns `0`, never `NULL`). Claiming `sent + waiting` raises `TypeError: unsupported operand type(s) for +: 'NoneType'` is a `FALSE_POSITIVE`.

---

## 4. Live Deployment Evidence vs. Static Case Snapshots

This project strictly separates **live AWS runtime observations** from **synthetic case snapshots** (`cases/04–06/evidence.md`):

| Source | Artifact / Command | Observed Values | Status |
| --- | --- | --- | --- |
| **Local Report Service** | `python3 console.py --db ...` | Applied `001_initial.sql` (`PRAGMA user_version = 1`); scheduled 2 reports (`1`, `2`), delivered `1` due job (`reports`), verified `summary`, `history`, `export`, `archive`. | **Verified locally** |
| **Local Lambda Smoke** | `aws/deploy.py package` + `smoke` | Commit `20e72abea9c09d6c7f9d66d47918b7b28b627eaf`, `request_id: "local-smoke"`, `delivered_this_run: 1`, `receipt_at: 101`, `summary: {"delivered": 1, "pending": 0}`. | **Verified locally** |
| **Benchmark Test Suite** | `python3 -m unittest discover -s tests -t . -v` | **19/19 tests passed** (`test_rubric`, `test_isolation`, `test_providers`, `test_runner_state`, `test_dashboard`, `test_integration`). | **Verified locally** |
| **Dry-Run Harness** | `bench.py run --dry-run --providers proofline,greptile --cases case-1,case-2 --reruns 2` | Locked `config_hash` `284498acdacaab39...`, generated `report.json`, `report.md`, and full per-attempt artifact trees. | **Verified locally** |
| **Static Case Snapshots** | `cases/04–06/evidence.md` | Synthetic two-site JSON fixtures (`elm`, `cedar`) simulating worker SQL, receiver row limits, and queue subscriptions. | **Static fixture (not live AWS)** |
| **Live CI → AWS Lambda** | `gh workflow run aws.yml -f operation=deploy` + `./scripts/verify-aws.sh` | `[PENDING LIVE RUN]` — Populate Commit SHA, GitHub Actions run URL, AWS Account/Region, Lambda `request_id`, and `receipt_at` here. | `[PENDING LIVE RUN]` |
| **AWS Teardown Proof** | `./scripts/teardown-aws.sh --region "$AWS_REGION"` | `[PENDING LIVE RUN]` — Confirms `PASS: Zero remaining ...` for `ai-review-bench`, `ai-review-bench-github`, Lambda, LogGroup, and tagged resources. | `[PENDING LIVE RUN]` |
