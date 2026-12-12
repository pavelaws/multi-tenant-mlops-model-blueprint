"""Synth-time isolation checks. Run on every pull request against config/tenants.yaml.

These catch configuration mistakes before deployment. They don't replace the runtime negative
test (a test identity for tenant A trying to reach tenant B), which belongs in the release record.
"""
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from mlops_platform.config import Names, load
from mlops_platform.development import DevelopmentStack
from mlops_platform.shared_services import SharedServicesStack
from mlops_platform.stage import StageStack

CFG = load(Path(__file__).parents[2] / "config" / "tenants.yaml")
NAMES = Names(CFG)


def _env(name):
    return Environment(account=CFG.accounts[name], region=CFG.region)


def _templates():
    app = App()
    out = {
        "dev": DevelopmentStack(app, "dev", cfg=CFG, env=_env("dev")),
        "uat": StageStack(app, "uat", cfg=CFG, env_name="uat", env=_env("uat")),
        "prod": StageStack(app, "prod", cfg=CFG, env_name="prod", env=_env("prod")),
        "shared": SharedServicesStack(app, "shared", cfg=CFG, env=_env("shared")),
    }
    return {k: Template.from_stack(v) for k, v in out.items()}


TEMPLATES = _templates()


def _roles(template):
    return template.find_resources("AWS::IAM::Role")


@pytest.mark.parametrize("env", ["dev", "uat", "prod"])
def test_each_github_role_trusts_one_repo_and_one_environment(env):
    roles = _roles(TEMPLATES[env])
    github_roles = {
        r["Properties"].get("RoleName", ""): r for r in roles.values()
        if r["Properties"].get("RoleName", "").endswith(f"-gha-{env}")
    }
    expected = {NAMES.gha_role(t.id, env): t for t in CFG.tenants_in(env)}
    assert set(github_roles) == set(expected)

    for name, role in github_roles.items():
        tenant = expected[name]
        statement = role["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
        sub = statement["Condition"]["StringEquals"]["token.actions.githubusercontent.com:sub"]
        assert sub == f"repo:{tenant.repo}:environment:{tenant.id}-{env}"


def test_tenants_not_in_prod_get_nothing_there():
    names = [r["Properties"].get("RoleName", "") for r in _roles(TEMPLATES["prod"]).values()]
    for tenant in CFG.tenants.values():
        if not tenant.in_env("prod"):
            assert not any(n.startswith(f"{tenant.id}-") for n in names)


TENANT_SCOPED_SIDS = {"TenantSageMakerResources", "TenantPipelines", "TenantSchedules", "StartOwnPipelines",
                      "SmokeRunOwnPipelines"}


@pytest.mark.parametrize("env", ["uat", "prod"])
def test_stage_roles_only_touch_their_own_tenant_resources(env):
    policies = TEMPLATES[env].find_resources("AWS::IAM::Policy")
    for tenant in CFG.tenants_in(env):
        for policy in policies.values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                if stmt.get("Sid") not in TENANT_SCOPED_SIDS:
                    continue
                resources = stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]]
                if any(f"/{tenant.id}-" in str(r) for r in resources):
                    assert all(f"/{tenant.id}-*" in str(r) for r in resources)


def test_one_model_package_group_per_tenant():
    groups = TEMPLATES["shared"].find_resources("AWS::SageMaker::ModelPackageGroup")
    names = sorted(g["Properties"]["ModelPackageGroupName"] for g in groups.values())
    assert names == sorted(t.model_package_group for t in CFG.tenants.values())
