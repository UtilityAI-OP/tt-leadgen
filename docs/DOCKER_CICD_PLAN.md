# tt-leadgen — Docker CI/CD plan

Plan to containerise tt-leadgen and ship it to AWS ECS Fargate through the
existing Tractor Tuesday CI/CD conventions. Reference implementations that
this plan mirrors:

- Build + push: `tt-odoo/.github/workflows/docker-publish.yml`
- Infrastructure (IaC): `tt-aws-cdk` (Python CDK) — `PlatformStack`,
  `ComputeStack`, `OdooPocStack`, `cdk-deploy.yml`

QA / Hetzner is explicitly **out of scope** for this plan.

---

## 1. Decisions (locked)

| Topic | Decision |
|---|---|
| Registry | Amazon ECR, new repo `tt-leadgen` |
| Runtime | ECS Fargate: **dashboard service** (`:8000`) + **cron scanner** (`--scan`) |
| Dashboard exposure | AWS **ALB with SSL/TLS termination**: HTTPS:443 (ACM cert) → HTTP:8000 to the container; HTTP:80 redirects to HTTPS |
| State | EFS mounted at `/app/data`; keep the existing JSON+FileLock store; `desired_count=1` |
| IaC / deploy owner | `tt-aws-cdk` — the ECS service, EFS, ECR repo and image promotion all live in CDK |
| AWS auth from GitHub | OIDC role `tt-github-deploy` (no static keys) |
| Account / region | `730335286764` / `us-east-1` |
| Secrets | AWS Secrets Manager under `tt/leadgen/*`, injected into the task definition |

---

## 2. Current state (facts that shape the design)

- **App**: FastAPI + Uvicorn dashboard on port 8000 (`python main.py --dashboard`)
  plus a batch scanner (`python main.py --scan`). Entry point `main.py`.
- **Python**: 3.10+ required by dependencies (`requirements.txt`); pinned versions.
- **State is local files**, not a database: `store.py` writes `data/listings.json`,
  `data/alerts.json`, user records, guarded by a **cross-process `FileLock`**
  (`filelock_compat.py`). Base dir resolved in `paths.py` → `DATA_DIR = BASE_DIR/data`.
  - Consequence: the dashboard and the scanner **share one data directory** and
    must not run as independent writers on separate disks. On Fargate this means
    **one shared EFS volume** and a **single dashboard task**. Horizontal scaling
    would require migrating the store to a database — out of scope here.
- **Secrets**: `.env` (loaded via `python-dotenv`) with Bright Data, Odoo,
  Telegram, OpenAI keys. Full list in `.env.example`.
- **No Dockerfile, no `.github/`, no ECS presence today.**

### What already exists in tt-aws-cdk (reused, not rebuilt)

- `PlatformStack` owns every ECR repo **and** the single OIDC deploy role
  `tt-github-deploy`. App repos assume this role to push images and touch ECS.
  A repo only gets access once it is added to that role's `subs` list and granted
  `grant_pull_push` on its ECR repo.
- `cdk-deploy.yml` auto-applies infra on push to `main` via role `tt-cdk-github`
  (`vars.AWS_CDK_DEPLOY_ROLE_ARN`).
- OIDC provider already seeded: `arn:aws:iam::730335286764:oidc-provider/token.actions.githubusercontent.com`.
- Pattern precedents to copy: `OdooPocStack` (Fargate service, EFS, ALB, cert) and
  the odoo db-backup scheduled ECS RunTask (EventBridge → `run-task` override).

---

## 3. Target architecture

```
 git tag vX.Y.Z (tt-leadgen)
        │
        ▼
 docker-publish.yml  ──OIDC(tt-github-deploy)──►  ECR: tt-leadgen:vX.Y.Z + :latest
        │
        ▼   (bump leadgenImageTag in tt-aws-cdk/cdk.json, push to main)
 cdk-deploy.yml  ──OIDC(tt-cdk-github)──►  cdk deploy tt-leadgen
        │
        ├─► ALB  HTTPS:443 (ACM cert, TLS terminated here)  ──HTTP:8000──►
        │     └─► ECS Service "tt-leadgen"  (Fargate, desired=1)
        │            └─ mounts EFS  →  /app/data   (listings.json, alerts.json, users)
        │
        └─► EventBridge cron  ──►  ecs run-task  command=["python","main.py","--scan"]
                 └─ same task def + same EFS mount
```

