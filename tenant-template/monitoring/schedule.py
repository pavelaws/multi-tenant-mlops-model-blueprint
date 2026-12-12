"""Create or update the Model Monitor data quality schedule and the drift alarms for one endpoint.

The baseline comes from the approved model version itself (DriftCheckBaselines written by the
pipeline), so the monitor always compares traffic with the data that version was trained on.
Alarm names start with "<tenant>-drift-": the platform's EventBridge rule turns them into an
SNS email and a GitHub issue. Nothing here deploys or retrains a model.
"""
import os

import boto3
from sagemaker import image_uris

E = os.environ
TENANT, REGION = E["TENANT_ID"], E["AWS_REGION"]
ENDPOINT = f"{TENANT}-dropout-risk"
SCHEDULE = f"{TENANT}-data-quality"
# Features whose drift should page the team, as named in the baseline (CSV without header: _c0, _c1, ...)
DRIFT_FEATURES = [f for f in E.get("DRIFT_FEATURES", "_c0,_c1,_c2").split(",") if f]
DRIFT_THRESHOLD = float(E.get("DRIFT_THRESHOLD", "0.2"))

sm = boto3.client("sagemaker", region_name=REGION)
cw = boto3.client("cloudwatch", region_name=REGION)


def baselines(model_package_arn: str) -> tuple[str, str]:
    pkg = sm.describe_model_package(ModelPackageName=model_package_arn)
    quality = pkg["DriftCheckBaselines"]["ModelDataQuality"]
    return quality["Statistics"]["S3Uri"], quality["Constraints"]["S3Uri"]


def schedule_config(statistics: str, constraints: str) -> dict:
    return {
        "ScheduleConfig": {"ScheduleExpression": "cron(0 * ? * * *)"},   # hourly
        "MonitoringJobDefinition": {
            "BaselineConfig": {
                "StatisticsResource": {"S3Uri": statistics},
                "ConstraintsResource": {"S3Uri": constraints},
            },
            "MonitoringInputs": [{"EndpointInput": {
                "EndpointName": ENDPOINT,
                "LocalPath": "/opt/ml/processing/input/endpoint",
            }}],
            "MonitoringOutputConfig": {"MonitoringOutputs": [{"S3Output": {
                "S3Uri": f"s3://{E['CAPTURE_BUCKET']}/monitoring",
                "LocalPath": "/opt/ml/processing/output",
                "S3UploadMode": "EndOfJob",
            }}]},
            "MonitoringResources": {"ClusterConfig": {
                "InstanceCount": 1, "InstanceType": "ml.m5.large", "VolumeSizeInGB": 20}},
            "MonitoringAppSpecification": {"ImageUri": image_uris.retrieve("model-monitor", REGION)},
            "Environment": {"publish_cloudwatch_metrics": "Enabled"},
            "RoleArn": E["MODEL_ROLE_ARN"],
            "StoppingCondition": {"MaxRuntimeInSeconds": 3600},
        },
    }


def upsert_schedule(config: dict) -> None:
    try:
        sm.describe_monitoring_schedule(MonitoringScheduleName=SCHEDULE)
        sm.update_monitoring_schedule(MonitoringScheduleName=SCHEDULE, MonitoringScheduleConfig=config)
        print(f"Updated {SCHEDULE}")
    except sm.exceptions.ResourceNotFound:
        sm.create_monitoring_schedule(MonitoringScheduleName=SCHEDULE, MonitoringScheduleConfig=config,
                                      Tags=[{"Key": "TenantId", "Value": TENANT}])
        print(f"Created {SCHEDULE}")


def put_alarms() -> None:
    for feature in DRIFT_FEATURES:
        cw.put_metric_alarm(
            AlarmName=f"{TENANT}-drift-{feature}",
            AlarmDescription=f"Data drift on {feature} for {ENDPOINT}",
            Namespace="aws/sagemaker/Endpoints/data-metrics",
            MetricName=f"feature_baseline_drift_{feature}",
            Dimensions=[{"Name": "Endpoint", "Value": ENDPOINT},
                        {"Name": "MonitoringSchedule", "Value": SCHEDULE}],
            Statistic="Maximum", Period=3600, EvaluationPeriods=1,
            Threshold=DRIFT_THRESHOLD, ComparisonOperator="GreaterThanThreshold",
            TreatMissingData="notBreaching",
        )


if __name__ == "__main__":
    stats, cons = baselines(E["MODEL_PACKAGE_ARN"])
    upsert_schedule(schedule_config(stats, cons))
    put_alarms()
