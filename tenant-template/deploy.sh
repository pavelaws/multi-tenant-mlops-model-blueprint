#!/usr/bin/env bash
# Deploy one approved model version to one environment.
# The GitHub role may only run CloudFormation on stacks named "<tenant>-*" and pass the
# tenant's CloudFormation execution role, which does the actual work.
set -euo pipefail

ENV_NAME="${1:?usage: deploy.sh <uat|prod>}"
: "${TENANT_ID:?}" "${MODEL_PACKAGE_ARN:?}" "${MODEL_VERSION:?}" "${CFN_EXEC_ROLE_ARN:?}"
: "${MODEL_ROLE_ARN:?}" "${CAPTURE_BUCKET:?}"

STACK="${TENANT_ID}-dropout-endpoint"
OUT="$(mktemp -d)"

echo "Deploying ${MODEL_PACKAGE_ARN} (version ${MODEL_VERSION}) to ${ENV_NAME} as ${STACK}"
(cd endpoint && npx --yes aws-cdk@2 synth --quiet --output "${OUT}")

aws cloudformation deploy \
  --stack-name "${STACK}" \
  --template-file "${OUT}/Endpoint.template.json" \
  --role-arn "${CFN_EXEC_ROLE_ARN}" \
  --no-fail-on-empty-changeset \
  --tags TenantId="${TENANT_ID}" Environment="${ENV_NAME}" ModelVersion="${MODEL_VERSION}" \
         GitSha="${GITHUB_SHA:-local}"