---

## 4. Layer 1 — changes in the `tt-leadgen` repo

### 4.1 `docker/Dockerfile`

- Base `python:3.11-slim`.
- Install build essentials only if a wheel needs compiling (likely none — pure
  Python deps); otherwise plain `pip install -r requirements.txt`.
- Copy application code; create `/app/data` as the mount target.
- `EXPOSE 8000`.
- Default `CMD ["python", "main.py", "--dashboard"]`. The scanner reuses the
  same image with a command override, so no second Dockerfile.
- Run as a non-root user that owns `/app/data` (EFS access point will map uid/gid).

### 4.2 `.dockerignore`

Exclude `.venv/`, `data/`, `.env`, `tests/`, `docs/`, `.git/`, `__pycache__/`.

### 4.3 `.github/workflows/docker-publish.yml`

Mirror `tt-odoo/docker-publish.yml`, with OIDC instead of static keys:

```yaml
name: Build and Push Docker Image

on:
  push:
    tags: ['*']

permissions:
  id-token: write
  contents: read

env:
  AWS_REGION: us-east-1
  ECR_REPOSITORY: tt-leadgen

jobs:
  build-and-push:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Configure AWS credentials (OIDC)
        uses: aws-actions/configure-aws-credentials@v4
        with:
          role-to-assume: arn:aws:iam::730335286764:role/tt-github-deploy
          aws-region: ${{ env.AWS_REGION }}

      - name: Login to Amazon ECR
        id: login-ecr
        uses: aws-actions/amazon-ecr-login@v2

      - uses: docker/setup-buildx-action@v3

      - name: Build, tag, and push image to Amazon ECR
        uses: docker/build-push-action@v6
        with:
          context: .
          file: docker/Dockerfile
          push: true
          provenance: false
          tags: |
            ${{ steps.login-ecr.outputs.registry }}/${{ env.ECR_REPOSITORY }}:${{ github.ref_name }}
            ${{ steps.login-ecr.outputs.registry }}/${{ env.ECR_REPOSITORY }}:latest
          cache-from: type=gha
          cache-to: type=gha,mode=max
```

Note: tt-leadgen has **no submodules**, so the submodule-init dance from tt-odoo
is dropped.

---

## 5. Layer 2 — changes in `tt-aws-cdk`

> **Codify the bootstrap done by hand.** To get Layer 1 green, three changes were
> applied to the live account with the CLI (ECR repo `tt-leadgen`, the OIDC `sub`
> added to the `tt-github-deploy` trust policy, and an inline `tt-leadgen-ecr`
> push/pull policy on that role). CDK is the source of truth and the next
> `cdk deploy` **overwrites the role**, dropping those manual edits. §5.1 must land
> in `platform_stack.py` before that happens, or image push breaks again.

### 5.1 `platform_stack.py`

1. Add the ECR repo (same lifecycle rule — keep 15 images):
   ```python
   self.leadgen_repo = ecr.Repository(
       self, "LeadgenRepo",
       repository_name=f"{config.prefix}-leadgen",
       image_scan_on_push=True,
       removal_policy=RemovalPolicy.RETAIN,
       lifecycle_rules=lifecycle,
   )
   ```
