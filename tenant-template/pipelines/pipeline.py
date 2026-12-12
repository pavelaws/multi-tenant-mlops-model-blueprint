"""SageMaker pipeline for one tenant's dropout risk model (SageMaker Python SDK v2).

Steps: preprocess -> data quality baseline -> train -> evaluate -> condition -> register.
The model is registered in the shared services Model Registry as PendingManualApproval,
with the commit, pipeline execution and training data as metadata.
"""
from __future__ import annotations

from pathlib import Path

from sagemaker import image_uris
from sagemaker.drift_check_baselines import DriftCheckBaselines
from sagemaker.estimator import Estimator
from sagemaker.inputs import TrainingInput
from sagemaker.model import Model
from sagemaker.model_metrics import MetricsSource, ModelMetrics
from sagemaker.model_monitor.dataset_format import DatasetFormat
from sagemaker.processing import ProcessingInput, ProcessingOutput, ScriptProcessor
from sagemaker.sklearn.processing import SKLearnProcessor
from sagemaker.workflow.check_job_config import CheckJobConfig
from sagemaker.workflow.condition_step import ConditionStep
from sagemaker.workflow.conditions import ConditionGreaterThanOrEqualTo
from sagemaker.workflow.execution_variables import ExecutionVariables
from sagemaker.workflow.fail_step import FailStep
from sagemaker.workflow.functions import Join, JsonGet
from sagemaker.workflow.model_step import ModelStep
from sagemaker.workflow.parameters import ParameterFloat, ParameterString
from sagemaker.workflow.pipeline import Pipeline
from sagemaker.workflow.pipeline_context import PipelineSession
from sagemaker.workflow.properties import PropertyFile
from sagemaker.workflow.quality_check_step import DataQualityCheckConfig, QualityCheckStep
from sagemaker.workflow.steps import ProcessingStep, TrainingStep

SCRIPTS = Path(__file__).parent / "scripts"
XGB_VERSION = "1.7-1"


