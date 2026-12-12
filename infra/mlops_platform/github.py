"""GitHub building blocks shared by the stacks: the OIDC provider, per-tenant roles, dispatch targets."""
from __future__ import annotations

from aws_cdk import Duration, SecretValue, Stack, Tags
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from constructs import Construct

GITHUB_OIDC_HOST = "token.actions.githubusercontent.com"


def oidc_provider(scope: Construct, existing: bool) -> iam.IOpenIdConnectProvider:
    """One provider per account. Import it if another stack or team already created it."""
    if existing:
        account = Stack.of(scope).account
        return iam.OpenIdConnectProvider.from_open_id_connect_provider_arn(
            scope, "GitHubOidc", f"arn:aws:iam::{account}:oidc-provider/{GITHUB_OIDC_HOST}"
        )
    return iam.OpenIdConnectProvider(
        scope, "GitHubOidc", url=f"https://{GITHUB_OIDC_HOST}", client_ids=["sts.amazonaws.com"]
    )


def tenant_github_role(
    scope: Construct,
    provider: iam.IOpenIdConnectProvider,
    *,
    tenant_id: str,
    repo: str,
    github_environment: str,
    role_name: str,
) -> iam.Role:
    """A role that only jobs in one repository, running in one GitHub environment, can assume."""
    role = iam.Role(
        scope,
        f"Gha-{tenant_id}",
        role_name=role_name,
        max_session_duration=Duration.hours(1),
        assumed_by=iam.WebIdentityPrincipal(
            provider.open_id_connect_provider_arn,
            conditions={
                "StringEquals": {
                    f"{GITHUB_OIDC_HOST}:aud": "sts.amazonaws.com",
                    f"{GITHUB_OIDC_HOST}:sub": f"repo:{repo}:environment:{github_environment}",
                }
            },
        ),
    )
    Tags.of(role).add("TenantId", tenant_id)
    return role


def github_dispatch_destination(scope: Construct, *, tenant_id: str, repo: str, secret_name: str) -> events.ApiDestination:
    """EventBridge API destination that calls the GitHub repository dispatch API for one tenant.

    The secret must already exist in this account and hold "Bearer <token>" for a fine-grained
    token with Contents read and write on this tenant's repository only.
    """
    connection = events.Connection(
        scope,
        f"GitHubConnection-{tenant_id}",
        authorization=events.Authorization.api_key("Authorization", SecretValue.secrets_manager(secret_name)),
        header_parameters={"Accept": events.HttpParameter.from_string("application/vnd.github+json")},
    )
    return events.ApiDestination(
        scope,
        f"GitHubDispatch-{tenant_id}",
        connection=connection,
        endpoint=f"https://api.github.com/repos/{repo}/dispatches",
        http_method=events.HttpMethod.POST,
        rate_limit_per_second=1,
    )