2. Register `tt-leadgen` so the OIDC role trusts the repo and can push:
   - add a `github_leadgen_repo` field to `config.py` + `cdk.json` context;
   - append the repo's `sub` to the role's `subs` list in
     `_build_github_deploy_role`, and `self.leadgen_repo.grant_pull_push(role)`.

   **OIDC subject gotcha — the sub is *not* `repo:{owner}/{repo}:*`.** tt-leadgen
   lives in the **`UtilityAI-OP`** org (not `TractorTuesday`), which has GitHub's
   **ID-based / immutable subject claim** enabled. The token's `sub` is:
   ```
   repo:UtilityAI-OP@288873769/tt-leadgen@1319671830:ref:refs/tags/v26.8.0
   ```
   i.e. `org@<orgId>/repo@<repoId>` — not the plain `org/repo`. The trust `sub`
   pattern must therefore be:
   ```
   repo:UtilityAI-OP@288873769/tt-leadgen@1319671830:*
   ```
   The IDs are immutable, so hardcoding them is safe. The existing TractorTuesday
   repos in this role use the plain `repo:{owner}/{repo}:*` form because that org
   does not have the ID-based claim enabled — do not "normalise" them to match.
   - Extend the role's ECS/CloudFormation resource scopes to include the new
     `tt-leadgen` service + `tt-leadgen` stack **only if** image promotion is done
     from the app repo. Under the locked decision (CDK owns promotion) this is not
     required — the CDK role already has the ECS permissions.

### 5.2 New `tt_cdk/leadgen_stack.py`

Model on `OdooPocStack`. Contents:

- **EFS** file system + access point (POSIX uid/gid matching the Dockerfile user),
  mounted into the task at `/app/data`. `RemovalPolicy.RETAIN`.
- **Task definition** (Fargate): one container from
  `tt-leadgen:{leadgenImageTag}`, port 8000, the EFS volume, log group,
  `secrets=` pulled from Secrets Manager (see §7).
- **ALB + SSL termination**: an Application Load Balancer terminates TLS.
  - HTTPS:443 listener with the ACM certificate `leadgenCertArn`; TLS is
    terminated at the ALB and traffic is forwarded to the container over plain
    **HTTP:8000** (uvicorn stays HTTP-only — no certs inside the container).
  - HTTP:80 listener redirects to HTTPS:443.
  - Modern TLS security policy (e.g. `ELBSecurityPolicy-TLS13-1-2-2021-06`).
  - Target group health check hits a lightweight dashboard path over HTTP:8000
    (candidate `/login`; confirm it returns 200 without auth — see §10).
- **Service** `tt-leadgen`, `desired_count = leadgenCount` (default 1), registered
  behind the ALB target group.
  - Single writer: keep `desired_count=1` and deployment `maxHealthyPercent=100`,
    `minHealthyPercent=0` so a redeploy never runs two writers against the same
    EFS store at once. (Brief downtime on deploy is acceptable for an internal
    tool; revisit only if the store is migrated off files.)
- **Scheduled scanner**: EventBridge rule (`leadgenScanCron`) → `ecs run-task`
  using the same task definition with
  `containerOverrides.command = ["python","main.py","--scan"]`, same subnets/SG,
  same EFS mount. Mirrors the odoo db-backup scheduled task.

### 5.3 `app.py`

Instantiate the stack behind a context flag (matches the `enableOdoo*` pattern):

```python
if app.node.try_get_context("enableLeadgen"):
    from tt_cdk.leadgen_stack import LeadgenStack
    leadgen = LeadgenStack(app, config.stack_name("leadgen"), config=config, env=env)
    cdk.Tags.of(leadgen).add("project", "tractor-tuesday")
    cdk.Tags.of(leadgen).add("managed-by", "aws-cdk")
```

### 5.4 `cdk.json` context

Add: `enableLeadgen: true`, `githubLeadgenRepo: "tt-leadgen"`, `leadgenCount: 1`,
`leadgenImageTag: "<tag>"`, `leadgenCertArn: "<acm-arn>"`,
`leadgenScanCron: "cron(0 6 * * ? *)"` (align with existing scraper cadence).

---

## 6. Layer 3 — deploy / image promotion

Owner: `tt-aws-cdk` (locked).

