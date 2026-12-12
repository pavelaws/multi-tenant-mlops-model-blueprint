#!/usr/bin/env python3
"""Endpoint stack for one approved model version. Synthesized in CI, deployed with
`aws cloudformation deploy --role-arn <tenant CloudFormation execution role>`.

No CDK bootstrap: the stack has no assets, so the template is self-contained and the GitHub
role never needs the account's shared bootstrap roles.
"""
import os

from aws_cdk import App, BootstraplessSynthesizer, Duration, Stack
from aws_cdk import aws_applicationautoscaling as appscaling
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_sagemaker as sagemaker
from constructs import Construct

E = os.environ


class EndpointStack(Stack):
    def __init__(self, scope: Construct, cid: str, **kwargs) -> None:
        super().__init__(scope, cid, synthesizer=BootstraplessSynthesizer(), **kwargs)
        tid, version = E["TENANT_ID"], E["MODEL_VERSION"]
        endpoint_name = f"{tid}-dropout-risk"
        min_i, max_i = int(E.get("MIN_INSTANCES", "1")), int(E.get("MAX_INSTANCES", "4"))

        model = sagemaker.CfnModel(
            self, "Model",
            model_name=f"{tid}-dropout-v{version}",
            execution_role_arn=E["MODEL_ROLE_ARN"],
            containers=[sagemaker.CfnModel.ContainerDefinitionProperty(
                model_package_name=E["MODEL_PACKAGE_ARN"])],   # approved version in the shared registry
            enable_network_isolation=True,
        )
        config = sagemaker.CfnEndpointConfig(
            self, "Config",
            endpoint_config_name=f"{tid}-dropout-v{version}",
            production_variants=[sagemaker.CfnEndpointConfig.ProductionVariantProperty(
                variant_name="AllTraffic",
                model_name=model.attr_model_name,
                instance_type=E.get("INSTANCE_TYPE", "ml.m5.large"),
                initial_instance_count=min_i,
            )],
            data_capture_config=sagemaker.CfnEndpointConfig.DataCaptureConfigProperty(
                enable_capture=True,
                initial_sampling_percentage=100,
                destination_s3_uri=f"s3://{E['CAPTURE_BUCKET']}/datacapture",
                capture_options=[sagemaker.CfnEndpointConfig.CaptureOptionProperty(capture_mode=m)
                                 for m in ("Input", "Output")],
            ),
        )

        # Alarms that roll a blue/green update back automatically
        def alarm(name: str, metric: str, threshold: float, statistic: str) -> cw.Alarm:
            return cw.Alarm(
                self, name,
                alarm_name=f"{tid}-{name.lower()}",
                metric=cw.Metric(namespace="AWS/SageMaker", metric_name=metric, statistic=statistic,
                                 period=Duration.minutes(1),
                                 dimensions_map={"EndpointName": endpoint_name, "VariantName": "AllTraffic"}),
                threshold=threshold, evaluation_periods=3,
                comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
                treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            )

        errors = alarm("Errors5xx", "Invocation5XXErrors", 0, "Sum")
        latency = alarm("LatencyP99", "ModelLatency", 500_000, "p99")   # microseconds

        endpoint = sagemaker.CfnEndpoint(
            self, "Endpoint",
            endpoint_name=endpoint_name,
            endpoint_config_name=config.attr_endpoint_config_name,
            deployment_config=sagemaker.CfnEndpoint.DeploymentConfigProperty(
                blue_green_update_policy=sagemaker.CfnEndpoint.BlueGreenUpdatePolicyProperty(
                    traffic_routing_configuration=sagemaker.CfnEndpoint.TrafficRoutingConfigProperty(
                        type="CANARY",
                        canary_size=sagemaker.CfnEndpoint.CapacitySizeProperty(type="CAPACITY_PERCENT", value=25),
                        wait_interval_in_seconds=300,
                    ),
                    termination_wait_in_seconds=300,
                ),
                auto_rollback_configuration=sagemaker.CfnEndpoint.AutoRollbackConfigProperty(alarms=[
                    sagemaker.CfnEndpoint.AlarmProperty(alarm_name=a.alarm_name) for a in (errors, latency)
                ]),
            ),
        )

        endpoint.node.add_dependency(errors, latency)   # rollback alarms must exist first

        # L1 constructs on purpose: without a RoleARN, Application Auto Scaling uses its
        # service-linked role, so the stack creates no IAM role (the execution role can't).
        scaling = appscaling.CfnScalableTarget(
            self, "Scaling",
            service_namespace="sagemaker",
            resource_id=f"endpoint/{endpoint_name}/variant/AllTraffic",
            scalable_dimension="sagemaker:variant:DesiredInstanceCount",
            min_capacity=min_i,
            max_capacity=max_i,
        )
        scaling.node.add_dependency(endpoint)
        appscaling.CfnScalingPolicy(
            self, "InvocationsPerInstance",
            policy_name=f"{tid}-invocations-per-instance",
            policy_type="TargetTrackingScaling",
            scaling_target_id=scaling.ref,
            target_tracking_scaling_policy_configuration=appscaling.CfnScalingPolicy.TargetTrackingScalingPolicyConfigurationProperty(
                target_value=float(E.get("TARGET_INVOCATIONS_PER_INSTANCE", "200")),
                predefined_metric_specification=appscaling.CfnScalingPolicy.PredefinedMetricSpecificationProperty(
                    predefined_metric_type="SageMakerVariantInvocationsPerInstance"),
            ),
        )


app = App()
EndpointStack(app, "Endpoint")
app.synth()
