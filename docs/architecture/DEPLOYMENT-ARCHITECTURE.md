---
project: ServiceHub
project_code: SVCHUB
document_type: ARCHITECTURE
document_id: DEPLOYMENT-ARCHITECTURE
title: ServiceHub Deployment Architecture
version: "1.1"
status: Draft
lifecycle_stage: Design
owner: George Li
maintainer: George Li
created: 2026-10-01
updated: 2026-10-17
tags:
  - servicehub
  - architecture
  - deployment
related_documents:
  - ARCHITECTURE
  - RUNBOOK
  - TEST-001
  - ADR-007
---

# ServiceHub Deployment Architecture

## Deployment Scope

[ADR-009](adr/ADR-009-rescope-oci-deployment-and-harden-platform-boundaries.md) scopes what the deployment workflows deploy:

| Scope | Compose includes | Where it runs |
|---|---|---|
| OCI deployment | `route`, `infra`, `devops`, `webapp`, `obsvce` | Oracle Cloud Infrastructure (mailsv excluded; OCI blocks port 25) |
| Local infrastructure | `aiserv` (Hermes, 9Router, llama.cpp, Open WebUI) | Local infrastructure; entrypoint for local deployment is an open follow-up |
| Relocated mail platform | `mailsv` (Stalwart and Bulwark) | Outside the OCI deployment and ADR-010 observability scope |

**Note:** The default OCI stack now includes `infrapocketid` (Pocket ID identity), `aiserv9router` (9Router AI gateway, ADR-011), and `devopscodeagent` (Claude Code over SSH). Forgejo (`devopsforgejo`) uses MariaDB (ADR-012). WordPress (`webappwpress`) is the default homepage with Keystone OIDC (ADR-012).

[ADR-010](adr/ADR-010-establish-servicehub-observability-platform.md), now Accepted, partially supersedes ADR-009's observability retirement and restores the self-hosted `obsvce` stack to OCI scope. Its Phase 1 deployment and runtime verification remain pending.

The root [docker-compose.yml](../../docker-compose.yml) include set and the `61-deploy.yml` workflow options both reflect this scope. The AI platform compose definition stays in source control so it can be started locally with `docker compose up -d`.

## Local Development or Administration Flow

