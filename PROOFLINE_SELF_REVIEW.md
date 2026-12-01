# Proofline Self-Review Log

This document records Proofline's review comments on our own benchmark submission PR, alongside the fixes we implemented and any findings where we pushed back with technical evidence.

> **Status**: `[TEMPLATE — POPULATE AFTER OPENING SUBMISSION PR]`  
> Once you open your submission PR in your private repository and Proofline posts its review, capture the raw review URL/payload and fill out the sections below.

---

## 1. PR Metadata & Traceability
- **Repository**: `<OWNER>/<REPO>`
- **Submission PR URL**: `<https://github.com/OWNER/REPO/pull/N>`
- **Reviewed Commit SHA**: `<40-char git SHA>`
- **Proofline Review URL**: `<https://github.com/OWNER/REPO/pull/N#pullrequestreview-...>`
- **Captured Raw Payload**: `runs/<self-review-id>/raw_payload.json` (recommended to archive alongside submission evidence)

---

## 2. Findings Accepted & Fixed

| # | Comment URL | File & Line | Proofline Finding Summary | Fix Commit / Change Made | Verification |
| --- | --- | --- | --- | --- | --- |
| 1 | `<url>` | `<file:line>` | `<summary>` | `<commit SHA + description>` | `<test or command output>` |
| 2 | `<url>` | `<file:line>` | `<summary>` | `<commit SHA + description>` | `<test or command output>` |

---

## 3. Findings Disputed / Pushed Back (With Reasoning)

| # | Comment URL | File & Line | Proofline Claim | Pushback Rationale & Verified Evidence |
| --- | --- | --- | --- | --- |
| 1 | `<url>` | `<file:line>` | `<claim>` | `<Why current behavior is intentional or handled; cite test/code/AWS output>` |

---

## 4. Pre-Submission Self-Audit Notes (Baseline Checks Already Verified)

Before opening the PR for Proofline self-review, we audited and resolved the following risks in our own code:
1. **`determinism_reruns` over-counting `UNATTEMPTED` attempts (`dashboard/build_data.py`)**:
   - *Caught by*: `tests/test_dashboard.py` (`4 != 2` assertion failure).
   - *Fix*: Restricted rerun counter to `attempt > 1 and status != "UNATTEMPTED"` so halted `QUOTA_STOP` providers do not inflate rerun counts.
2. **PowerShell / `npm run` `--out` flag swallowing (`dashboard/export.py`)**:
   - *Caught by*: `npm run dashboard:export -- --out ...` probe failing with `unrecognized arguments`.
   - *Fix*: Added optional positional `out_pos` fallback alongside `--out` so `npm run dashboard:export -- <dir>` works cleanly across shells.
3. **Sandbox socket binding in unit tests (`tests/test_dashboard.py`)**:
   - *Caught by*: `WinError 10013` when binding TCP sockets inside the restricted sandbox.
   - *Fix*: Tested `DashboardHandler.do_GET()` directly via `io.BytesIO` so the full 19-test suite runs hermetically without requiring local port binding permissions.
