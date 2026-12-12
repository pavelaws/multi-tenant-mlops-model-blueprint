"""UAT smoke run: start each released pipeline once and wait for it to succeed."""
import json
import os
import sys
import time

import boto3

sm = boto3.client("sagemaker", region_name=os.environ["AWS_REGION"])
definitions = json.load(open(os.environ.get("DEFINITIONS", "build/definitions.json")))
release = os.environ["RELEASE_TAG"]

executions = {
    w["pipeline_name"]: sm.start_pipeline_execution(
        PipelineName=w["pipeline_name"],
        PipelineExecutionDisplayName=f"smoke-{release}".replace(".", "-")[:82],
    )["PipelineExecutionArn"]
    for w in definitions.values()
}

deadline = time.time() + 3600
pending = dict(executions)
while pending and time.time() < deadline:
    time.sleep(30)
    for name, arn in list(pending.items()):
        status = sm.describe_pipeline_execution(PipelineExecutionArn=arn)["PipelineExecutionStatus"]
        if status in ("Succeeded", "Failed", "Stopped"):
            print(f"{name}: {status}")
            pending.pop(name)
            if status != "Succeeded":
                sys.exit(f"{name} did not succeed ({arn})")

if pending:
    sys.exit(f"timed out waiting for {sorted(pending)}")