def get_pipeline(*, tenant_id: str, region: str, role: str, work_bucket: str, artifact_bucket: str,
                 model_package_group_arn: str, feature_data_uri: str,
                 instance_type: str = "ml.m5.large") -> Pipeline:
    session = PipelineSession(default_bucket=work_bucket)
    name = f"{tenant_id}-dropout-risk"
    artifacts = f"s3://{artifact_bucket}/{name}"

    git_sha = ParameterString("GitSha", default_value="unknown")
    input_data = ParameterString("InputData", default_value=feature_data_uri)
    min_auc = ParameterFloat("MinAuc", default_value=0.75)

    # 1. Split by participant, so nobody appears in both training and test data
    preprocess = ProcessingStep(
        name="Preprocess",
        step_args=SKLearnProcessor(
            framework_version="1.2-1", role=role, instance_type=instance_type, instance_count=1,
            sagemaker_session=session, base_job_name=f"{tenant_id}-preprocess",
        ).run(
            code=str(SCRIPTS / "preprocess.py"),
            inputs=[ProcessingInput(source=input_data, destination="/opt/ml/processing/input")],
            outputs=[ProcessingOutput(output_name=n, source=f"/opt/ml/processing/{n}")
                     for n in ("train", "validation", "test", "baseline")],
        ),
    )
    out = preprocess.properties.ProcessingOutputConfig.Outputs

    # 2. Data quality baseline for Model Monitor, stored with the model version
    baseline = QualityCheckStep(
        name="DataQualityBaseline",
        quality_check_config=DataQualityCheckConfig(
            baseline_dataset=out["baseline"].S3Output.S3Uri,
            dataset_format=DatasetFormat.csv(header=False),
            output_s3_uri=Join(on="/", values=[artifacts, ExecutionVariables.PIPELINE_EXECUTION_ID, "baseline"]),
        ),
        check_job_config=CheckJobConfig(role=role, instance_type=instance_type, instance_count=1,
                                        sagemaker_session=session),
        skip_check=True,
        register_new_baseline=True,
    )

    # 3. Train with the built-in XGBoost algorithm (label in the first column, no header)
    image = image_uris.retrieve("xgboost", region=region, version=XGB_VERSION)
    xgb = Estimator(
        image_uri=image, role=role, instance_type=instance_type, instance_count=1,
        output_path=Join(on="/", values=[artifacts, ExecutionVariables.PIPELINE_EXECUTION_ID, "model"]),
        sagemaker_session=session, base_job_name=f"{tenant_id}-train",
    )
    xgb.set_hyperparameters(objective="binary:logistic", eval_metric="auc", num_round=200,
                            max_depth=5, eta=0.1, subsample=0.8, scale_pos_weight=3)
    train = TrainingStep(
        name="Train",
        step_args=xgb.fit({
            "train": TrainingInput(out["train"].S3Output.S3Uri, content_type="text/csv"),
            "validation": TrainingInput(out["validation"].S3Output.S3Uri, content_type="text/csv"),
        }),
    )

    # 4. Evaluate on held-out participants
    report = PropertyFile(name="EvaluationReport", output_name="evaluation", path="evaluation.json")
    evaluate = ProcessingStep(
        name="Evaluate",
        step_args=ScriptProcessor(
            image_uri=image, command=["python3"], role=role, instance_type=instance_type,
            instance_count=1, sagemaker_session=session, base_job_name=f"{tenant_id}-evaluate",
        ).run(
            code=str(SCRIPTS / "evaluate.py"),
            inputs=[
                ProcessingInput(source=train.properties.ModelArtifacts.S3ModelArtifacts,
                                destination="/opt/ml/processing/model"),
                ProcessingInput(source=out["test"].S3Output.S3Uri, destination="/opt/ml/processing/test"),
            ],
            outputs=[ProcessingOutput(
                output_name="evaluation", source="/opt/ml/processing/evaluation",
                destination=Join(on="/", values=[artifacts, ExecutionVariables.PIPELINE_EXECUTION_ID, "evaluation"]),
            )],
        ),
        property_files=[report],
    )

    # 5. Register as PendingManualApproval in the shared services registry (by group ARN)
    metrics = ModelMetrics(model_statistics=MetricsSource(
        s3_uri=Join(on="/", values=[
            evaluate.properties.ProcessingOutputConfig.Outputs["evaluation"].S3Output.S3Uri, "evaluation.json"]),
        content_type="application/json",
    ))
    drift_baselines = DriftCheckBaselines(
        model_data_statistics=MetricsSource(s3_uri=baseline.properties.CalculatedBaselineStatistics,
                                            content_type="application/json"),
        model_data_constraints=MetricsSource(s3_uri=baseline.properties.CalculatedBaselineConstraints,
                                             content_type="application/json"),
    )
    register = ModelStep(
        name="Register",
        step_args=Model(
            image_uri=image, model_data=train.properties.ModelArtifacts.S3ModelArtifacts,
            role=role, sagemaker_session=session,
        ).register(
            content_types=["text/csv"],
            response_types=["text/csv"],
            inference_instances=[instance_type],
            transform_instances=[instance_type],
            model_package_group_name=model_package_group_arn,
            approval_status="PendingManualApproval",
            model_metrics=metrics,
            drift_check_baselines=drift_baselines,
            customer_metadata_properties={
                "tenant": tenant_id,
                "git_sha": git_sha,
                "pipeline_execution": ExecutionVariables.PIPELINE_EXECUTION_ARN,
                "training_data": input_data,
            },
        ),
    )

    gate = ConditionStep(
        name="MeetsMinimumAuc",
        conditions=[ConditionGreaterThanOrEqualTo(
            left=JsonGet(step_name=evaluate.name, property_file=report, json_path="metrics.auc.value"),
            right=min_auc,
        )],
        if_steps=[register],
        else_steps=[FailStep(name="BelowThreshold",
                             error_message=Join(on=" ", values=["AUC below", min_auc]))],
    )

    return Pipeline(
        name=name,
        parameters=[git_sha, input_data, min_auc],
        steps=[preprocess, baseline, train, evaluate, gate],
        sagemaker_session=session,
    )