The local Compose flow — prerequisites, `scripts/setup.sh`, configuration validation, and first stack start — is documented under [Local Development and Administration Flow](../operations/DEVELOPMENT.md#local-development-and-administration-flow).

## Staging Deployment

The deploy workflow accepts `environment: stag` and maps it to the `STAG_CONFIG` variable and `STAG_*` repository secrets. It SSHes to the configured target, syncs the working tree from the runner checkout, restores environment material when supplied, merges `env.example`, and deploys selected application services.

Staging TLS is described in repository documentation as self-signed when `CERTRESOLVER` is empty. The actual staging `.env`, certificate trust, DNS, and host state are secrets or runtime state and remain `Not yet verified`.

## Production Deployment

The deploy workflow accepts `environment: prod` and maps it to the `PROD_CONFIG` variable and the `PROD_*` repository secrets. It uses the same deployment logic as staging. Production-style TLS uses Let's Encrypt when `CERTRESOLVER=letsencrypt`.

The repository does not contain evidence that a production deployment, certificate issuance, or post-deploy validation succeeded.

## Runner Role

- `devopsrunner` runs Forgejo Actions jobs in host mode on the `ssh-deploy` label.
- Jobs execute inside the runner container, not in per-job containers.
- The shared runner has Git, git-crypt, OpenSSH, `sshpass`, `rsync`, Bash, jq, Rclone, and the PostgreSQL client.
- It reaches Forgejo internally for checkout when the internal server URL is used.
- All deployment, test, and backup jobs use capacity one, so long jobs queue behind one another.

## SSH Deployment Flow

1. Resolve the `${PREFIX}_CONFIG` repository variable (all non-credential settings, including the optional `server_port`, default 22) plus credential secrets, and validate required inputs.
2. Materialise an SSH key to a temporary `0600` file or use password authentication; both connect on the configured port.
3. Build the known-host file from the required `server_ssh_known_hosts` key of `${PREFIX}_CONFIG`. There is no runtime `ssh-keyscan` fallback, so a missing value fails the job before any connection.
4. Check out the selected branch in the runner with a fully qualified `actions/checkout` URL (credentials not persisted), then unlock git-crypt files. A missing or wrong `GIT_CRYPT_KEY` aborts the job before anything is synced.
5. Sync the working tree to the `deploy_path` of `${PREFIX}_CONFIG` with `rsync --delete`. Repository-only files (`.git`, `.gitignore`, `.gitattributes`, `.forgejo/`, `AGENTS.md`, `docs/`) are neither transferred nor kept; `.env`, generated admin rules, and `APPS_DATA` when it resolves inside the deploy path are protected from deletion. The target needs neither git nor git-crypt.
6. Restore `.env` only when it is missing on the target (bootstrap-only; an existing file is never overwritten).
7. Run `scripts/setup.sh` to merge new variables and regenerate the admin rules.
8. On production only, restore `acme.json` only when it is missing on the target (bootstrap-only), to `${APPS_DATA}/shared/certs/acme.json` with root ownership and mode `600`.
9. Validate the service input against a fixed allowlist (`webappwpress`, `webappconf`, `webappocis`, plus `all`), then run `docker compose up -d --build --no-deps` for it — `all` expands to the default app allowlist (`webappwpress`, `webappocis` with `webappocisinit` first), not to a service-name prefix filter (`aiserv*` and `mailsv*` are excluded; `obsvce*` is deployed manually for Phase 1). `webappconf` is an explicit optional Confluence rollback target (ADR-012) and is never part of `all`. Production deploys are additionally restricted to the `main` branch.

Services outside this allowlist are deployed manually: `infrapocketid` (foundational identity), `aiserv9router` (AI gateway, ADR-011), `devopscodeagent` (development environment).

The workflow validates SSH and rsync availability and target inputs, but it does not perform post-deployment application checks.

## Backup Transfer Flow

The `Backup` workflow runs on the existing `devopsrunner`. It validates protected target and retention inputs, creates database and full-data archives on the target, applies same-host retention, copies archives to the Home Server over an Rclone SFTP remote, copies archives to Google Drive through an Rclone Crypt remote, compares each destination file with the source, and applies target retention.

The repository contains this configuration. Image build, target connectivity, successful transfers, integrity results, retention execution, and restores are `Not yet verified`.

## TLS Differences

| Mode | Repository mechanism | Evidence |
|---|---|---|
| Staging/self-signed | Empty `CERTRESOLVER`; files referenced by `shared/traefik/advanced/certificates.yml`; git-crypt protection | Configuration confirmed; trust and renewal unverified |
| Production/Let's Encrypt | `CERTRESOLVER=letsencrypt`; ACME TLS challenge; `${APPS_DATA}/shared/certs/acme.json` | Configuration confirmed; issuance and renewal unverified |

Stalwart shares the certificate store path and has ACME-related environment settings. DNS provider, propagation, rate limits, and certificate contents are not documented.

## Environment Handling

- `env.example` is the tracked variable template.
- `.env` is ignored and must contain environment-specific secret values.
- `scripts/setup.sh` creates missing `.env`, merges new keys, and can encode or decode deployment secrets; variable renames are applied manually.
- Forgejo repository variables carry the combined `${PREFIX}_CONFIG` JSON per environment; repository secrets carry credentials and encoded environment or certificate material.
- Repository documentation records variable names only.

## Rollback Model

No explicit rollback workflow or previous-version restoration procedure exists. A workflow can deploy another branch or service, but that is not a tested rollback model. Rollback requirements are `TBD`.

## Deployment Risks

- Password fallback and private-key fallback both depend on repository secrets.
- Host verification depends entirely on the pinned `server_ssh_known_hosts` value; a stale or wrong value fails the connection instead of being re-scanned at run time (capture and out-of-band verification are documented in README).
- `rsync --delete` removes target files that are not in the working tree; `.env`, generated admin rules, and (when inside the deploy path) `APPS_DATA` are explicitly excluded.
- A missing or wrong `GIT_CRYPT_KEY` fails the deploy before sync, so encrypted certificates can no longer reach the target — but deploys cannot run at all without that secret.
- `--no-deps` prevents foundational dependency updates during application deploys but can leave incompatible foundations in place.
- Foundational services must be updated manually.
- `.env` and `acme.json` restoration is bootstrap-only: an existing file is never overwritten by its secret (no timestamp comparison).
- Passwordless sudo is required for certificate and backup operations.
- No health, route, login, database, metrics, or log verification runs after deployment.

## Items Requiring Validation

- SSH connectivity and host-key verification for both targets.
- Docker, Compose, sudo, deploy path, and `APPS_DATA` prerequisites.
- Git-crypt unlock success.
- Environment merge correctness without exposing values.
- Certificate permissions and trust.
- Compose build and dependency health.
- HTTP redirect and HTTPS routing.
- Rollback procedure and first governed release.

Use [TEST-001](../testing/TEST-001-platform-baseline-validation.md) as the baseline validation plan.
