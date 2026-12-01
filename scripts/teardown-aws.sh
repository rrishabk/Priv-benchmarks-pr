#!/usr/bin/env bash
# Cleanly tear down all AWS resources created for ai-review-benchmarks
# and verify zero remaining billable resources in the target region.
set -euo pipefail

APP_STACK="${APP_STACK:-ai-review-bench}"
ROLES_STACK="${ROLES_STACK:-ai-review-bench-github}"
AWS_REGION="${AWS_REGION:-}"
KEEP_ROLES=false
DELETE_OIDC_PROVIDER=false

usage() {
  cat <<'EOF'
Usage: scripts/teardown-aws.sh --region <aws-region> [options]

Options:
  --region <region>       AWS region containing the stacks (or set AWS_REGION)
  --stack <name>          Sample application stack name (default: ai-review-bench)
  --roles-stack <name>    Bootstrap IAM roles stack name (default: ai-review-bench-github)
  --keep-roles            Delete only the sample stack; keep the IAM roles stack
  --delete-oidc-provider  Also delete the account-wide token.actions.githubusercontent.com
                          IAM OIDC provider (use ONLY if not shared with other repos)
  -h, --help              Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --region) AWS_REGION="${2:?missing region}"; shift 2 ;;
    --stack) APP_STACK="${2:?missing stack}"; shift 2 ;;
    --roles-stack) ROLES_STACK="${2:?missing roles stack}"; shift 2 ;;
    --keep-roles) KEEP_ROLES=true; shift ;;
    --delete-oidc-provider) DELETE_OIDC_PROVIDER=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "$AWS_REGION" ]]; then
  echo "Error: --region or AWS_REGION is required." >&2
  exit 2
fi

for cmd in aws python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Error: required command '$cmd' not found in PATH." >&2
    exit 1
  fi
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_GROUP_NAME="/aws/lambda/${APP_STACK}"

stack_exists() {
  local name="$1"
  aws --no-cli-pager --region "$AWS_REGION" cloudformation describe-stacks \
    --stack-name "$name" >/dev/null 2>&1
}

echo "Checking AWS caller identity..."
ACCOUNT_ID="$(aws --no-cli-pager sts get-caller-identity --query Account --output text)"
echo "Account: $ACCOUNT_ID | Region: $AWS_REGION"

# 1. Delete sample application stack (Lambda function + CloudWatch log group)
if stack_exists "$APP_STACK"; then
  echo "Deleting sample stack '$APP_STACK'..."
  python3 "$REPO_ROOT/aws/deploy.py" delete --stack "$APP_STACK" --region "$AWS_REGION"
else
  echo "Sample stack '$APP_STACK' is already absent."
fi

# Clean up orphaned Lambda or LogGroup if created outside or left by a partial failure
if aws --no-cli-pager --region "$AWS_REGION" lambda get-function \
  --function-name "$APP_STACK" >/dev/null 2>&1; then
  echo "Deleting orphaned Lambda function '$APP_STACK'..."
  aws --no-cli-pager --region "$AWS_REGION" lambda delete-function --function-name "$APP_STACK"
fi

if [[ -n "$(aws --no-cli-pager --region "$AWS_REGION" logs describe-log-groups \
  --log-group-name-prefix "$LOG_GROUP_NAME" \
  --query "logGroups[?logGroupName=='${LOG_GROUP_NAME}'].logGroupName" --output text)" ]]; then
  echo "Deleting orphaned CloudWatch log group '$LOG_GROUP_NAME'..."
  aws --no-cli-pager --region "$AWS_REGION" logs delete-log-group --log-group-name "$LOG_GROUP_NAME"
fi

# 2. Delete bootstrap IAM roles stack (ai-review-bench-github)
if [[ "$KEEP_ROLES" == "false" ]]; then
  if stack_exists "$ROLES_STACK"; then
    echo "Deleting IAM roles stack '$ROLES_STACK'..."
    ROLES_STACK_ID="$(aws --no-cli-pager --region "$AWS_REGION" cloudformation describe-stacks \
      --stack-name "$ROLES_STACK" --query 'Stacks[0].StackId' --output text)"
    aws --no-cli-pager --region "$AWS_REGION" cloudformation delete-stack --stack-name "$ROLES_STACK_ID"
    aws --no-cli-pager --region "$AWS_REGION" cloudformation wait stack-delete-complete --stack-name "$ROLES_STACK_ID"
    echo "Removed IAM roles stack '$ROLES_STACK'."
  else
    echo "IAM roles stack '$ROLES_STACK' is already absent."
  fi
fi

# 3. Optionally delete the GitHub OIDC provider if explicitly requested
if [[ "$DELETE_OIDC_PROVIDER" == "true" ]]; then
  OIDC_ARN="arn:aws:iam::${ACCOUNT_ID}:oidc-provider/token.actions.githubusercontent.com"
  if aws --no-cli-pager iam get-open-id-connect-provider \
    --open-id-connect-provider-arn "$OIDC_ARN" >/dev/null 2>&1; then
    echo "Deleting GitHub OIDC provider '$OIDC_ARN'..."
    aws --no-cli-pager iam delete-open-id-connect-provider --open-id-connect-provider-arn "$OIDC_ARN"
  else
    echo "GitHub OIDC provider '$OIDC_ARN' is already absent."
  fi
fi

# 4. Verify zero remaining billable / tagged resources
echo "Verifying zero remaining resources in $AWS_REGION..."
REMAINING=0

if stack_exists "$APP_STACK"; then
  echo "FAIL: CloudFormation stack '$APP_STACK' still exists." >&2
  REMAINING=1
fi

if [[ "$KEEP_ROLES" == "false" ]] && stack_exists "$ROLES_STACK"; then
  echo "FAIL: CloudFormation stack '$ROLES_STACK' still exists." >&2
  REMAINING=1
fi

if aws --no-cli-pager --region "$AWS_REGION" lambda get-function \
  --function-name "$APP_STACK" >/dev/null 2>&1; then
  echo "FAIL: Lambda function '$APP_STACK' still exists." >&2
  REMAINING=1
fi

FOUND_LOGS="$(aws --no-cli-pager --region "$AWS_REGION" logs describe-log-groups \
  --log-group-name-prefix "$LOG_GROUP_NAME" \
  --query "logGroups[?logGroupName=='${LOG_GROUP_NAME}'].logGroupName" --output text)"
if [[ -n "$FOUND_LOGS" ]]; then
  echo "FAIL: CloudWatch log group '$LOG_GROUP_NAME' still exists." >&2
  REMAINING=1
fi

if TAGGED_RESOURCES="$(aws --no-cli-pager --region "$AWS_REGION" resourcegroupstaggingapi get-resources \
  --tag-filters Key=Application,Values=ai-review-benchmarks \
  --query 'ResourceTagMappingList[].ResourceARN' --output text 2>/dev/null)"; then
  if [[ -n "$TAGGED_RESOURCES" ]]; then
    echo "FAIL: Tagged resources still exist: $TAGGED_RESOURCES" >&2
    REMAINING=1
  fi
else
  echo "WARN: Skipping Resource Groups Tagging API check (missing tag:GetResources permission or API unavailable)." >&2
fi

if [[ "$REMAINING" -ne 0 ]]; then
  echo "Teardown verification FAILED." >&2
  exit 1
fi

echo "PASS: Zero remaining '$APP_STACK' Lambda, CloudWatch LogGroup, CloudFormation, or tagged resources in $AWS_REGION."
