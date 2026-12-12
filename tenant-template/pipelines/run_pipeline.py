"""Create or update the tenant's pipeline and start an execution. Called by the build workflow."""
import argparse
import os

from pipeline import get_pipeline


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--git-sha", required=True)
    p.add_argument("--wait", action="store_true", help="block until the execution finishes")
    args = p.parse_args()

    env = os.environ
    tenant_id = env["TENANT_ID"]
    pipeline = get_pipeline(
        tenant_id=tenant_id,
        region=env["AWS_REGION"],
        role=env["PIPELINE_ROLE_ARN"],
        work_bucket=env["DEV_BUCKET"],
        artifact_bucket=env["ARTIFACT_BUCKET"],
        model_package_group_arn=env["MODEL_PACKAGE_GROUP_ARN"],
        feature_data_uri=env["FEATURE_DATA_URI"],
    )
    pipeline.upsert(role_arn=env["PIPELINE_ROLE_ARN"], tags=[{"Key": "TenantId", "Value": tenant_id}])
    execution = pipeline.start(parameters={"GitSha": args.git_sha})
    print(f"Started {execution.arn}")
    if args.wait:
        execution.wait(delay=60, max_attempts=180)


if __name__ == "__main__":
    main()
