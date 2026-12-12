"""Build the pipeline definitions for one release (SageMaker Python SDK v2).

Run in the release workflow with the stage account's credentials. Building a definition uploads
the processing scripts to s3://<workload bucket>/releases/<tag>/, so every release points at its
own immutable copy of the code. Output: a JSON file the CDK stack in stack.py deploys.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import yaml
from sagemaker.processing import ProcessingInput, ProcessingOutput
from sagemaker.sklearn.processing import SKLearnProcessor
from sagemaker.workflow.execution_variables import ExecutionVariables
from sagemaker.workflow.functions import Join
from sagemaker.workflow.parameters import ParameterString
from sagemaker.workflow.pipeline import Pipeline
from sagemaker.workflow.pipeline_context import PipelineSession
from sagemaker.workflow.steps import ProcessingStep

HERE = Path(__file__).parent
SKLEARN_VERSION = "1.2-1"   # pinned framework image; pin custom images by digest instead


def processor(session, role, tenant, name, instance_type):
    return SKLearnProcessor(
        framework_version=SKLEARN_VERSION, role=role, instance_type=instance_type, instance_count=1,
        sagemaker_session=session, base_job_name=f"{tenant}-{name}",
    )


def features_pipeline(session, *, tenant, role, bucket, raw_data_uri, release, instance_type) -> Pipeline:
    raw = ParameterString("RawData", default_value=raw_data_uri)
    out = Join(on="/", values=[f"s3://{bucket}/features", ExecutionVariables.PIPELINE_EXECUTION_ID])
    step = ProcessingStep(
        name="BuildFeatures",
        step_args=processor(session, role, tenant, "features", instance_type).run(
            code=str(HERE / "scripts" / "build_features.py"),
            inputs=[ProcessingInput(source=raw, destination="/opt/ml/processing/input")],
            outputs=[ProcessingOutput(output_name="features", source="/opt/ml/processing/features",
                                      destination=out)],
            arguments=["--release", release],
        ),
    )
    return Pipeline(name=f"{tenant}-features", parameters=[raw], steps=[step], sagemaker_session=session)


def sensor_qc_pipeline(session, *, tenant, role, bucket, raw_data_uri, release, instance_type) -> Pipeline:
    raw = ParameterString("RawData", default_value=raw_data_uri)
    out = Join(on="/", values=[f"s3://{bucket}/sensor-qc", ExecutionVariables.PIPELINE_EXECUTION_ID])
    step = ProcessingStep(
        name="SensorQualityReport",
        step_args=processor(session, role, tenant, "sensor-qc", instance_type).run(
            code=str(HERE / "scripts" / "sensor_qc.py"),
            inputs=[ProcessingInput(source=raw, destination="/opt/ml/processing/input")],
            outputs=[ProcessingOutput(output_name="report", source="/opt/ml/processing/report",
                                      destination=out)],
            arguments=["--release", release],
        ),
    )
    return Pipeline(name=f"{tenant}-sensor-qc", parameters=[raw], steps=[step], sagemaker_session=session)


BUILDERS = {"features": features_pipeline, "sensor-qc": sensor_qc_pipeline}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--release", required=True, help="git tag being released")
    p.add_argument("--out", default="build/definitions.json")
    args = p.parse_args()

    e = os.environ
    tenant, bucket = e["TENANT_ID"], e["WORKLOAD_BUCKET"]
    session = PipelineSession(default_bucket=bucket, default_bucket_prefix=f"releases/{args.release}")
    config = yaml.safe_load((HERE / "workloads.yaml").read_text())

    result = {}
    for name, spec in config.items():
        pipeline = BUILDERS[name](
            session, tenant=tenant, role=e["WORKLOAD_ROLE_ARN"], bucket=bucket,
            raw_data_uri=e["RAW_DATA_URI"], release=args.release, instance_type=spec["instance_type"],
        )
        result[name] = {
            "pipeline_name": pipeline.name,
            "description": spec["description"],
            "schedule": spec["schedule"],
            "definition": pipeline.definition(),
        }
        print(f"built {pipeline.name}")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
