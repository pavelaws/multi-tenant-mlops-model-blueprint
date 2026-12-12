"""Development account: per-tenant pipeline roles, working buckets and GitHub build roles.

SageMaker Studio itself (Domain, user profiles, private Spaces) comes from the study-isolated
workbench pattern and is not repeated here.
"""
from __future__ import annotations

from aws_cdk import Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from constructs import Construct

from .config import Names, PlatformConfig
from .github import oidc_provider, tenant_github_role


def _s3_arns(uri: str) -> tuple[str, str]:
    """s3://bucket/prefix/ -> (bucket ARN, objects-under-prefix ARN)."""
    bucket, _, prefix = uri.removeprefix("s3://").partition("/")
    return f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/{prefix}*"


class DevelopmentStack(Stack):
    def __init__(self, scope: Construct, cid: str, *, cfg: PlatformConfig,
                 existing_oidc_provider: bool = False, **kwargs) -> None:
        super().__init__(scope, cid, **kwargs)
        names = Names(cfg)
        provider = oidc_provider(self, existing_oidc_provider)
        shared = cfg.accounts["shared"]

        for t in cfg.tenants_in("dev"):
            tid = t.id
            work = s3.Bucket(
                self, f"Work-{tid}",
                bucket_name=names.dev_bucket(tid),
                encryption=s3.BucketEncryption.S3_MANAGED,
                enforce_ssl=True,
                block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                removal_policy=RemovalPolicy.DESTROY,
                auto_delete_objects=False,
                lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(90))],
            )

            # Role the SageMaker pipeline and its jobs run as
            pipeline = iam.Role(
                self, f"Pipeline-{tid}",
                role_name=names.pipeline_role(tid),
                assumed_by=iam.ServicePrincipal("sagemaker.amazonaws.com"),
            )
            pipeline.add_to_policy(iam.PolicyStatement(
                sid="RunPipelineJobs",
                actions=["sagemaker:CreateProcessingJob", "sagemaker:CreateTrainingJob",
                         "sagemaker:Describe*", "sagemaker:List*", "sagemaker:AddTags",
                         "sagemaker:StopProcessingJob", "sagemaker:StopTrainingJob"],
                resources=["*"],   # pipeline job names are generated, so they can't carry a tenant prefix
            ))
            pipeline.add_to_policy(iam.PolicyStatement(
                sid="RegisterInSharedRegistry",
                actions=["sagemaker:CreateModelPackage", "sagemaker:DescribeModelPackageGroup",
                         "sagemaker:DescribeModelPackage"],
                resources=[names.group_arn(tid), names.versions_arn(tid)],
            ))
            pipeline.add_to_policy(iam.PolicyStatement(
                sid="PassOwnRole",
                actions=["iam:PassRole"],
                resources=[pipeline.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}},
            ))
            feat_bucket, feat_objects = _s3_arns(t.feature_data_uri)
            artifacts = f"arn:aws:s3:::{names.artifact_bucket(tid)}"
            pipeline.add_to_policy(iam.PolicyStatement(
                sid="TenantData",
                actions=["s3:GetObject", "s3:PutObject", "s3:ListBucket", "s3:GetBucketLocation"],
                resources=[work.bucket_arn, work.arn_for_objects("*"), artifacts, f"{artifacts}/*"],
            ))
            pipeline.add_to_policy(iam.PolicyStatement(
                sid="ReadTenantFeatures",   # the data lake bucket policy must grant this role too
                actions=["s3:GetObject", "s3:ListBucket"],
                resources=[feat_bucket, feat_objects],
            ))
            pipeline.add_to_policy(iam.PolicyStatement(
                sid="TenantKey",
                actions=["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
                resources=[f"arn:aws:kms:{self.region}:{shared}:key/*"],
                conditions={"ForAnyValue:StringEquals": {"kms:ResourceAliases": names.key_alias(tid)}},
            ))
            pipeline.add_to_policy(iam.PolicyStatement(
                sid="LogsAndImages",
                actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents",
                         "logs:DescribeLogStreams", "cloudwatch:PutMetricData",
                         "ecr:GetAuthorizationToken", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
                resources=["*"],
            ))

            # Role the tenant's build workflow assumes from GitHub (environment <tenant>-dev)
            gha = tenant_github_role(
                self, provider, tenant_id=tid, repo=t.repo,
                github_environment=names.github_environment(tid, "dev"),
                role_name=names.gha_role(tid, "dev"),
            )
            gha.add_to_policy(iam.PolicyStatement(
                sid="ManageOwnPipeline",
                actions=["sagemaker:CreatePipeline", "sagemaker:UpdatePipeline", "sagemaker:DescribePipeline",
                         "sagemaker:StartPipelineExecution", "sagemaker:DescribePipelineExecution",
                         "sagemaker:ListPipelineExecutionSteps", "sagemaker:AddTags"],
                resources=[f"arn:aws:sagemaker:{self.region}:{self.account}:pipeline/{tid}-*",
                           f"arn:aws:sagemaker:{self.region}:{self.account}:pipeline/{tid}-*/execution/*"],
            ))
            gha.add_to_policy(iam.PolicyStatement(
                sid="PassPipelineRole",
                actions=["iam:PassRole"],
                resources=[pipeline.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}},
            ))
            gha.add_to_policy(iam.PolicyStatement(
                sid="UploadCode",
                actions=["s3:GetObject", "s3:PutObject", "s3:ListBucket", "s3:GetBucketLocation"],
                resources=[work.bucket_arn, work.arn_for_objects("*")],
            ))

            for c in (work, pipeline):
                Tags.of(c).add("TenantId", tid)
