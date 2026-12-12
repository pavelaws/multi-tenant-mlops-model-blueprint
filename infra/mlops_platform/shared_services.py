"""Shared services account: Model Registry, artifact buckets and keys, approval rules, approver policies.

Deploy this stack last. Its key, bucket and registry policies name the per-tenant roles in the
development, UAT and production accounts, and IAM rejects policies whose role principals do not exist.
"""
from __future__ import annotations

from aws_cdk import CfnTag, Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_sagemaker as sagemaker
from constructs import Construct

from .config import STAGES, Names, PlatformConfig
from .github import github_dispatch_destination


class SharedServicesStack(Stack):
    def __init__(self, scope: Construct, cid: str, *, cfg: PlatformConfig, **kwargs) -> None:
        super().__init__(scope, cid, **kwargs)
        names = Names(cfg)

        for tid, t in cfg.tenants.items():
            stages = [e for e in STAGES if t.in_env(e)]
            pipeline_role = names.role_arn("dev", names.pipeline_role(tid))
            model_roles = [names.role_arn(e, names.model_role(tid)) for e in stages]

            # One key per tenant: cross-account models need a customer managed key,
            # and a key per tenant keeps every key policy readable for an auditor.
            key = kms.Key(
                self, f"Key-{tid}",
                alias=names.key_alias(tid),
                enable_key_rotation=True,
                removal_policy=RemovalPolicy.RETAIN,
            )
            key.add_to_resource_policy(iam.PolicyStatement(
                sid="PipelineUsesKey",
                principals=[iam.ArnPrincipal(pipeline_role)],
                actions=["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"],
                resources=["*"],
            ))
            if model_roles:
                key.add_to_resource_policy(iam.PolicyStatement(
                    sid="StagesDecryptThroughS3",
                    principals=[iam.ArnPrincipal(a) for a in model_roles],
                    actions=["kms:Decrypt", "kms:DescribeKey"],
                    resources=["*"],
                    conditions={"StringEquals": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}},
                ))

            bucket = s3.Bucket(
                self, f"Artifacts-{tid}",
                bucket_name=names.artifact_bucket(tid),
                encryption=s3.BucketEncryption.KMS,
                encryption_key=key,
                bucket_key_enabled=True,
                versioned=True,
                enforce_ssl=True,
                block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                removal_policy=RemovalPolicy.RETAIN,   # model evidence outlives the stack
                lifecycle_rules=[s3.LifecycleRule(abort_incomplete_multipart_upload_after=Duration.days(7))],
            )
            bucket.add_to_resource_policy(iam.PolicyStatement(
                sid="PipelineReadsWrites",
                principals=[iam.ArnPrincipal(pipeline_role)],
                actions=["s3:GetObject", "s3:PutObject", "s3:ListBucket", "s3:GetBucketLocation"],
                resources=[bucket.bucket_arn, bucket.arn_for_objects("*")],
            ))
            if model_roles:
                bucket.add_to_resource_policy(iam.PolicyStatement(
                    sid="StagesRead",
                    principals=[iam.ArnPrincipal(a) for a in model_roles],
                    actions=["s3:GetObject", "s3:ListBucket"],
                    resources=[bucket.bucket_arn, bucket.arn_for_objects("*")],
                ))

            # Model package group: the tenant's dev pipeline registers, UAT and prod accounts read.
            # Identity policies inside those accounts decide which role may read which group.
            statements = [{
                "Sid": "RegisterFromDev",
                "Effect": "Allow",
                "Principal": {"AWS": pipeline_role},
                "Action": ["sagemaker:CreateModelPackage", "sagemaker:DescribeModelPackageGroup"],
                "Resource": [names.group_arn(tid), names.versions_arn(tid)],
            }]
            if stages:
                statements.append({
                    "Sid": "ReadFromStages",
                    "Effect": "Allow",
                    "Principal": {"AWS": [f"arn:aws:iam::{cfg.accounts[e]}:root" for e in stages]},
                    "Action": ["sagemaker:DescribeModelPackage", "sagemaker:ListModelPackages",
                               "sagemaker:DescribeModelPackageGroup"],
                    "Resource": [names.group_arn(tid), names.versions_arn(tid)],
                })
            sagemaker.CfnModelPackageGroup(
                self, f"Group-{tid}",
                model_package_group_name=t.model_package_group,
                model_package_group_description=f"Dropout risk models for {tid}",
                model_package_group_policy={"Version": "2012-10-17", "Statement": statements},
                tags=[CfnTag(key="TenantId", value=tid)],
            )

            # Approvers: attach this customer managed policy to the tenant's IAM Identity Center
            # permission set (by name). It can approve versions of this tenant's group only.
            iam.ManagedPolicy(
                self, f"Approver-{tid}",
                managed_policy_name=names.approver_policy(tid),
                statements=[
                    iam.PolicyStatement(
                        sid="ReviewVersions",
                        actions=["sagemaker:DescribeModelPackage", "sagemaker:ListModelPackages",
                                 "sagemaker:DescribeModelPackageGroup", "sagemaker:UpdateModelPackage"],
                        resources=[names.group_arn(tid), names.versions_arn(tid)],
                    ),
                    iam.PolicyStatement(
                        sid="ReadEvaluationReports",
                        actions=["s3:GetObject", "s3:ListBucket"],
                        resources=[bucket.bucket_arn, bucket.arn_for_objects("*")],
                    ),
                    iam.PolicyStatement(
                        sid="DecryptReports",
                        actions=["kms:Decrypt"],
                        resources=[key.key_arn],
                        conditions={"StringEquals": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}},
                    ),
                ],
            )

            # Approval -> GitHub repository dispatch -> deploy workflow in the tenant repository
            if stages:
                destination = github_dispatch_destination(
                    self, tenant_id=tid, repo=t.repo, secret_name=names.dispatch_secret(tid)
                )
                rule = events.Rule(
                    self, f"Approved-{tid}",
                    description=f"Approved versions of {t.model_package_group} start the deploy workflow",
                    event_pattern=events.EventPattern(
                        source=["aws.sagemaker"],
                        detail_type=["SageMaker Model Package State Change"],
                        detail={
                            "ModelPackageGroupName": [t.model_package_group],
                            "ModelApprovalStatus": ["Approved"],
                        },
                    ),
                    targets=[targets.ApiDestination(
                        destination,
                        event=events.RuleTargetInput.from_object({
                            "event_type": "model-approved",
                            "client_payload": {
                                "model_package_arn": events.EventField.from_path("$.detail.ModelPackageArn"),
                                "version": events.EventField.from_path("$.detail.ModelPackageVersion"),
                            },
                        }),
                    )],
                )
                Tags.of(rule).add("TenantId", tid)

            for c in (key, bucket):
                Tags.of(c).add("TenantId", tid)