1. `git tag vX.Y.Z` on tt-leadgen → `docker-publish.yml` pushes
   `tt-leadgen:vX.Y.Z` (+ `:latest`) to ECR.
2. Bump `leadgenImageTag` to `vX.Y.Z` in `tt-aws-cdk/cdk.json`, push to `main`.
3. `cdk-deploy.yml` runs `cdk deploy` → registers a new task-def revision with the
   new image and performs the ECS rolling update.

Optional later enhancement (not in this plan): a promote step in tt-leadgen that
runs `aws ecs update-service` directly after the image push, for one-click ship.
Deferred because the locked decision keeps promotion in CDK.

---

## 7. Secrets

Create one Secrets Manager entry per credential under `tt/leadgen/` (values set by
hand / CLI — never in CDK, per the repo's IAM guardrail), or a single JSON secret
`tt/leadgen/env` with all keys. Keys, from `.env.example`:

`BRIGHT_DATA_API_KEY`, `BRIGHT_DATA_DATASET_ID`, `ODOO_URL`, `ODOO_DB`,
`ODOO_USERNAME`, `ODOO_API_KEY`, `ODOO_STAGE_ID`, `ODOO_USER_ID`, `ODOO_TEAM_ID`,
`ODOO_SOURCE_ID`, `ODOO_MEDIUM_ID`, `ODOO_CAMPAIGN_ID`, `ODOO_TAG_IDS`,
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `OPENAI_API_KEY`, plus the non-secret
tunables (`BUYERS_PREMIUM_RATE`, `BUYERS_PREMIUM_CAP`, `OPENAI_MODEL`,
`OPENAI_TIMEOUT`, `HTTP_TIMEOUT`) which can be plain task-def environment vars.

The task def injects these as container env, so the app keeps reading them via
`os.environ` / `python-dotenv` unchanged (no `.env` file baked into the image).

---

## 8. GitHub / AWS setup checklist

**Layer 1 — done (merged to `main`, image build + ECR push verified):**

- [x] `tt-leadgen`: `docker/Dockerfile`, `.dockerignore`,
      `.github/workflows/docker-publish.yml`.
- [x] Health-check path confirmed: `/health` (unauthenticated 200, `dashboard.py`).
- [x] First image built and pushed to ECR (`tt-leadgen:v26.8.0` + `:latest`).

**Applied by hand during bootstrap — must be codified in `tt-aws-cdk` (§5):**

- [x] ECR repo `tt-leadgen` created (`aws ecr create-repository`).
- [x] OIDC `sub` `repo:UtilityAI-OP@288873769/tt-leadgen@1319671830:*` added to the
      `tt-github-deploy` trust policy (ID-based claim — see §5.1).
- [x] Inline `tt-leadgen-ecr` push/pull policy attached to the role.
- [ ] **Codify all three in `platform_stack.py` before the next `cdk deploy`**,
      which otherwise overwrites the role and drops them.

**Layer 2 — remaining:**

- [ ] `tt-aws-cdk`: add `leadgen_stack.py`, wire into `app.py`, set `cdk.json` context.
- [ ] Create Secrets Manager entries under `tt/leadgen/*`.
- [ ] Provision / choose the ACM cert for the dashboard hostname (`leadgenCertArn`).
- [ ] First release: set `leadgenImageTag` → merge tt-aws-cdk → confirm the service
      is healthy and the scan cron fires.

---

## 9. Out of scope / deferred

- QA deploy to Hetzner VM — parked. (Note: `tt-aws-cdk` already has an `odoo-qa`
  stack as the AWS-side QA analog; a Hetzner path is not pursued here.)
- Migrating the JSON+FileLock store to a database for horizontal scaling.
- Auto-promotion of the image from the app repo.

---

## 10. Open items to confirm during implementation

- Whether the scanner needs network egress restrictions differing from the
  dashboard SG (Bright Data / Odoo / OpenAI / Telegram outbound).
- ALB exposure: public with IP allowlist (as odoo uses `odooAllowIps`) vs internal
  only. Pick based on who needs the dashboard.
