#!/usr/bin/env python3
"""Workloads stack for one release: a SageMaker pipeline and a schedule per workload.

Synthesized in CI from build/definitions.json and deployed like the endpoint stack, with
`aws cloudformation deploy --role-arn <tenant CloudFormation execution role>`.
"""
import json
import os
from pathlib import Path

from aws_cdk import App, Aws, BootstraplessSynthesizer, CfnTag, Stack
from aws_cdk import aws_sagemaker as sagemaker
from aws_cdk import aws_scheduler as scheduler
from constructs import Construct

E = os.environ


class WorkloadsStack(Stack):
    def __init__(self, scope: Construct, cid: str, **kwargs) -> None:
        super().__init__(scope, cid, synthesizer=BootstraplessSynthesizer(), **kwargs)
        tenant, release = E["TENANT_ID"], E["RELEASE_TAG"]
        definitions = json.loads(Path(E.get("DEFINITIONS", "build/definitions.json")).read_text())

        for name, w in definitions.items():
            pipeline = sagemaker.CfnPipeline(
                self, f"Pipeline-{name}",
                pipeline_name=w["pipeline_name"],
                pipeline_description=f"{w['description']} (release {release})",
                role_arn=E["WORKLOAD_ROLE_ARN"],
                pipeline_definition={"PipelineDefinitionBody": w["definition"]},
                tags=[CfnTag(key="TenantId", value=tenant), CfnTag(key="Release", value=release),
                      CfnTag(key="GitSha", value=E.get("GITHUB_SHA", "local"))],
            )
            target_arn = f"arn:{Aws.PARTITION}:sagemaker:{Aws.REGION}:{Aws.ACCOUNT_ID}:pipeline/{w['pipeline_name']}"
            schedule = scheduler.CfnSchedule(
                self, f"Schedule-{name}",
                name=f"{tenant}-{name}",
                description=f"Starts {w['pipeline_name']} (release {release})",
                schedule_expression=w["schedule"],
                flexible_time_window=scheduler.CfnSchedule.FlexibleTimeWindowProperty(mode="OFF"),
                target=scheduler.CfnSchedule.TargetProperty(
                    arn=target_arn,   # a pipeline ARN is a templated target: Scheduler calls StartPipelineExecution
                    role_arn=E["SCHEDULER_ROLE_ARN"],
                    retry_policy=scheduler.CfnSchedule.RetryPolicyProperty(maximum_retry_attempts=2),
                ),
            )
            schedule.node.add_dependency(pipeline)


app = App()
WorkloadsStack(app, "Workloads")
app.synth()
