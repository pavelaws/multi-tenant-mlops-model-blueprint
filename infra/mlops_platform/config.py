"""Load and validate config/tenants.yaml, and derive every resource name from it.

All names are deterministic, so stacks in different accounts can refer to each other's
resources without cross-stack references. The GitHub sync script uses the same names.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ENVIRONMENTS = ("dev", "uat", "prod")
STAGES = ("uat", "prod")
TENANT_ID = re.compile(r"^[a-z][a-z0-9-]{1,19}$")


@dataclass(frozen=True)
class Tenant:
    id: str
    repo: str                      # owner/name
    model_package_group: str
    feature_data_uri: str
    raw_data_uri: str
    release_reviewers: list[str]
    oncall_emails: list[str]
    instance_type: str = "ml.m5.large"
    min_instances: int = 1
    max_instances: int = 4
    environments: list[str] = field(default_factory=lambda: list(ENVIRONMENTS))

    def in_env(self, env: str) -> bool:
        return env in self.environments


@dataclass(frozen=True)
class PlatformConfig:
    region: str
    github_org: str
    accounts: dict[str, str]
    tenants: dict[str, Tenant]

    def tenants_in(self, env: str) -> list[Tenant]:
        return [t for t in self.tenants.values() if t.in_env(env)]


def load(path: str | Path) -> PlatformConfig:
    raw = yaml.safe_load(Path(path).read_text())
    org = raw["github_org"]
    accounts = {k: str(v) for k, v in raw["accounts"].items()}
    missing = {"shared", *ENVIRONMENTS} - accounts.keys()
    if missing:
        raise ValueError(f"accounts missing: {sorted(missing)}")

    tenants: dict[str, Tenant] = {}
    for tid, t in raw["tenants"].items():
        if not TENANT_ID.match(tid):
            raise ValueError(f"tenant id '{tid}' must match {TENANT_ID.pattern}")
        envs = t.get("environments", list(ENVIRONMENTS))
        if not set(envs) <= set(ENVIRONMENTS) or "dev" not in envs:
            raise ValueError(f"{tid}: environments must include dev and be within {ENVIRONMENTS}")
        if "prod" in envs and "uat" not in envs:
            raise ValueError(f"{tid}: a tenant reaches prod only through uat")
        tenants[tid] = Tenant(
            id=tid,
            repo=f"{org}/{t['repo']}",
            model_package_group=t["model_package_group"],
            feature_data_uri=t["feature_data_uri"],
            raw_data_uri=t["raw_data_uri"],
            release_reviewers=t.get("release_reviewers", []),
            oncall_emails=t.get("oncall_emails", []),
            instance_type=t.get("instance_type", "ml.m5.large"),
            min_instances=int(t.get("min_instances", 1)),
            max_instances=int(t.get("max_instances", 4)),
            environments=envs,
        )
    return PlatformConfig(region=raw["region"], github_org=org, accounts=accounts, tenants=tenants)


class Names:
    """One place for every name that crosses an account or tool boundary."""

    def __init__(self, cfg: PlatformConfig):
        self.cfg = cfg

    def _acct(self, env: str) -> str:
        return self.cfg.accounts[env]

    # roles
    @staticmethod
    def pipeline_role(tid: str) -> str:
        return f"{tid}-pipeline"

    @staticmethod
    def gha_role(tid: str, env: str) -> str:
        return f"{tid}-gha-{env}"

    @staticmethod
    def cfn_exec_role(tid: str) -> str:
        return f"{tid}-cfn-exec"

    @staticmethod
    def model_role(tid: str) -> str:
        return f"{tid}-model"

    @staticmethod
    def workload_role(tid: str) -> str:
        """Role that scheduled SageMaker pipelines (features, processing jobs) run as in uat and prod."""
        return f"{tid}-workload"

    @staticmethod
    def scheduler_role(tid: str) -> str:
        """Role EventBridge Scheduler uses to start the tenant's pipelines."""
        return f"{tid}-scheduler"

    @staticmethod
    def approver_policy(tid: str) -> str:
        return f"{tid}-model-approver"

    def role_arn(self, env: str, name: str) -> str:
        return f"arn:aws:iam::{self._acct(env)}:role/{name}"

    # storage and keys
    def artifact_bucket(self, tid: str) -> str:
        return f"{tid}-model-artifacts-{self._acct('shared')}-{self.cfg.region}"

    def dev_bucket(self, tid: str) -> str:
        return f"{tid}-mlops-dev-{self._acct('dev')}-{self.cfg.region}"

    def capture_bucket(self, tid: str, env: str) -> str:
        return f"{tid}-capture-{env}-{self._acct(env)}-{self.cfg.region}"

    def workload_bucket(self, tid: str, env: str) -> str:
        return f"{tid}-workload-{env}-{self._acct(env)}-{self.cfg.region}"

    @staticmethod
    def key_alias(tid: str) -> str:
        return f"alias/{tid}-model-artifacts"

    # SageMaker and GitHub
    def group_arn(self, tid: str) -> str:
        group = self.cfg.tenants[tid].model_package_group
        return f"arn:aws:sagemaker:{self.cfg.region}:{self._acct('shared')}:model-package-group/{group}"

    def versions_arn(self, tid: str) -> str:
        group = self.cfg.tenants[tid].model_package_group
        return f"arn:aws:sagemaker:{self.cfg.region}:{self._acct('shared')}:model-package/{group}/*"

    @staticmethod
    def github_environment(tid: str, env: str) -> str:
        return f"{tid}-{env}"

    @staticmethod
    def dispatch_secret(tid: str) -> str:
        return f"github/{tid}-dispatch"
