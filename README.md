# Multi-tenant MLOps blueprint

A blueprint for **governed, multi-tenant promotion of clinical ML workloads on AWS**. It covers three kinds of workload that study teams build and run.

| Workload | Promoted unit | Approval | Runs in UAT and prod as |
| --- | --- | --- | --- |
| Models | Model package version in the central Model Registry | Tenant approver in the registry, then release reviewer in GitHub | SageMaker endpoint (blue/green, auto scaling, Model Monitor) |
| Feature pipelines | GitHub release (tag), with its pipeline definition and code | Release reviewer in GitHub | SageMaker pipeline started by EventBridge Scheduler |
| Processing jobs | GitHub release (tag), as a one-step pipeline | Release reviewer in GitHub | SageMaker pipeline started by EventBridge Scheduler |

All three share one promotion path (GitHub Actions through OIDC roles, UAT before production, a required reviewer for production) and one isolation model. No team can build, approve, deploy, schedule or read another team's workloads.

It accompanies the article [Governed Multi-Tenant Promotion of Clinical ML Workloads on AWS](https://www.pavel.se/) and follows on from [Study-Isolated Clinical Analytics with Amazon SageMaker Studio](https://www.pavel.se/study-isolated-analytics-workbench-sagemaker-studio/).

> **Status.** Illustrative and simplified, not production-ready. The platform stacks synthesize and pass their isolation tests, and the tenant stacks synthesize, but the blueprint has not been deployed end to end. All account IDs, names and values are placeholders. Review every policy against your own security and quality requirements before use.

## The running example

Decentralized clinical trials, where wearables and the study app report wear time, sync gaps and missed questionnaires.

- **Feature pipeline.** Builds daily dropout features per participant from raw device and app events.
- **Processing job.** A weekly sensor quality report that flags participants whose devices aren't producing usable data.
- **Model.** Scores each participant's risk of leaving the study, so site coordinators can reach out early.

These support trial operations and don't diagnose or treat anyone. If your model informs clinical decisions, treat it as potential software as a medical device, which needs controls this blueprint doesn't provide.

## Architecture

Open [`docs/architecture-blog.drawio`](docs/architecture-blog.drawio) (overview) or [`docs/architecture.drawio`](docs/architecture.drawio) (every component) in [draw.io](https://app.diagrams.net/).

| Account | Owns |
| --- | --- |
| Shared services | Model Registry (one model package group per tenant), artifact bucket and KMS key per tenant, approval rules |
| Development | SageMaker Pipelines for training, per-tenant pipeline roles and working buckets |
| UAT and production | Endpoints, Model Monitor, scheduled pipelines, per-tenant deploy, CloudFormation execution, model, workload and scheduler roles |
| GitHub | One repository per tenant, Actions workflows, environments with reviewers |

The management, log archive and data lake accounts and SageMaker Studio are assumed to exist (see the article).

### How models move

1. A merge to `main` runs `build.yml`, which assumes the tenant's dev role through OIDC and starts the training pipeline.
2. The pipeline preprocesses (split by participant), computes a data quality baseline, trains, evaluates and, if AUC clears the threshold, registers the version in the shared registry as `PendingManualApproval`, with the git SHA, pipeline execution and training data as metadata.
3. A tenant approver approves the version (`UpdateModelPackage`, logged by CloudTrail).
4. An EventBridge rule for that tenant calls the GitHub API (repository dispatch `model-approved`).
5. `deploy.yml` deploys to UAT, tests contract and latency, waits for a release reviewer, deploys to production and sets up Model Monitor.

### How feature pipelines and processing jobs move

1. The team publishes a GitHub release (tag `v1.2.3`).
2. `release.yml` builds each workload's pipeline definition from the tagged code, uploads the scripts to `releases/<tag>/` in the tenant's workload bucket, and deploys the `<tenant>-workloads` stack (pipeline and schedule per workload) to UAT.
3. It smoke-runs every released pipeline once in UAT.
4. After a release reviewer approves, the same tag goes to production.

A single processing job is deployed as a one-step pipeline, so it gets the same release, schedule and audit trail as a feature pipeline.

### Drift

A drift alarm emails the team and opens a GitHub issue (`drift.yml`). Retraining is a human decision, and a retrained version goes through the same approvals.

## Repository layout

```
config/tenants.yaml            Source of truth: accounts, tenants, data locations, environments, scaling
infra/                         Platform CDK app (one stack per account)
  mlops_platform/
    config.py                  Loads the map, derives every resource name
    github.py                  OIDC provider, tenant-scoped GitHub roles, dispatch destinations
    shared_services.py         Registry groups and policies, keys, buckets, approval rules, approver policies
    development.py             Training pipeline roles, working buckets, build roles
    stage.py                   UAT and prod roles, buckets and the drift path
  tests/test_isolation.py      Synth-time isolation checks
scripts/sync_github.py         Creates GitHub environments, reviewers and variables from the map
tenant-template/               Copy into each tenant repository
  .github/workflows/           build.yml, deploy.yml, release.yml, drift.yml
  pipelines/                   Training pipeline (SDK v2) and its scripts
  endpoint/app.py              Endpoint stack (blue/green, rollback alarms, auto scaling, data capture)
  monitoring/schedule.py       Model Monitor schedule and drift alarms from the version's baseline
  workloads/                   Feature pipeline, sensor QC job, schedules, stack and smoke run
  tests/uat/                   Endpoint contract and latency tests
  deploy.sh                    Model release (cdk synth + aws cloudformation deploy --role-arn)
  deploy_workloads.sh          Workload release, same mechanism
docs/architecture.drawio
```

## Isolation, layer by layer

| Boundary | Mechanism |
| --- | --- |
| GitHub to AWS | Each role trusts `repo:<org>/<tenant repo>:environment:<tenant>-<env>` only. No stored keys. |
| Deploying | The GitHub role can only run CloudFormation on stacks named `<tenant>-*` and pass its tenant's execution role. The execution role can only create models, endpoints, pipelines and schedules named `<tenant>-*`, and only pass its tenant's model, workload and scheduler roles. |
| Scheduling | The tenant's scheduler role can only start pipelines named `<tenant>-*`. |
| Approving models | A customer managed policy per tenant (`<tenant>-model-approver`) allows `UpdateModelPackage` on that tenant's group only. Attach it to the tenant's IAM Identity Center permission set. |
| Data | One artifact bucket and KMS key per tenant in shared services, and per-tenant capture and workload buckets in each stage, readable only by that tenant's roles. |

`infra/tests/test_isolation.py` checks the first three rows and the tenant inventory on every pull request. Add a runtime negative test (a test identity for tenant A trying to approve, deploy, schedule and read tenant B's resources) to every release record.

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
npx aws-cdk@2 deploy Mlops-dev    --profile dev
npx aws-cdk@2 deploy Mlops-uat    --profile uat
npx aws-cdk@2 deploy Mlops-prod   --profile prod
npx aws-cdk@2 deploy Mlops-shared --profile shared
```

If an account already has the GitHub OIDC provider, add `--context existing_oidc_provider=true`.

### 4. Set up GitHub

```bash
export GITHUB_TOKEN=...   # administration and variables write on the tenant repositories
python scripts/sync_github.py --dry-run
python scripts/sync_github.py
```

Then copy `tenant-template/` into each tenant repository and protect `v*` tags with a repository ruleset, so only release managers can create them.

### 5. Grant the data and the approvers

- The data lake team grants each tenant's pipeline role (`<tenant>-pipeline` in dev) read access to `feature_data_uri`, and each tenant's workload role (`<tenant>-workload` in uat and prod) read access to `raw_data_uri`.
- Attach `<tenant>-model-approver` (shared services) to the tenant's IAM Identity Center permission set, and keep model authors out of it.

## Onboarding a tenant

One pull request that adds the tenant to `config/tenants.yaml`, then the deploy order above and `sync_github.py`. Promoting a tenant to production is the same pull request with `prod` added to its environments.

## Known gaps

- **Not deployed end to end.** Treat the code as a starting point and test each step in a sandbox.
- **Separation of duties.** IAM can't check that the approver isn't the author. If your quality system requires it, compare the approver in CloudTrail (models) or GitHub (releases) with the commit author in the workflow.
- **Feature Store.** The feature pipeline writes Parquet to the tenant's workload bucket. Ingesting into a per-tenant feature group is a natural next step.
- **Nightly batch scoring** is not included. It fits the workload path as a scheduled pipeline with a transform step on the approved model.
- **Image pinning.** Workloads use the SageMaker scikit-learn image pinned by framework version. For custom images, pin by digest and add an ECR repository per tenant in shared services.
- **Capture and workload buckets** use S3 managed encryption. Switch to a customer managed key per tenant if your data classification requires it.
- **Pipeline job permissions** use `Resource: "*"` for processing and training jobs, because SageMaker Pipelines generates job names that can't carry a tenant prefix. Isolation for those jobs rests on the roles they run as, and on S3 and KMS.
- **SageMaker Python SDK v2.** Version 3 changes the interfaces used in `pipelines/` and `workloads/`.

## License

[MIT](LICENSE). Views are my own and do not represent AWS.
