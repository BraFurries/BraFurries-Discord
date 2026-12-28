# Coddy operations

## Bot status endpoint

You can expose a small HTTP status API for external services or monitoring tools. When enabled, it serves JSON with runtime and Discord metrics.

Set these environment variables in your `.env` file:

```env
BOT_STATUS_API_PORT=8088
BOT_STATUS_API_HOST=0.0.0.0
BOT_STATUS_API_TOKEN=your-shared-secret
BOT_API_BASE_URL=http://127.0.0.1:18080
```

`BOT_STATUS_API_TOKEN` também autentica a consulta interna do Coddy à API para
os agregados de identidade do `/perfil`. `BOT_API_BASE_URL` aponta para a API
BraFurries e usa `http://127.0.0.1:18080` por padrão.

The API exposes:

- `GET /status` returns the current payload with bot, Discord, and runtime metrics.
- `GET /health` returns the same payload with `200` when the bot is ready and `503` otherwise.

If you set `BOT_STATUS_API_TOKEN`, send `Authorization: Bearer <token>` in the request.

Typical payload fields include bot name, readiness, connected state, guild count, cached user count, command count, cogs loaded, latency, uptime, start time, Python version, discord.py version, and process id.

## Community synchronization

Coddy uses the same internal API configuration documented above to synchronize Community lifecycle and membership state. The API must be deployed with the matching Community lifecycle contract before this runtime version.

- guild join/remove/update events update integration state through the API;
- member join/remove/update events update Community membership through the API;
- Portaria approval changes are sent as explicit approval observations;
- startup and periodic reconciliation use a complete Discord member snapshot;
- manual sync requests from the platform are consumed from the API-owned queue.

A partial Discord member view is never submitted as complete and therefore cannot mark other members absent.

## Schema ownership and deployment

**BraFurries-Database** is the single source of reviewed SQL schema changes for the shared MariaDB database. The Coddy runtime must not manage schema migrations, and a Coddy deploy **does not run SQL migrations**. The old `scripts/run_migrations.py` and `migrations/` tree have been retired; the historical `schema_migrations` table, if present, must not be dropped automatically.

The official Database repository stores versioned migrations under `flyway/sql/versioned/`. Flyway baseline/operational adoption in production is a **separate rollout**; do not infer that an existing database has a Flyway schema history. Apply schema changes only through the separately approved Database rollout process, with validated preconditions, and **before** deploying Coddy code that depends on them.

### Production deployment

[`Deploy em Produção`](../.github/workflows/prod-deploy.yaml) supports **manual deployment** via `workflow_dispatch` on the protected `main` branch and **opt-in automatic deployment** on `push` to `main`.

To enable automatic deployment, create the repository Actions variable `CODDY_AUTO_DEPLOY_ENABLED` with the exact value `true` (Settings → Secrets and variables → Actions → Variables). With the variable absent or different from `true`, pushes to `main` do **not** build or deploy production; manual dispatch continues to work. Setting it to `false` pauses future automatic deploys without changing the workflow. **Merging this workflow alone does not enable automatic deployment.**

For an enabled push, the production workflow runs a pinned Gitleaks history scan, executes the Python tests, builds and publishes an immutable GHCR image, and deploys via the restricted `coddy-production` runner group and the `Produção` environment. It validates liveness and readiness and refuses to deploy a stale commit if `main` has advanced in the meantime. Pull request events never access the production runner or production secrets. The separate `PR Validation` workflow continues to check PRs and pushes.

**Database and cross-repo ordering:** before merging Coddy changes that depend on a new schema or API contract, ensure the corresponding reviewed Database migration and compatible API version are already deployed. There is **no automatic schema readiness check** in this workflow, and the container rollback cannot revert migrations. If rollout ordering cannot be guaranteed, set `CODDY_AUTO_DEPLOY_ENABLED=false`, deploy the dependencies first and use manual dispatch for the coordinated release. Do not treat a passing CI as proof of production schema compatibility.

The host-side deploy wrapper must remain configured **without PM2 or the retired migration runner**. It may stage/promote the configured environment and roll back the previous Docker image if readiness fails; never run historical migration SQL from this repository as part of deployment.

If startup reports a missing column or table, inspect the actual schema and coordinate a reviewed Database migration. Do not patch the shared production schema through Coddy.
