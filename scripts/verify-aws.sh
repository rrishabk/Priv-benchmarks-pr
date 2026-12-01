#!/usr/bin/env bash
# Invoke the deployed ai-review-bench AWS Lambda endpoint and record a timestamped receipt
# linking Git commit SHA -> GitHub Actions workflow run URL -> live Lambda response.
set -euo pipefail

STACK_NAME="${STACK_NAME:-ai-review-bench}"
AWS_REGION="${AWS_REGION:-}"
REPO="${GITHUB_REPOSITORY:-}"
RUN_ID=""
OUT_FILE=""

usage() {
  cat <<'EOF'
Usage: scripts/verify-aws.sh --region <aws-region> [options]

Options:
  --region <region>   AWS region of the deployed stack (or set AWS_REGION)
  --stack <name>      CloudFormation stack / Lambda name (default: ai-review-bench)
  --repo <owner/repo> GitHub repository for workflow run lookup (default: auto-detected via gh)
  --run-id <id>       Specific GitHub Actions run ID for aws.yml (default: latest run on main)
  --out <path>        Path to write JSON receipt (default: ./aws-receipt-<timestamp>.json)
  -h, --help          Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --region) AWS_REGION="${2:?missing region}"; shift 2 ;;
    --stack) STACK_NAME="${2:?missing stack}"; shift 2 ;;
    --repo) REPO="${2:?missing repo}"; shift 2 ;;
    --run-id) RUN_ID="${2:?missing run id}"; shift 2 ;;
    --out) OUT_FILE="${2:?missing output path}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "$AWS_REGION" ]]; then
  echo "Error: --region or AWS_REGION is required." >&2
  exit 2
fi

for cmd in git aws python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Error: required command '$cmd' not found in PATH." >&2
    exit 1
  fi
done

REPO_ROOT="$(git rev-parse --show-toplevel)"
COMMIT_SHA="$(git -C "$REPO_ROOT" rev-parse --verify HEAD)"
VERIFIED_AT_UTC="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
STAMP_FILE="$(date -u +"%Y%m%dT%H%M%SZ")"
OUT_FILE="${OUT_FILE:-${REPO_ROOT}/aws-receipt-${STAMP_FILE}.json}"

# 1. Confirm AWS caller identity and stack presence
CALLER_IDENTITY_JSON="$(aws --no-cli-pager sts get-caller-identity --output json)"
STACK_JSON="$(aws --no-cli-pager --region "$AWS_REGION" cloudformation describe-stacks \
  --stack-name "$STACK_NAME" --output json)"

# 2. Look up GitHub Actions run metadata (optional if gh is unavailable or unauthenticated)
GH_RUN_JSON="null"
if command -v gh >/dev/null 2>&1; then
  if [[ -z "$REPO" ]]; then
    REPO="$(gh repo view --json nameWithOwner --jq .nameWithOwner 2>/dev/null || true)"
  fi
  if [[ -n "$REPO" ]]; then
    if [[ -z "$RUN_ID" ]]; then
      RUN_ID="$(gh run list --repo "$REPO" --workflow aws.yml --branch main --limit 1 \
        --json databaseId --jq '.[0].databaseId // empty' 2>/dev/null || true)"
    fi
    if [[ -n "$RUN_ID" ]]; then
      GH_RUN_JSON="$(gh run view "$RUN_ID" --repo "$REPO" \
        --json databaseId,url,headSha,status,conclusion,createdAt,updatedAt,event 2>/dev/null || echo "null")"
    fi
  fi
fi

# 3. Invoke and verify the deployed AWS Lambda endpoint using the repo's verifier
LAMBDA_RESPONSE_JSON="$(python3 "$REPO_ROOT/aws/deploy.py" verify \
  --stack "$STACK_NAME" --region "$AWS_REGION")"

# 4. Assemble and persist a single timestamped receipt JSON
mkdir -p "$(dirname "$OUT_FILE")"
python3 - "$OUT_FILE" "$VERIFIED_AT_UTC" "$COMMIT_SHA" "$AWS_REGION" "$STACK_NAME" \
  "$CALLER_IDENTITY_JSON" "$STACK_JSON" "$GH_RUN_JSON" "$LAMBDA_RESPONSE_JSON" <<'PY'
import json
import sys
from pathlib import Path

(
    out_path,
    verified_at,
    commit_sha,
    region,
    stack_name,
    caller_json,
    stack_json,
    gh_run_json,
    lambda_json,
) = sys.argv[1:]

caller = json.loads(caller_json)
stack = json.loads(stack_json)["Stacks"][0]
gh_run = json.loads(gh_run_json)
lambda_resp = json.loads(lambda_json)

if gh_run and gh_run.get("headSha") and gh_run["headSha"] != commit_sha:
    raise SystemExit(
        f"Commit mismatch: local HEAD is {commit_sha}, but GitHub Actions run "
        f"{gh_run.get('url')} ran on {gh_run['headSha']}."
    )

receipt = {
    "verified_at_utc": verified_at,
    "commit_sha": commit_sha,
    "github_actions": gh_run,
    "aws": {
        "account_id": caller.get("Account"),
        "caller_arn": caller.get("Arn"),
        "region": region,
        "stack_name": stack_name,
        "stack_id": stack.get("StackId"),
        "stack_status": stack.get("StackStatus"),
        "function_name": stack_name,
        "lambda_response": lambda_resp,
    },
}

Path(out_path).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
print(json.dumps(receipt, indent=2))
PY

echo "Saved timestamped receipt to: $OUT_FILE" >&2
