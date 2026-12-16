---
project: ServiceHub
project_code: SVCHUB
document_type: ARCHITECTURE
document_id: ARCHITECTURE
title: ServiceHub Architecture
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
  - docker
related_documents:
  - SYSTEM-CONTEXT
  - COMPONENT-CATALOGUE
  - DATA-FLOW
  - DEPLOYMENT-ARCHITECTURE
  - ADR-INDEX
  - ADR-006
  - ADR-007
---

# ServiceHub Architecture

## Architecture Overview

ServiceHub is a Docker Compose project named `servicehub`. The root file includes six domain Compose files for routing, databases, identity, developer services, web applications, and observability. The AI platform remains on local infrastructure and the mail platform is excluded from OCI under ADR-009. All included services join the `subnet` bridge network; `webappconf` additionally has its non-private egress dropped by a host firewall rule ([ADR-009 §5](adr/ADR-009-rescope-oci-deployment-and-harden-platform-boundaries.md)).

```mermaid
flowchart LR
    Users[Users and administrators] --> Internet
    Internet --> Traefik[routetraefik]
    Traefik --> PocketID[Pocket ID]
    Traefik --> Forgejo[Forgejo]
    Traefik --> WordPress[WordPress + Keystone OIDC]
    Traefik --> Cloud[webappocis (oCIS)]
    Traefik --> Grafana[Grafana]
    Traefik --> NineRouter[9Router AI Gateway]
    Traefik --> CodeAgent[devopscodeagent]
    Forgejo --> MariaDB[(MariaDB)]
    PocketID --> SQLite[(SQLite)]
    WordPress --> MariaDB
    PocketID -.->|OIDC| Cloud
    Cloud --> CloudData[(Local filesystem)]
    Runner[Forgejo Actions runner] --> SSH[Staging or production SSH]
    Runner --> SourceSSH[Backup source SSH]
    Runner --> Home[Home Server via Rclone SFTP]
    Runner --> Drive[Google Drive via Rclone Crypt]
    Collector[Alloy] --> Metrics[(VictoriaMetrics)]
    Collector --> Logs[(VictoriaLogs)]
    Metrics --> Grafana
    Logs --> Grafana
```

This diagram is an architectural summary, not a complete dependency graph. Exact conditions and persistence are in the [component catalogue](COMPONENT-CATALOGUE.md).

## Architecture Principles

- Keep implementation and documentation in the same repository.
- Use explicit Compose domains and stable service names.
- Use one HTTP ingress for routed web services.
- Keep databases off the public ingress.
- Prefer explicit persistence paths under `APPS_DATA`.
- Separate default services from optional add-ons.
- Prefer local AI processing for privacy-sensitive requests while retaining a configured cloud route.
- Treat privileged access, dynamic ports, and host mounts as reviewable risks.
- Record decisions in ADRs and significant alternatives in RFCs.

## Major Subsystems

| Subsystem | Compose domain | Principal services |
|---|---|---|
| Routing and TLS | `compose/route.yml` | `routetraefik` |
| Relational data | `compose/infra.yml` | `infrapgsql`, `inframariadb` |
| Identity | `compose/infra.yml` | `infrapocketid` |
| Developer services | `compose/devops.yml` | `devopsforgejo`, `devopsrunner`, `devopsforgejoinit`, `devopscodeagent` |
| Web applications | `compose/webapp.yml` | `webappwpress`, `webappocis`, `webappocisinit` |
| AI Gateway (ADR-011) | `compose/aiserv.yml` | `aiserv9router` |
| Observability (OCI — partially restored by ADR-010) | `compose/obsvce.yml` | `obsvcealloy`, `obsvcevm`, `obsvcevlogs`, `obsvcegrafana`, `obsvcegrafanainit` |

## Security Boundaries

