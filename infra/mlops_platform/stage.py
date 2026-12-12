"""UAT and production accounts: everything a tenant needs to run its model there.

Per tenant: a GitHub deploy role that can only drive CloudFormation, a CloudFormation execution
role scoped to the tenant's resources, a model execution role and data capture bucket for
endpoints, a workload role, scheduler role and bucket for scheduled pipelines (feature
engineering and processing jobs), and the drift alert path (SNS email plus a repository
dispatch that opens a GitHub issue).
"""
from __future__ import annotations

from aws_cdk import Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subs
from constructs import Construct

from .config import Names, PlatformConfig
from .github import github_dispatch_destination, oidc_provider, tenant_github_role


class StageStack(Stack):
    def __init__(self, scope: Construct, cid: str, *, cfg: PlatformConfig, env_name: str,
                 existing_oidc_provider: bool = False, **kwargs) -> None:
        super().__init__(scope, cid, **kwargs)
        assert env_name in ("uat", "prod")
        names = Names(cfg)
        provider = oidc_provider(self, existing_oidc_provider)
        shared = cfg.accounts["shared"]
        arn = lambda kind, tid: f"arn:aws:sagemaker:{self.region}:{self.account}:{kind}/{tid}-*"  # noqa: E731

        for t in cfg.tenants_in(env_name):
            tid = t.id
            capture = s3.Bucket(
                self, f"Capture-{tid}",
                bucket_name=names.capture_bucket(tid, env_name),
                encryption=s3.BucketEncryption.S3_MANAGED,
                enforce_ssl=True,
                versioned=True,
                block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                removal_policy=RemovalPolicy.RETAIN,
                lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(365))],
            )

            # Role the endpoint, batch transform and Model Monitor run as
            model = iam.Role(
                self, f"Model-{tid}",
                role_name=names.model_role(tid),
                assumed_by=iam.ServicePrincipal("sagemaker.amazonaws.com"),
            )
            artifacts = f"arn:aws:s3:::{names.artifact_bucket(tid)}"
            model.add_to_policy(iam.PolicyStatement(
                sid="ReadArtifactsFromSharedServices",
                actions=["s3:GetObject", "s3:ListBucket"],
                resources=[artifacts, f"{artifacts}/*"],
            ))
            model.add_to_policy(iam.PolicyStatement(
                sid="DecryptArtifacts",
                actions=["kms:Decrypt", "kms:DescribeKey"],
                resources=[f"arn:aws:kms:{self.region}:{shared}:key/*"],
                conditions={"ForAnyValue:StringEquals": {"kms:ResourceAliases": names.key_alias(tid)}},
            ))
            model.add_to_policy(iam.PolicyStatement(
                sid="CaptureAndResults",
                actions=["s3:GetObject", "s3:PutObject", "s3:ListBucket"],
                resources=[capture.bucket_arn, capture.arn_for_objects("*")],
            ))
            model.add_to_policy(iam.PolicyStatement(
                sid="LogsMetricsImages",
                actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents",
                         "logs:DescribeLogStreams", "cloudwatch:PutMetricData",
                         "ecr:GetAuthorizationToken", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
                resources=["*"],
            ))

            # Scheduled workloads (feature pipelines, processing jobs): their bucket and the roles they run as
            workload_bucket = s3.Bucket(
                self, f"Workload-{tid}",
                bucket_name=names.workload_bucket(tid, env_name),
                encryption=s3.BucketEncryption.S3_MANAGED,
                enforce_ssl=True,
                versioned=True,
                block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                removal_policy=RemovalPolicy.RETAIN,
                lifecycle_rules=[s3.LifecycleRule(noncurrent_version_expiration=Duration.days(90))],
            )
            workload = iam.Role(
                self, f"Workload-{tid}-role",
                role_name=names.workload_role(tid),
                assumed_by=iam.ServicePrincipal("sagemaker.amazonaws.com"),
            )
            workload.add_to_policy(iam.PolicyStatement(
                sid="RunPipelineJobs",
                actions=["sagemaker:CreateProcessingJob", "sagemaker:DescribeProcessingJob",
                         "sagemaker:StopProcessingJob", "sagemaker:AddTags"],
                resources=["*"],   # pipeline job names are generated, so they can't carry a tenant prefix
            ))
            workload.add_to_policy(iam.PolicyStatement(
                sid="PassOwnRole",
                actions=["iam:PassRole"],
                resources=[workload.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}},
            ))
            raw_bucket, _, raw_prefix = t.raw_data_uri.removeprefix("s3://").partition("/")
            workload.add_to_policy(iam.PolicyStatement(
                sid="ReadRawDeviceData",   # the data lake bucket policy must grant this role too
                actions=["s3:GetObject", "s3:ListBucket"],
                resources=[f"arn:aws:s3:::{raw_bucket}", f"arn:aws:s3:::{raw_bucket}/{raw_prefix}*"],
            ))
            workload.add_to_policy(iam.PolicyStatement(
                sid="TenantWorkloadData",
                actions=["s3:GetObject", "s3:PutObject", "s3:ListBucket", "s3:GetBucketLocation"],
                resources=[workload_bucket.bucket_arn, workload_bucket.arn_for_objects("*")],
            ))
            workload.add_to_policy(iam.PolicyStatement(
                sid="LogsMetricsImages",
                actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents",
                         "logs:DescribeLogStreams", "cloudwatch:PutMetricData",
                         "ecr:GetAuthorizationToken", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
                resources=["*"],
            ))
            scheduler = iam.Role(
                self, f"Scheduler-{tid}",
                role_name=names.scheduler_role(tid),
                assumed_by=iam.ServicePrincipal("scheduler.amazonaws.com",
                                                conditions={"StringEquals": {"aws:SourceAccount": self.account}}),
            )
            scheduler.add_to_policy(iam.PolicyStatement(
                sid="StartOwnPipelines",
                actions=["sagemaker:StartPipelineExecution"],
                resources=[arn("pipeline", tid)],
            ))

            # CloudFormation execution role: the only role that creates the tenant's SageMaker resources
            cfn_exec = iam.Role(
                self, f"CfnExec-{tid}",
                role_name=names.cfn_exec_role(tid),
                assumed_by=iam.ServicePrincipal("cloudformation.amazonaws.com"),
            )
            cfn_exec.add_to_policy(iam.PolicyStatement(
                sid="TenantSageMakerResources",
                actions=["sagemaker:CreateModel", "sagemaker:DeleteModel", "sagemaker:DescribeModel",
                         "sagemaker:CreateEndpointConfig", "sagemaker:DeleteEndpointConfig",
                         "sagemaker:DescribeEndpointConfig", "sagemaker:CreateEndpoint",
                         "sagemaker:UpdateEndpoint", "sagemaker:DeleteEndpoint", "sagemaker:DescribeEndpoint",
                         "sagemaker:AddTags", "sagemaker:DeleteTags", "sagemaker:ListTags"],
                resources=[arn("model", tid), arn("endpoint-config", tid), arn("endpoint", tid)],
            ))
            cfn_exec.add_to_policy(iam.PolicyStatement(
                sid="TenantPipelines",   # feature pipelines and processing jobs, released by git tag
                actions=["sagemaker:CreatePipeline", "sagemaker:UpdatePipeline", "sagemaker:DeletePipeline",
                         "sagemaker:DescribePipeline", "sagemaker:AddTags", "sagemaker:DeleteTags",
                         "sagemaker:ListTags"],
                resources=[arn("pipeline", tid)],
            ))
            cfn_exec.add_to_policy(iam.PolicyStatement(
                sid="TenantSchedules",
                actions=["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:DeleteSchedule",
                         "scheduler:GetSchedule"],
                resources=[f"arn:aws:scheduler:{self.region}:{self.account}:schedule/default/{tid}-*"],
            ))
            cfn_exec.add_to_policy(iam.PolicyStatement(
                sid="PassWorkloadRoles",
                actions=["iam:PassRole"],
                resources=[workload.role_arn, scheduler.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": ["sagemaker.amazonaws.com",
                                                                     "scheduler.amazonaws.com"]}},
            ))
            cfn_exec.add_to_policy(iam.PolicyStatement(
                sid="ReadApprovedVersions",   # CreateModel reads the version from the shared registry
                actions=["sagemaker:DescribeModelPackage"],
                resources=[names.versions_arn(tid)],
            ))
            cfn_exec.add_to_policy(iam.PolicyStatement(
                sid="PassModelRole",
                actions=["iam:PassRole"],
                resources=[model.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}},
            ))
            cfn_exec.add_to_policy(iam.PolicyStatement(
                sid="ScalingAndAlarms",
                actions=["application-autoscaling:*", "cloudwatch:PutMetricAlarm", "cloudwatch:DeleteAlarms",
                         "cloudwatch:DescribeAlarms"],
                resources=["*"],
            ))
            cfn_exec.add_to_policy(iam.PolicyStatement(
                sid="AutoScalingServiceRole",
                actions=["iam:CreateServiceLinkedRole"],
                resources=[f"arn:aws:iam::{self.account}:role/aws-service-role/"
                           "sagemaker.application-autoscaling.amazonaws.com/*"],
            ))

            # GitHub deploy role: CloudFormation on the tenant's stacks, nothing else that writes
            gha = tenant_github_role(
                self, provider, tenant_id=tid, repo=t.repo,
                github_environment=names.github_environment(tid, env_name),
                role_name=names.gha_role(tid, env_name),
            )
            gha.add_to_policy(iam.PolicyStatement(
                sid="TenantStacksOnly",
                actions=["cloudformation:CreateChangeSet", "cloudformation:ExecuteChangeSet",
                         "cloudformation:DescribeChangeSet", "cloudformation:DeleteChangeSet",
                         "cloudformation:DescribeStacks", "cloudformation:DescribeStackEvents",
                         "cloudformation:GetTemplateSummary"],
                resources=[f"arn:aws:cloudformation:{self.region}:{self.account}:stack/{tid}-*/*"],
            ))
            gha.add_to_policy(iam.PolicyStatement(
                sid="PassExecRoleToCloudFormation",
                actions=["iam:PassRole"],
                resources=[cfn_exec.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "cloudformation.amazonaws.com"}},
            ))
            gha.add_to_policy(iam.PolicyStatement(
                sid="TestAndMonitorOwnEndpoint",
                actions=["sagemaker:InvokeEndpoint", "sagemaker:DescribeEndpoint",
                         "sagemaker:CreateMonitoringSchedule", "sagemaker:UpdateMonitoringSchedule",
                         "sagemaker:DescribeMonitoringSchedule", "sagemaker:AddTags",
                         "sagemaker:CreateTransformJob", "sagemaker:DescribeTransformJob"],
                resources=[arn("endpoint", tid), arn("monitoring-schedule", tid), arn("transform-job", tid),
                           arn("model", tid)],
            ))
            gha.add_to_policy(iam.PolicyStatement(
                sid="UploadWorkloadCode",   # pipeline definitions reference scripts uploaded at release time
                actions=["s3:PutObject", "s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"],
                resources=[workload_bucket.bucket_arn, workload_bucket.arn_for_objects("releases/*")],
            ))
            gha.add_to_policy(iam.PolicyStatement(
                sid="SmokeRunOwnPipelines",
                actions=["sagemaker:StartPipelineExecution", "sagemaker:DescribePipelineExecution",
                         "sagemaker:ListPipelineExecutionSteps", "sagemaker:DescribePipeline"],
                resources=[arn("pipeline", tid), f"{arn('pipeline', tid)}/execution/*"],
            ))
            gha.add_to_policy(iam.PolicyStatement(
                sid="ReadVersionForMonitoring",
                actions=["sagemaker:DescribeModelPackage"],
                resources=[names.versions_arn(tid)],
            ))
            gha.add_to_policy(iam.PolicyStatement(
                sid="PassModelRoleForMonitoring",
                actions=["iam:PassRole"],
                resources=[model.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}},
            ))
            gha.add_to_policy(iam.PolicyStatement(
                sid="DriftAlarms",
                actions=["cloudwatch:PutMetricAlarm", "cloudwatch:DescribeAlarms"],
                resources=[f"arn:aws:cloudwatch:{self.region}:{self.account}:alarm:{tid}-drift-*"],
            ))

            # Drift: email the team, and open a GitHub issue through a repository dispatch.
            # Nothing on this path deploys a model.
            topic = sns.Topic(self, f"Drift-{tid}", topic_name=f"{tid}-drift-{env_name}")
            for email in t.oncall_emails:
                topic.add_subscription(subs.EmailSubscription(email))
            destination = github_dispatch_destination(
                self, tenant_id=tid, repo=t.repo, secret_name=names.dispatch_secret(tid)
            )
            events.Rule(
                self, f"DriftAlarm-{tid}",
                event_pattern=events.EventPattern(
                    source=["aws.cloudwatch"],
                    detail_type=["CloudWatch Alarm State Change"],
                    detail={"alarmName": [{"prefix": f"{tid}-drift-"}], "state": {"value": ["ALARM"]}},
                ),
                targets=[
                    targets.SnsTopic(topic),
                    targets.ApiDestination(destination, event=events.RuleTargetInput.from_object({
                        "event_type": "drift-detected",
                        "client_payload": {
                            "environment": env_name,
                            "alarm": events.EventField.from_path("$.detail.alarmName"),
                            "reason": events.EventField.from_path("$.detail.state.reason"),
                        },
                    })),
                ],
            )

            for c in (capture, model, cfn_exec, topic, workload_bucket, workload, scheduler):
                Tags.of(c).add("TenantId", tid)
