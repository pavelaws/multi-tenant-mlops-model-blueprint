#!/usr/bin/env python3
"""Create each tenant's GitHub environments and variables from config/tenants.yaml.

CDK doesn't manage GitHub, so this script keeps GitHub in step with the AWS stacks. Run it in
the same pull request (or pipeline) that changes the tenants map. Idempotent.

Needs GITHUB_TOKEN with administration and variables write access on the tenant repositories,
and read access to the organization's teams.

    python scripts/sync_github.py            # apply
    python scripts/sync_github.py --dry-run  # print what would change
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "infra"))
from mlops_platform.config import Names, load  # noqa: E402

API = "https://api.github.com"


def call(method: str, path: str, body: dict | None = None, dry_run: bool = False) -> dict | None:
    if dry_run and method != "GET":
        print(f"  {method} {path} {json.dumps(body) if body else ''}")
        return None
    req = urllib.request.Request(
        f"{API}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET":
            return None
        raise SystemExit(f"{method} {path} failed: {e.code} {e.read().decode()}")


def set_variable(scope: str, name: str, value: str, dry_run: bool) -> None:
    """scope is /repos/{repo} or /repos/{repo}/environments/{env}"""
    if call("GET", f"{scope}/variables/{name}") is None:
        call("POST", f"{scope}/variables", {"name": name, "value": value}, dry_run)
    else:
        call("PATCH", f"{scope}/variables/{name}", {"name": name, "value": value}, dry_run)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    cfg = load(Path(__file__).parents[1] / "config" / "tenants.yaml")
    names = Names(cfg)

    for tid, t in cfg.tenants.items():
        repo = f"/repos/{t.repo}"
        print(f"{tid} -> {t.repo}")
        set_variable(repo, "TENANT_ID", tid, args.dry_run)   # read before a job enters its environment

        for env in t.environments:
            gh_env = names.github_environment(tid, env)
            body: dict = {"deployment_branch_policy": {"protected_branches": True, "custom_branch_policies": False}}
            if env == "prod":
                reviewers = []
                for slug in t.release_reviewers:
                    team = call("GET", f"/orgs/{cfg.github_org}/teams/{slug}")
                    if team is None:
                        raise SystemExit(f"team {slug} not found in {cfg.github_org}")
                    reviewers.append({"type": "Team", "id": team["id"]})
                # Required reviewers on private repositories need GitHub Enterprise Cloud
                body.update({"reviewers": reviewers, "prevent_self_review": True})
            call("PUT", f"{repo}/environments/{gh_env}", body, args.dry_run)

            scope = f"{repo}/environments/{gh_env}"
            variables = {
                "AWS_REGION": cfg.region,
                "AWS_ROLE_ARN": names.role_arn(env, names.gha_role(tid, env)),
                "ARTIFACT_BUCKET": names.artifact_bucket(tid),
                "MODEL_PACKAGE_GROUP_ARN": names.group_arn(tid),
            }
            if env == "dev":
                variables |= {
                    "PIPELINE_ROLE_ARN": names.role_arn("dev", names.pipeline_role(tid)),
                    "DEV_BUCKET": names.dev_bucket(tid),
                    "FEATURE_DATA_URI": t.feature_data_uri,
                }
            else:
                variables |= {
                    "CFN_EXEC_ROLE_ARN": names.role_arn(env, names.cfn_exec_role(tid)),
                    "MODEL_ROLE_ARN": names.role_arn(env, names.model_role(tid)),
                    "CAPTURE_BUCKET": names.capture_bucket(tid, env),
                    "WORKLOAD_ROLE_ARN": names.role_arn(env, names.workload_role(tid)),
                    "SCHEDULER_ROLE_ARN": names.role_arn(env, names.scheduler_role(tid)),
                    "WORKLOAD_BUCKET": names.workload_bucket(tid, env),
                    "RAW_DATA_URI": t.raw_data_uri,
                    "INSTANCE_TYPE": t.instance_type,
                    "MIN_INSTANCES": str(t.min_instances),
                    "MAX_INSTANCES": str(t.max_instances),
                }
            for name, value in variables.items():
                set_variable(scope, name, value, args.dry_run)
            print(f"  environment {gh_env}: {len(variables)} variables")


if __name__ == "__main__":
    main()