- **External ingress:** Traefik publishes 80 and 443 and is the designed web boundary.
- **Docker network:** Included services communicate through `servicehub_subnet`; databases publish no host ports. Container egress is restricted by host firewall rules in the Docker `DOCKER-USER` chain — a per-service policy from [`scripts/egress-policies.conf`](../../scripts/egress-policies.conf) (seeded at setup to `${APPS_DATA}/shared/gateway/egress-policies.conf`, which is the copy actually applied) by [scripts/firewall.sh](../../scripts/firewall.sh) (WordPress is `internet`; Confluence optional rollback is `restricted` to private destinations), plus a global block of Atlassian CIDRs ([ADR-009 §5](adr/ADR-009-rescope-oci-deployment-and-harden-platform-boundaries.md)) — not by network separation.
- **Identity boundary:** Grafana uses built-in authentication + Traefik `TRUSTED_IP` allowlist (defence in depth); oCIS uses an OIDC authorization-code flow (targeting Pocket ID for Authentik migration, Keystone OIDC long-term per ADR-012). Pocket ID is application-authenticated (passkey). Other integrations vary and are not all configured in Compose.
- **Privileged boundary:** Traefik and Alloy have Docker socket access; Alloy is privileged and mounts host filesystem paths.
- **Administrative endpoint boundary:** the Traefik dashboard and mail admin paths accept only trusted IP ranges plus HTTP basic auth; the Traefik dashboard uses basic authentication and an IP allowlist. Grafana login is rate-limited at Traefik; WordPress login and the Keystone OIDC token endpoint carry path-specific rate limits (see [Traefik security middlewares](../operations/services/traefik.md#security-middlewares)).

**Client-IP and admin allowlist separation.** ServiceHub topology is **Internet -> Traefik** with no upstream HTTP proxy/LB. Traefik uses the **direct remote address** as the client IP; no `forwardedHeaders.trustedIPs` is configured and no `X-Forwarded-For` header is honoured. `TRUSTED_IP` gates **only** the Grafana and Traefik-dashboard admin allowlists — it is not a trusted-proxy list. See [SECURITY-REFRESH](../operations/runbooks/SECURITY-REFRESH.md).

## Observability Architecture

Grafana Alloy collects host metrics, container metrics, Traefik metrics, Alloy metrics, and Docker container logs for the OCI-hosted scope. It remote-writes metrics to VictoriaMetrics and pushes logs to VictoriaLogs. Grafana provisions both data sources and repository dashboards. 9Router, `aiserv`, Stalwart, Bulwark, and other relocated mail-platform telemetry are outside ADR-010.

Grafana alerting is enabled with `render_only_panels=true`. No notification channel, severity model, ownership list, or alert test evidence is present in the repository.

## Deployment Architecture

The root Compose project deploys the OCI scope (`route`, `infra`, `devops`, `webapp`, `obsvce`); `mailsv` is excluded (OCI blocks port 25). The AI platform runs on local infrastructure. ADR-010 partially supersedes ADR-009's observability retirement and restores the self-hosted `obsvce` stack to OCI scope.

Forgejo Actions deployment workflows run on the host-mode `ssh-deploy` runner. Deployment SSHes to a staging or production target, updates a Git checkout, restores git-crypt and environment material when configured, and rebuilds application services with `--no-deps`. Foundational services are excluded from CI deployment.

The backup workflow runs on the existing `devopsrunner` with the `ssh-deploy` label. It SSHes to the target to create PostgreSQL dumps and a periodic `APPS_DATA` archive, then copies archives to the Home Server over an Rclone SFTP remote and to Google Drive through an Rclone Crypt remote under [ADR-007](adr/ADR-007-adopt-dual-target-backup-and-recovery.md). Repository configuration is present; image build, transfers, integrity checks, retention, and restores are not runtime-validated.

See [deployment architecture](DEPLOYMENT-ARCHITECTURE.md) for details and validation gaps.

## Persistence Architecture

The default stack uses host bind mounts rather than named Docker volumes:

- Relational data: `${APPS_DATA}/infra/postgresql` and `${APPS_DATA}/infra/mariadb`
- Identity: `${APPS_DATA}/infra/pocketid/...` (Pocket ID SQLite; Authentik data at `${APPS_DATA}/infra/authentik/...` preserved for rollback)
- Repositories and runner state: `${APPS_DATA}/devops/forgejo/data`, `.../runner`, and `.../workspace`
- Web applications: `${APPS_DATA}/webapp/wordpress`
- Cloud drive: `${APPS_DATA}/webapp/ocis/config` and `${APPS_DATA}/webapp/ocis/data`
- AI gateway: `${APPS_DATA}/shared/9router` (9Router SQLite)
- Code agent home: `${APPS_DATA}/devops/codeagent`
- Observability: `${APPS_DATA}/obsvce/victoriametrics`, `.../victorialogs`, and `.../grafana`
- Certificates: `${APPS_DATA}/shared/certs`
- Egress policy (host firewall state, not a mount): `${APPS_DATA}/shared/gateway/egress-policies.conf`

Configuration files under `shared/` are mostly read-only mounts. Off-host durability and restore capability are not yet verified.

## Known Constraints

- Compose `include` requires Compose 2.20+.
- Remote deployment requires SSH credentials, repository secrets, and passwordless sudo.
- Forgejo is not deployed by CI because doing so would disrupt the runner.
- Traefik's Docker provider requires Docker socket access.
- Local inference is resource intensive and has a longer health-check start period.
- Several APIs publish host ports without a documented host firewall rule.
- Optional FastCRW is not included by the root Compose file.
- Pocket ID (passkey-based) and 9Router (native login) have no built-in break-glass account; operator must configure before relying on them.

## Open Architecture Concerns

- Runtime validation of routes, TLS, identity, health, AI routing, telemetry, and backups.
- Runtime validation of the configured ADR-007 transfers and retention, plus execution of the restore procedure, RPO, and RTO evidence.
- Alert notification, ownership, and testing.
- High-privileged container and host mount review.
- Authentik application coverage and break-glass account controls.
- Direct port exposure and network policy.
- The optional WordPress router does not declare `secure-chain` in its tracked Compose file.
- Rollback model and first governed release.
- Runtime validation of the configured family file-cloud service and its recovery path.

Related records: [system context](SYSTEM-CONTEXT.md), [data flow](DATA-FLOW.md), [ADR register](adr/README.md), and [baseline test plan](../testing/TEST-001-platform-baseline-validation.md).
