#!/usr/bin/env bash
# Release the scheduled workloads (feature pipeline, processing jobs) to one environment.
# Same permission model as deploy.sh: CloudFormation on "<tenant>-*" stacks with the tenant's
# execution role. Code is uploaded to the tenant's workload bucket under releases/<tag>/.
set -euo pipefail

ENV_NAME="${1:?usage: deploy_workloads.sh <uat|prod>}"
: "${TENANT_ID:?}" "${RELEASE_TAG:?}" "${CFN_EXEC_ROLE_ARN:?}" "${WORKLOAD_ROLE_ARN:?}"
: "${SCHEDULER_ROLE_ARN:?}" "${WORKLOAD_BUCKET:?}" "${RAW_DATA_URI:?}"

STACK="${TENANT_ID}-workloads"
OUT="$(mktemp -d)"
export DEFINITIONS="${PWD}/build/definitions.json"

echo "Releasing ${RELEASE_TAG} to ${ENV_NAME} as ${STACK}"
python workloads/definitions.py --release "${RELEASE_TAG}" --out "${DEFINITIONS}"
(cd workloads && npx --yes aws-cdk@2 synth --app "python3 stack.py" --quiet --output "${OUT}")

aws cloudformation deploy \
  --stack-name "${STACK}" \
  --template-file "${OUT}/Workloads.template.json" \
  --role-arn "${CFN_EXEC_ROLE_ARN}" \
  --no-fail-on-empty-changeset \
  --tags TenantId="${TENANT_ID}" Environment="${ENV_NAME}" Release="${RELEASE_TAG}" \
         GitSha="${GITHUB_SHA:-local}"
