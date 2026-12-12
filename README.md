# Clinical MLOps model promotion

A blueprint for **governed, multi-tenant model promotion for clinical ML on AWS**. Study teams build models in a development account, a named person approves each version in a central Model Registry, and GitHub Actions promotes the approved version through UAT to production. No team can build, approve, deploy or read another team's models.

It accompanies the article [Governed Multi-Tenant Model Promotion for Clinical ML on AWS](https://www.pavel.se/) and follows on from [Study-Isolated Clinical Analytics with Amazon SageMaker Studio](https://www.pavel.se/study-isolated-analytics-workbench-sagemaker-studio/).

> **Status.** Illustrative and simplified, not production-ready. The platform stacks synthesize and pass their isolation tests, but the blueprint has not been deployed end to end. All account IDs, names and values are placeholders. Review every policy against your own security and quality requirements before use.

## The running example

A **participant dropout risk** model for decentralized clinical trials. Wearables and the study app report wear time, sync gaps and missed questionnaires, and the model scores each participant's risk of leaving the study so site coordinators can reach out early. It supports trial operations and does not diagnose or treat anyone. If your model informs clinical decisions, treat it as potential software as a medical device, which needs controls this blueprint doesn't provide.

## Architecture

Open [`docs/architecture.drawio`](docs/architecture.drawio) in [draw.io](https://app.diagrams.net/).

| Account | Owns |
| --- | --- |
| Shared services | Model Registry (one model package group per tenant), artifact bucket and KMS key per tenant, approval rules |
| Development | SageMaker Pipelines, per-tenant pipeline roles and working buckets |
| UAT and production | Endpoints, Model Monitor, per-tenant deploy, CloudFormation execution and model roles |
| GitHub | One model repository per tenant, Actions workflows, environments with reviewers |

The management, log archive and data lake accounts and SageMaker Studio are assumed to exist (see the article).

### How a model moves

1. A data scientist merges code into the tenant repository. `build.yml` assumes the tenant's dev role through OIDC and starts the SageMaker pipeline.
2. The pipeline preprocesses (split by participant), computes a data quality baseline, trains, evaluates and, if AUC clears the threshold, registers the version in the shared registry as `PendingManualApproval`. The version carries the git SHA, pipeline execution and training data as metadata.
3. A tenant approver approves the version (`UpdateModelPackage`, logged by CloudTrail).
4. An EventBridge rule for that tenant's group calls the GitHub API (repository dispatch `model-approved`) through an API destination.
5. `deploy.yml` deploys to UAT, runs contract and latency tests, waits for a required reviewer on `<tenant>-prod`, then deploys to production and sets up Model Monitor.
6. A drift alarm emails the team and opens a GitHub issue (`drift.yml`). Retraining is a human decision, and a retrained version goes through the same approvals.

## Repository layout

```
config/tenants.yaml            Source of truth: accounts, tenants, environments, scaling
infra/                         Platform CDK app (one stack per account)
  app.py
  mlops_platform/
    config.py                  Loads the map, derives every resource name
    github.py                  OIDC provider, tenant-scoped GitHub roles, dispatch destinations
    shared_services.py         Registry groups and policies, keys, buckets, approval rules, approver policies
    development.py             Pipeline roles, working buckets, build roles
    stage.py                   UAT and prod: deploy, CloudFormation execution and model roles, drift path
  tests/test_isolation.py      Synth-time isolation checks
scripts/sync_github.py         Creates GitHub environments, reviewers and variables from the map
tenant-template/               Copy into each tenant repository
  .github/workflows/           build.yml, deploy.yml, drift.yml
  pipelines/                   SageMaker pipeline (SDK v2) and processing scripts
  endpoint/app.py              Endpoint stack (blue/green, rollback alarms, auto scaling, data capture)
  monitoring/schedule.py       Model Monitor schedule and drift alarms from the version's baseline
  tests/uat/                   Contract and latency tests
  deploy.sh                    cdk synth + aws cloudformation deploy --role-arn
docs/architecture.drawio
```

## Isolation, layer by layer

| Boundary | Mechanism |
| --- | --- |
| GitHub to AWS | Each role trusts `repo:<org>/<tenant repo>:environment:<tenant>-<env>` only. No stored keys. |
| Deploying | The GitHub role can only run CloudFormation on stacks named `<tenant>-*` and pass its tenant's execution role. The execution role can only create SageMaker resources named `<tenant>-*`. |
| Approving | A customer managed policy per tenant (`<tenant>-model-approver`) allows `UpdateModelPackage` on that tenant's group only. Attach it to the tenant's IAM Identity Center permission set. |
| Model artifacts | One bucket and one KMS key per tenant, readable only by that tenant's roles. |
| Registry | The group policy lets the tenant's dev pipeline role register and the UAT and prod accounts read. Identity policies in those accounts pick the tenant. |

`infra/tests/test_isolation.py` checks the first two rows and the tenant inventory on every pull request. Add a runtime negative test (a test identity for tenant A trying to approve, deploy and read tenant B's resources) to every release record.

## Getting started

### Prerequisites

- Four AWS accounts (shared services, dev, uat, prod) in one AWS Organization, with CDK bootstrapped in each
- Python 3.12, Node.js 22, AWS CLI v2
- A GitHub organization. **Required reviewers on environments in private repositories need GitHub Enterprise Cloud.** On Free, Pro and Team they only work in public repositories, so plan the production gate before the first tenant goes live.

### 1. Describe your tenants

Edit `config/tenants.yaml`. Tenant IDs are stable keys (`study-a`), never display names, because every resource name derives from them.

### 2. Create the dispatch secrets

In the shared services account and in each stage account a tenant reaches, create a secret named `github/<tenant>-dispatch` whose value is `Bearer <token>`, for a fine-grained token with **Contents read and write** on that tenant's repository only.

### 3. Deploy the platform

Order matters. The shared services key, bucket and registry policies name roles in the other accounts, and IAM rejects principals that don't exist yet.

```bash
cd infra
pip install -r requirements.txt
pytest -q tests
npx aws-cdk@2 deploy Mlops-dev   --profile dev
npx aws-cdk@2 deploy Mlops-uat   --profile uat
npx aws-cdk@2 deploy Mlops-prod  --profile prod
npx aws-cdk@2 deploy Mlops-shared --profile shared
```

If an account already has the GitHub OIDC provider, add `--context existing_oidc_provider=true`.

### 4. Set up GitHub

```bash
export GITHUB_TOKEN=...   # administration and variables write on the tenant repositories
python scripts/sync_github.py --dry-run
python scripts/sync_github.py
```

Then copy `tenant-template/` into each tenant repository. The workflows read everything else from the environment variables the script set.

### 5. Grant the data and the approvers

- The data lake team grants each tenant's pipeline role (`<tenant>-pipeline` in dev) read access to `feature_data_uri`.
- Attach `<tenant>-model-approver` (shared services) to the tenant's IAM Identity Center permission set, and keep model authors out of it.

## Onboarding a tenant

One pull request that adds the tenant to `config/tenants.yaml`, then the deploy order above and `sync_github.py`. Promoting a tenant to production is the same pull request with `prod` added to its environments.

## Known gaps

- **Not deployed end to end.** Treat the code as a starting point and test each step in a sandbox.
- **Separation of duties.** IAM can't check that the approver isn't the commit author. If your quality system requires it, compare the approver in CloudTrail with the commit author in the deploy workflow.
- **Nightly batch scoring** (EventBridge Scheduler and batch transform per tenant) is described in the article but not included.
- **Custom images.** The pipeline uses the built-in XGBoost container. For custom images, add an ECR repository per tenant in shared services with a repository policy for that tenant's model roles.
- **Capture buckets** use S3 managed encryption. Switch to a customer managed key per tenant if your data classification requires it.
- **Pipeline job permissions** in dev use `Resource: "*"`, because SageMaker Pipelines generates job names that can't carry a tenant prefix. Data isolation in dev rests on S3 and KMS.
- **SageMaker Python SDK v2.** Version 3 changes the model-building interfaces used in `pipelines/`.

## License

[MIT](LICENSE). Views are my own and do not represent AWS.
