#!/usr/bin/env bash
# Deploy hpgen as a once-a-minute Lambda that inserts every 15 s (see template.yaml and generator/hpgen/aws_lambda.py).
#
#   deploy/lambda/deploy.sh [--disabled] [--seed-state FILE]
#   deploy/lambda/deploy.sh --pause | --resume
#
# Steps: Secrets Manager secret from .env (created once, updated on every run), ECR repository,
# arm64 image build + push, CloudFormation stack "heatpump-hpgen". --seed-state uploads a state
# file written by `python -m hpgen.aws_lambda --local-state FILE`, so the first Lambda run
# continues that simulator without a seam. --pause / --resume only toggle the schedule.
#
# Uses AWS_PROFILE (default: "default") and AWS_REGION (default: eu-central-1). Stop any other
# `hpgen stream` first: two writers duplicate rows.
set -euo pipefail

export AWS_PROFILE=${AWS_PROFILE:-default}
export AWS_REGION=${AWS_REGION:-eu-central-1}
STACK=heatpump-hpgen
REPO=heatpump-hpgen
SECRET=heatpump-demo/clickhouse
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)

seed="" state=ENABLED only_schedule=""
while [ $# -gt 0 ]; do
  case $1 in
    --seed-state) seed=$2; shift 2 ;;
    --disabled) state=DISABLED; shift ;;  # full deploy, schedule off (e.g. before seeding)
    --pause) state=DISABLED; only_schedule=1; shift ;;
    --resume) state=ENABLED; only_schedule=1; shift ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done

if [ -n "$only_schedule" ]; then
  aws cloudformation update-stack --stack-name $STACK --use-previous-template --capabilities CAPABILITY_IAM \
    --parameters ParameterKey=ScheduleState,ParameterValue=$state \
                 ParameterKey=ImageUri,UsePreviousValue=true ParameterKey=SecretArn,UsePreviousValue=true >/dev/null
  aws cloudformation wait stack-update-complete --stack-name $STACK
  echo "schedule: $state"
  exit 0
fi

account=$(aws sts get-caller-identity --query Account --output text)
echo "account $account, region $AWS_REGION"

# --- secret: JSON built from .env in a private temp file, never printed
tmp=$(mktemp); chmod 600 "$tmp"; trap 'rm -f "$tmp"' EXIT
python3 - "$ROOT/.env" "$tmp" <<'EOF'
import json, sys
env = {}
for line in open(sys.argv[1]):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, _, v = line.partition("=")
        env[k.strip()] = v.strip().strip("'\"")
s = {k: env[f"CLICKHOUSE_{k.upper()}"] for k in ("host", "port", "username", "password", "secure")}
json.dump(s, open(sys.argv[2], "w"))
EOF
if secret_arn=$(aws secretsmanager describe-secret --secret-id $SECRET --query ARN --output text 2>/dev/null); then
  aws secretsmanager put-secret-value --secret-id $SECRET --secret-string "file://$tmp" >/dev/null
  echo "secret updated: $SECRET"
else
  secret_arn=$(aws secretsmanager create-secret --name $SECRET --description "ClickHouse coordinates for hpgen" \
    --secret-string "file://$tmp" --query ARN --output text)
  echo "secret created: $SECRET"
fi
rm -f "$tmp"

# --- image
aws ecr describe-repositories --repository-names $REPO >/dev/null 2>&1 ||
  aws ecr create-repository --repository-name $REPO --image-scanning-configuration scanOnPush=false >/dev/null
registry=$account.dkr.ecr.$AWS_REGION.amazonaws.com
aws ecr get-login-password | docker login --username AWS --password-stdin "$registry" >/dev/null
build=$(mktemp -d)
cp -R "$ROOT/generator/hpgen" "$build/hpgen"
find "$build/hpgen" -name __pycache__ -prune -exec rm -rf {} +
(cd "$ROOT/generator" && uv export --frozen --no-dev --no-hashes --no-emit-project -q) > "$build/requirements.txt"
docker build --platform linux/arm64 --provenance=false -t "$registry/$REPO:latest" -f "$HERE/Dockerfile" "$build"
docker push -q "$registry/$REPO:latest" >/dev/null
rm -rf "$build"
digest=$(aws ecr describe-images --repository-name $REPO --image-ids imageTag=latest \
  --query 'imageDetails[0].imageDigest' --output text)
echo "image $REPO@$digest"

# --- stack
aws cloudformation deploy --stack-name $STACK --template-file "$HERE/template.yaml" \
  --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset \
  --parameter-overrides "ImageUri=$registry/$REPO@$digest" "SecretArn=$secret_arn" "ScheduleState=$state"
bucket=$(aws cloudformation describe-stacks --stack-name $STACK \
  --query "Stacks[0].Outputs[?OutputKey=='StateBucket'].OutputValue" --output text)
echo "state bucket $bucket"

if [ -n "$seed" ]; then
  aws s3 cp --quiet "$seed" "s3://$bucket/hpgen/state.pkl.gz"
  echo "seeded state from $seed"
fi
echo "logs: aws logs tail /aws/lambda/heatpump-hpgen --follow"
