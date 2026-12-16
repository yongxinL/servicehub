# Forgejo — ServiceHub

> Self-hosted Git service: repositories, issues, pull requests and built-in CI/CD via Forgejo Actions.

## Overview

[Forgejo](https://forgejo.org/) is a community fork of Gitea and the source-control host for the stack. It is defined by the `devopsforgejo` service in [`compose/devops.yml`](../../../compose/devops.yml) and built from [`shared/forgejo/server/Dockerfile`](../../../shared/forgejo/server/Dockerfile) (`FROM codeberg.org/forgejo/forgejo:${IMAGE_TAG}`).

Forgejo Actions provides the stack's CI/CD — including the deployment of ServiceHub itself (see [Forgejo Actions runner](#forgejo-actions-runner) and the [deployment guide](../runbooks/DEPLOYMENT.md)).

## Service details

| Detail | Value |
|---|---|
| Service name | `devopsforgejo` |
| Compose file | `compose/devops.yml` |
| URL | `https://${SOURCECODE_DOMAIN}` |
| Internal port | 3000 (published through Traefik) |
| Database | MariaDB (`${SOURCECODE_DBNAME}`) |
| Data persistence | `${APPS_DATA}/devops/forgejo/data` (mounted at `/data`) |
| Image tag | `SOURCECODE_TAG` (default `16`) |
| Volume ownership | `1000:1000` (normally by `devopsforgejoinit`) |
| Health check | `curl -fsS http://localhost:3000/api/healthz` every 30 s (20 s startup delay) |
| Depends on | `inframariadb` (healthy) |

## Configuration

Set in `.env` (see [`env.example`](../../../env.example)):

| Variable | Description |
|---|---|
| `SOURCECODE_DOMAIN` | Forgejo hostname (e.g. `git.example.com`) |
| `SOURCECODE_DBNAME` | MariaDB database name (must be in `MARIADB_DATABASES`) |
| `SOURCECODE_TAG` | Forgejo image tag passed to the Dockerfile as `IMAGE_TAG` |
| `DB_ADMIN_USER` / `DB_ADMIN_PASSWORD` | Shared MariaDB credentials |
| `MARIADB_HOST` / `MARIADB_PORT` | MariaDB connection target (`inframariadb:3306`) |
| `EMAIL_HOST` / `EMAIL_PORT` | Outbound SMTP endpoint |
| `EMAIL_USER` / `EMAIL_PASS` / `EMAIL_FROM` | Outbound SMTP credentials and sender |
| `APPS_DATA` | Host path for the `/data` bind mount |
| `TIME_ZONE` | Container timezone |

Container settings applied by the compose file:

| Setting | Value | Purpose |
|---|---|---|
| `FORGEJO__server__DOMAIN` | `${SOURCECODE_DOMAIN}` | Hostname Forgejo reports in generated URLs |
| `FORGEJO__server__ROOT_URL` | `https://${SOURCECODE_DOMAIN}/` | Correct clone URLs, webhooks and OAuth redirects |
| `FORGEJO__server__DISABLE_SSH` | `true` | The SSH port is not published; only HTTPS clones are advertised |
| `FORGEJO__database__DB_TYPE` | `mysql` | MariaDB backend |
| `FORGEJO__database__HOST` | `${MARIADB_HOST}:${MARIADB_PORT}` | MariaDB connection target |
| `FORGEJO__database__SSL_MODE` | `disable` | TLS off; the database is reached over the internal `subnet` network only |
| `FORGEJO__openid__ENABLE_OPENID_SIGNIN` / `SIGNUP` | `false` | Local accounts only |
| `FORGEJO__actions__ENABLED` | `true` | Enable the Forgejo Actions CI/CD unit |
| `FORGEJO__mailer__ENABLED` / `SMTP_ADDR` / `SMTP_PORT` | `true` / `${EMAIL_HOST}` / `${EMAIL_PORT}` | Outbound SMTP |
| `FORGEJO__mailer__PROTOCOL` / `FROM` / `USER` / `PASSWD` | `smtps` / `${EMAIL_FROM}` / `${EMAIL_USER}` / `${EMAIL_PASS}` | SMTP transport and sender |

> Forgejo environment variables use the `FORGEJO__<section>__<key>` form (for example `FORGEJO__actions__ENABLED` maps to `[actions] ENABLED` in `app.ini`).

The mailer uses `smtps` for the preferred implicit-TLS submission port `465`. If switching to port `587`, change `FORGEJO__mailer__PROTOCOL` to `smtp+starttls` in `compose/devops.yml`.

On OCI, [OCI Email Delivery](../../../README.md#oci-email-delivery) can supply the shared `EMAIL_*` settings directly for notification email. Its `587` submission endpoint uses STARTTLS, so set `EMAIL_PORT="587"` and `FORGEJO__mailer__PROTOCOL=smtp+starttls`.

### Database credential exposure (accepted residual risk)

Forgejo receives the shared MariaDB account through Docker environment variables. This is accepted for the current small, operator-controlled deployment. Docker/host administrators can inspect these values, and compromise of Forgejo may expose a database account with broader privileges than the Forgejo database alone. The account privilege scope must therefore be treated as an **accepted risk, not as least-privilege isolation**.

The MariaDB init script grants `DB_ADMIN_USER` full rights on every database listed in `MARIADB_DATABASES`, so a Forgejo compromise may reach databases beyond `${SOURCECODE_DBNAME}`.

The real credential values live only in the Git-ignored runtime `.env`. They must never appear in tracked Compose files, `env.example`, Dockerfiles, scripts, documentation, build arguments, image labels, health-check output, or logs.

### Backup

The Forgejo database is a **logical** backup concern, separate from the repository filesystem:

- The SQL database `${SOURCECODE_DBNAME}` is dumped as part of the MariaDB logical backup (see [BACKUP-RESTORE](../runbooks/BACKUP-RESTORE.md)).
- Repositories, LFS objects, attachments and packages live under `${APPS_DATA}/devops/forgejo/data` and are covered by the full `${APPS_DATA}` filesystem archive — not by the SQL dump.
- Restoring Forgejo requires both: the MariaDB logical dump **and** the repository filesystem. See [BACKUP-RESTORE](../runbooks/BACKUP-RESTORE.md) for the restore validation steps.

## Forgejo Actions runner

All Forgejo Actions workflows are executed by `devopsrunner`, built from [`shared/forgejo/actions/Dockerfile`](../../../shared/forgejo/actions/Dockerfile). The existing image also contains the PostgreSQL client and Rclone required by the backup workflow.

| Detail | Value |
|---|---|
| Service name | `devopsrunner` |
| Compose file | `compose/devops.yml` |
| Runner config | [`actions/config.yml`](../../../shared/forgejo/actions/config.yml) (read-only at `/etc/forgejo-runner/config.yml`) |
| Registration data | `${APPS_DATA}/devops/forgejo/runner` |
| Registration | Runner writes `.runner` on first boot from `SOURCECODE_RUNNER_SECRET`; the same secret must be registered on the Forgejo side (see [Setup](#setup-first-boot)) |
| Labels | `ssh-deploy:host` — deployment and backup workflows declare `runs-on: ssh-deploy` |
| Image tag | `SOURCECODE_RUNNER_TAG` (default `13`) |
| Health check | `pidof forgejo-runner` + `.runner` non-empty every 30 s (30 s startup delay) |
| Depends on | `devopsforgejoinit` (completed), `devopsforgejo` (healthy) |

Runner-specific variables (`.env` / [`env.example`](../../../env.example)):

| Variable | Description |
|---|---|
| `SOURCECODE_RUNNER_SECRET` | Shared runner secret (`openssl rand -hex 20`); auto-generated by `scripts/setup.sh`. Register it once on the Forgejo side and the runner uses it to create its `.runner` file |
| `SOURCECODE_RUNNER_TAG` | Forgejo runner image tag passed to the Dockerfile as `IMAGE_TAG` |

**DEV runtime validation (2026-10-20).** The runner is Runtime verified as deployed and
registered: Forgejo Runner v13.2.0, registered as `devopsrunner` against the internal
`http://devopsforgejo:3000`, advertising labels `["ssh-deploy:host"]`, declared
successfully, and polling the `nexora/servicehub` repository. Restart count is 0 and the
health check (`pidof forgejo-runner` plus a non-empty `.runner`) reports healthy.

Label compatibility is confirmed rather than assumed: both `61-deploy.yml` and
`71-backup.yml` declare `runs-on: ssh-deploy`, and `ssh-deploy` is the label the runner
advertises. The `:host` suffix selects host-mode execution and is not part of the
`runs-on` match.

Security boundaries were reviewed and left unchanged. The runner is not privileged, adds
no capabilities, mounts no Docker socket, uses no host PID, IPC, or network namespace, and
publishes no ports. Its mounts are limited to read-only runner config, the runner data
directory, the host-mode workspace, and the `/data` volume. Because it shares the `subnet`
network it can reach other ServiceHub services by name, which is inherent to host-mode
execution.

Monitoring: `servicehub-runner-warning` uses
`max(time() - container_last_seen{container_label_com_docker_compose_service="devopsrunner"})`.
The Compose service label is used deliberately rather than the container name, so the
rule survives container renames. The alert evaluates Normal. Container CPU, memory,
start-time and OOM series for the runner are all present in VictoriaMetrics, and runner
logs reach VictoriaLogs.

End-to-end workflow execution remains Runtime verification pending: dispatching a job
requires a Forgejo API or administrative credential that the DEV environment does not
have, and both existing workflows deploy to remote hosts over SSH rather than being
DEV-safe.

> Re-registering: delete `${APPS_DATA}/devops/forgejo/runner/.runner` (or the whole directory), re-run the Forgejo-side registration command if the secret changed, and restart `devopsrunner`.
>
> Host mode means workflow jobs run in the runner container and reach Forgejo over the internal URL (`http://devopsforgejo:3000`), so `actions/checkout` needs no public TLS; deploy targets receive the working tree over rsync from the runner checkout and never clone the repository themselves (see [deployment guide](../runbooks/DEPLOYMENT.md)).

## Data & persistence

| Container path | Host path | Purpose |
|---|---|---|
| `/data` (devopsforgejo) | `${APPS_DATA}/devops/forgejo/data` | Repositories, `app.ini`, avatars, attachments, LFS |
| `/var/lib/forgejo-runner` (devopsrunner) | `${APPS_DATA}/devops/forgejo/runner` | Runner registration (`.runner`) |

`devopsforgejoinit` runs as root and normalises ownership to UID/GID `1000` on every boot, so the directories can be created empty beforehand.

## Backup Workflow Runtime

The [`Backup`](../../../.forgejo/workflows/71-backup.yml) workflow runs on the existing `ssh-deploy` label. Its image includes `rclone`, `rsync`, `postgresql-client`, `bash`, `jq`, `git-crypt`, OpenSSH, and `sshpass`, so archive creation, transfers, integrity checks, and retention share the same host-mode runner as deployment workflows; the PostgreSQL dumps themselves run inside the remote `infrapgsql` container, so the runner does not need `psql` on its own PATH.

Because the runner has capacity one, long backup and deployment jobs queue behind each other. Retention and target paths are non-sensitive and live in the `STAG_CONFIG` / `PROD_CONFIG` repository **variables**; credentials and encoded key material live in the `GIT_CRYPT_KEY`, `STAG_*`, `PROD_*`, and `BACKUP_*` repository **secrets**. Both are documented by name in [backup and restore](../runbooks/BACKUP-RESTORE.md) and the [root README](../../../README.md#required-actions-secrets-and-variables).

## Setup (first boot)

1. Start Forgejo and its dependencies:

    ```bash
    docker compose up -d devopsforgejo
    ```

2. Open `https://${SOURCECODE_DOMAIN}` and complete the initial configuration, creating the first (admin) account.
3. Register the runner secret on the Forgejo side (idempotent — safe to re-run). Use the `SOURCECODE_RUNNER_SECRET` value from `.env`:

    ```bash
    docker compose exec --user 1000:1000 devopsforgejo forgejo forgejo-cli actions register \
        --name devopsrunner --secret <SOURCECODE_RUNNER_SECRET value from .env>
    ```

    > `--user 1000:1000` is required: Forgejo refuses to run as root (`Forgejo is not supposed to be run as root`), and `docker compose exec` defaults to UID 0.

    > Add `--scope <owner>/<repo>` to restrict the runner to a single repository; without it the runner is available instance-wide.

    Alternatively, register through the Forgejo UI — no shell on the Forgejo container needed:

    1. **Site Administration → Actions → Runners → Create new runner** (or the repo's **Settings → Actions → Runners** for a per-repo runner). Enter **Name** `devopsrunner` and click **Create runner**. Forgejo shows a **UUID** and **Token**.
    2. Paste them into [`shared/forgejo/actions/config.yml`](../../../shared/forgejo/actions/config.yml) under `server.connections.forgejo`:

        ```yaml
        server:
            connections:
                forgejo:
                    url: https://${SOURCECODE_DOMAIN}/
                    uuid: <UUID from UI>
                    token: <Token from UI>
        ```

    3. Start the runner — it reads the credentials from `config.yml` and writes `.runner` on first boot:

        ```bash
        docker compose up -d devopsrunner
        ```

    > The UI flow uses different credentials than the `--secret` flow above, so the entrypoint's `create-runner-file --secret` step in [`actions/entrypoint.sh`](../../../shared/forgejo/actions/entrypoint.sh) needs to be skipped (the runner daemon will pick up the UI credentials from `config.yml` and write `.runner` itself). Pick **one** flow — the two produce different `.runner` files.

4. Start the runner:

    ```bash
    docker compose up -d devopsrunner
    ```

5. Verify the runner appears in **Site Administration → Actions → Runners** (or repo **Settings → Actions → Runners**) and that the repo's **Settings → Units → Actions** checkbox is ticked.
6. Add workflow files under `.forgejo/workflows/` — see [`61-deploy.yml`](../../../.forgejo/workflows/61-deploy.yml) (deploy) and [`71-backup.yml`](../../../.forgejo/workflows/71-backup.yml) (backup).

## Operations

```bash
# Start / restart
docker compose up -d devopsforgejo devopsrunner

# Rebuild after a Dockerfile change
docker compose up -d --build devopsforgejo devopsrunner

# Follow logs
docker compose logs -f devopsforgejo
docker compose logs -f devopsrunner
```

## Security hardening

- **Edge protection** — the router carries `secure-chain` (rate limit + security headers); compose sets `FORGEJO__service__DISABLE_REGISTRATION=true`, so accounts are created by admins only. See [Traefik — Security middlewares](traefik.md#security-middlewares).
- **Delegate sign-in to Pocket ID (interim) or Keystone OIDC (long-term, ADR-012)** — configure an OAuth2/OIDC source (Site Administration → Identity & Access → OAuth2) pointing at the Pocket ID issuer (`https://${IDENTITY_DOMAIN}`); MFA policies configured in Pocket ID (passkeys) then apply to Forgejo logins. Keep one local admin as break-glass with 2FA enabled (Authentication → Security → 2FA). The long-term target is Keystone OIDC on WordPress per ADR-012.
- **Runner secret scope** — `SOURCECODE_RUNNER_SECRET` is only valid for runner registration; rotate it from Site Administration → Actions → Runners if it leaks.

### Reset (destructive)

```bash
docker compose down devopsforgejo devopsrunner
rm -rf ${APPS_DATA}/devops/forgejo/data/* ${APPS_DATA}/devops/forgejo/runner/*
docker compose up -d devopsforgejo devopsrunner
```

> This deletes every repository, the Forgejo `app.ini` and the runner registration. The PostgreSQL database should be dropped/recreated as well.

## Files

| Path | Purpose |
|---|---|
| [`server/Dockerfile`](../../../shared/forgejo/server/Dockerfile) | Forgejo image build (`FROM codeberg.org/forgejo/forgejo:${IMAGE_TAG}`) |
| [`actions/Dockerfile`](../../../shared/forgejo/actions/Dockerfile) | Forgejo runner image build (`FROM code.forgejo.org/forgejo/runner:${IMAGE_TAG}`) |
| [`actions/entrypoint.sh`](../../../shared/forgejo/actions/entrypoint.sh) | Runner entrypoint: creates `.runner` from `SOURCECODE_RUNNER_SECRET`, then starts the daemon |
| [`actions/config.yml`](../../../shared/forgejo/actions/config.yml) | Runner configuration, bind-mounted read-only by `compose/devops.yml` |

## See also

- [Deployment guide](../runbooks/DEPLOYMENT.md) — deploy workflow and secrets
- [Backup and restore](../runbooks/BACKUP-RESTORE.md) — shared-runner backup scope, targets, and recovery
- [MariaDB](mariadb.md) — database backend (ADR-012)
- [Root README — Architecture](../../../README.md#architecture-overview)
