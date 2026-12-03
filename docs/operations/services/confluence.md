# Confluence — ServiceHub

> **Optional rollback/alternative homepage** (ADR-012). Confluence is no longer the default ServiceHub homepage; WordPress (`webappwpress`) is. Confluence is preserved as an explicitly optional, stopped-by-default Compose fragment for rollback.

## Overview

[Confluence](https://www.atlassian.com/software/confluence) runs as a custom Data Center image and serves `WORKSPACE_DOMAIN` plus the apex `${DOMAIN_NAME}`. It is defined by the `webappconf` service in [`shared/confluence/compose.yml`](../../../shared/confluence/compose.yml) (an include-only Compose fragment, not included by the default `docker-compose.yml`) and built from [`shared/confluence/Dockerfile`](../../../shared/confluence/Dockerfile) (`FROM atlassian/confluence:${IMAGE_TAG}`).

Confluence is backed by [PostgreSQL](postgresql.md). It is **not** part of the default `docker compose up` stack. To enable it as the homepage, see "Switching to Confluence" below.

## Service details

| Detail | Value |
|---|---|
| Service name | `webappconf` |
| Compose file | `shared/confluence/compose.yml` (optional include-only fragment; ADR-012) |
| Default state | **Stopped / not deployed** (enabled via `HOMEPAGE_INCLUDE=shared/confluence/compose.yml`) |
| URL | `https://${WORKSPACE_DOMAIN}` and `https://${DOMAIN_NAME}` (apex) |
| Internal port | 8090 (Tomcat; TLS terminated by Traefik) |
| Database | PostgreSQL (`${WORKSPACE_DBNAME}`) |
| Data persistence | `${APPS_DATA}/webapp/confluence` (mounted at `/var/atlassian/application-data/confluence`) |
| Image tag | `WORKSPACE_TAG` (default `10.2`) |
| JVM memory | `JVM_MINIMUM_MEMORY=1024m` / `JVM_MAXIMUM_MEMORY=3072m` |
| Middleware | `webappconf-compress` (Traefik gzip compression) |
| Image extras | Java agent (`com.custom.confluence.mcp.connector`) plus SAML SSO, Draw.io, Table Filter, Questions and Aura (formatting) plugins |

## Switching to Confluence (homepage rollback)

Confluence and WordPress both claim `${WORKSPACE_DOMAIN}` and the apex `${DOMAIN_NAME}` through Traefik — **only one may run at a time**.

The homepage is selected by the `HOMEPAGE_INCLUDE` variable (interpolated in [`docker-compose.yml`](../../../docker-compose.yml)); no tracked file is ever edited on a host.

**Rollback to Confluence** (add the variable to the runtime `.env` or pass it inline):

```bash
HOMEPAGE_INCLUDE=shared/confluence/compose.yml docker compose up -d --build webappconf
```

**Roll forward to WordPress** (remove the variable from `.env`, or unset it):

```bash
sed -i '' '/^HOMEPAGE_INCLUDE=/d' .env   # macOS; use sed -i on Linux
docker compose up -d --build webappwpress
```

Confluence data (`${APPS_DATA}/webapp/confluence` and PostgreSQL `${WORKSPACE_DBNAME}`) is preserved across both directions. Never run `docker compose down -v`.

## Configuration

Set in `.env` (see [`env.example`](../../../env.example)):

| Variable | Description |
|---|---|
| `WORKSPACE_DOMAIN` | Homepage hostname (default `www.${DOMAIN_NAME}`) |
| `WORKSPACE_DBNAME` | PostgreSQL database name (must be in `POSTGRES_DATABASES`) |
| `WORKSPACE_TAG` | Confluence image tag passed to the Dockerfile as `IMAGE_TAG` |
| `WEBAPP_CONF_PLUGINS` | Variable-length `plugin-file=url` Marketplace download entries, one per line |
| `DB_ADMIN_USER` / `DB_ADMIN_PASSWORD` | Shared PostgreSQL credentials |
| `POSTGRES_HOST` / `POSTGRES_PORT` | PostgreSQL connection target (`infrapgsql:5432`) |
| `APPS_DATA` | Host path for the data bind mount |
| `TIME_ZONE` | Container timezone |

Container settings applied by the compose file:

| Setting | Value | Purpose |
|---|---|---|
| `ATL_PROXY_NAME` | `${WORKSPACE_DOMAIN}` | Public proxy hostname |
| `ATL_PROXY_PORT` | `443` | Public proxy port |
| `ATL_TOMCAT_SCHEME` | `https` | External scheme seen by Confluence |
| `ATL_DB_TYPE` / `ATL_JDBC_URL` | `postgresql` / `jdbc:postgresql://.../${WORKSPACE_DBNAME}` | Database backend |
| `ATL_JDBC_USER` / `ATL_JDBC_PASSWORD` | `${DB_ADMIN_USER}` / `${DB_ADMIN_PASSWORD}` | Database credentials |

## Data & persistence

| Container path | Host path | Purpose |
|---|---|---|
| `/var/atlassian/application-data/confluence` | `${APPS_DATA}/webapp/confluence` | Confluence home, attachments, indexes and configuration |

## Setup (first boot)

1. Start Confluence (with Traefik and PostgreSQL healthy):

    ```bash
    docker compose up -d webappconf
    ```

2. Open `https://${WORKSPACE_DOMAIN}` and complete the setup wizard, pointing it at the
   PostgreSQL database and credentials configured above.
3. Apply the bundled license/plugin activation. The Java agent and plugins are baked
   into the image; activation details are intentionally not stored in this repository.

## Operations

```bash
# Start / restart
docker compose up -d webappconf

# Rebuild after a Dockerfile, plugin, or plugin URL change
docker compose up -d --build webappconf

# Follow logs
docker compose logs -f webappconf
```

## Security hardening

- **Edge protection** — the router carries `secure-chain` (rate limit + security headers, before the compression middleware). See [Traefik — Security middlewares](traefik.md#security-middlewares).
- **Admin console** — restrict the admin UI to trusted networks (Confluence Administration → General Configuration → **Security and Permissions** → admin session / network restrictions) and never leave anonymous access on a public space (Space Settings → Permissions → check *Anonymous* is off).
- **Delegate accounts to Authentik** — set up a SAML/OIDC user directory pointing at `infraauth` (Administration → User Management → User Directories) so passwords and MFA live in Authentik; keep one local `confluence-admin` as break-glass.

## Outbound egress policy

[ADR-009 §5](../../architecture/adr/ADR-009-rescope-oci-deployment-and-harden-platform-boundaries.md) treats Confluence as independent of Atlassian-hosted services. Confluence stays on the single `subnet` network; its egress is restricted on the host by the `restricted` policy entry in [`scripts/egress-policies.conf`](../../../scripts/egress-policies.conf), enforced in the Docker `DOCKER-USER` chain by [`scripts/firewall.sh`](../../../scripts/firewall.sh).

| Destination | Treatment |
|---|---|
| `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16` (PostgreSQL, Authentik, Stalwart SMTP, Traefik, Docker DNS, the host) | Allowed |
| The host's own public IP — hairpin back into Traefik when public names (`login.<domain>`, …) resolve to it; auto-detected by `firewall.sh apply` (`EGRESS_SELF_IP=<ipv4>` overrides) | Allowed |
| Everything else: Atlassian Marketplace, Atlassian Cloud Services, migration services, application tunnels, general internet, link-local/metadata (`169.254.0.0/16`) | Logged (`egress-restricted: ` prefix) then dropped |

DNS resolution is unaffected (the Docker resolver sits on a private address), so external names may still resolve; the connection is what gets dropped.

Install, persistent operation (`watch`), verification, the command reference, the time-boxed exception procedure, and the global block apply to every container: see [Container egress controls](../EGRESS-CONTROLS.md).

### Observing blocked destinations

```bash
docker compose logs -f webappconf 2>&1 | grep -Ei 'marketplace|atlassian\.com|unknown host|name resolution|connect timed out|no route to host'
```

Kernel-level drop logs come from the `LOG` rules: `sudo dmesg -w | grep -E 'egress-restricted: |egress-blocked: '`, rate-limited to 20 lines per minute.

## Files

| Path | Purpose |
|---|---|
| [`Dockerfile`](../../../shared/confluence/Dockerfile) | Image build (`FROM atlassian/confluence:${IMAGE_TAG}`) + plugin/agent install |
| [`plugins/`](../../../shared/confluence/plugins) | Local plugin tarballs copied into the image |

## See also

- [WordPress](wordpress.md) — the default homepage (ADR-012)
- [PostgreSQL](postgresql.md) — database backend
- [Traefik](traefik.md) — edge routing and TLS
- [Root README — Homepage](../../../README.md#homepage)
