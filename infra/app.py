#!/usr/bin/env python3
"""One CDK app, one stack per account. Deploy order: dev, uat, prod, then shared."""
from pathlib import Path

from aws_cdk import App, Environment, Tags

from mlops_platform.config import load
from mlops_platform.development import DevelopmentStack
from mlops_platform.shared_services import SharedServicesStack
from mlops_platform.stage import StageStack

app = App()
cfg = load(Path(__file__).parent.parent / "config" / "tenants.yaml")
existing_oidc = bool(app.node.try_get_context("existing_oidc_provider"))


def env(name: str) -> Environment:
    return Environment(account=cfg.accounts[name], region=cfg.region)


DevelopmentStack(app, "Mlops-dev", cfg=cfg, env=env("dev"), existing_oidc_provider=existing_oidc)
StageStack(app, "Mlops-uat", cfg=cfg, env_name="uat", env=env("uat"), existing_oidc_provider=existing_oidc)
StageStack(app, "Mlops-prod", cfg=cfg, env_name="prod", env=env("prod"), existing_oidc_provider=existing_oidc)
SharedServicesStack(app, "Mlops-shared", cfg=cfg, env=env("shared"))

Tags.of(app).add("capability", "clinical-mlops")
app.synth()
