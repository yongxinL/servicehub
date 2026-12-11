# WordPress — ServiceHub

> **Default ServiceHub homepage / CMS** (PHP-FPM + Nginx) and the intended Keystone OIDC provider (ADR-012).

## Overview

[WordPress](https://wordpress.org/) runs on a custom `wordpress:fpm-alpine` image with Nginx and PHP-FPM managed by supervisord. It serves `WORKSPACE_DOMAIN` plus the apex `${DOMAIN_NAME}`.

WordPress is the default web application, defined by the `webappwpress` service in [`compose/webapp.yml`](../../../compose/webapp.yml) and built from [`shared/wordpress/Dockerfile`](../../../shared/wordpress/Dockerfile) (`FROM wordpress:fpm-alpine`). It is backed by [MariaDB](mariadb.md). The [Keystone OIDC](https://github.com/wenisch-tech/wordpress-keystone-oidc) plugin is installed in the running WordPress instance and is the target identity provider for Forgejo and oCIS.

[Confluence](confluence.md) is preserved as an optional, stopped-by-default rollback definition in [`shared/confluence/compose.yml`](../../../shared/confluence/compose.yml). Only one homepage can run at a time — Confluence and WordPress both claim `WORKSPACE_DOMAIN` and the apex domain.

<<<<<<< HEAD
> **Migration status (ADR-012):** the Keystone OIDC migration is **not** complete. Automated provider readiness is complete (discovery, JWKS, RS256, PKCE validated — see [`scripts/keystone-check.sh`](../../../scripts/keystone-check.sh) and the [owner validation runbook](../runbooks/ADR-012-OWNER-VALIDATION.md)); Forgejo and oCIS are not yet Keystone OIDC clients, and Authentik and PostgreSQL are **not** retired.
=======
> **Migration status (ADR-012):** the Keystone OIDC migration is **not** complete. The nginx discovery exception, the pinned Keystone OIDC plugin, and the WordPress hardening baseline are in place, but Forgejo and oCIS are **not** yet Keystone OIDC clients, and Authentik and PostgreSQL are **not** retired. Owner interactive validation is **PENDING** — see [ADR-012 Owner Validation Checklist](../runbooks/ADR-012-OWNER-VALIDATION.md).
>>>>>>> dev/adr-012-wordpress-oidc-mariadb

## Service details

| Detail | Value |
|---|---|
| Service name | `webappwpress` |
| Compose file | `compose/webapp.yml` (default homepage) |
| Default state | **Running** |
| URL | `https://${WORKSPACE_DOMAIN}` and `https://${DOMAIN_NAME}` (apex) |
| Internal port | 80 (Nginx; TLS terminated by Traefik) |
| Database | MariaDB (`${WORKSPACE_DBNAME}`) |
| Data persistence | `${APPS_DATA}/webapp/wordpress` (mounted at `/var/www/html`) |
| Process manager | supervisord (PHP-FPM + Nginx) |
| PHP extensions | intl, zip, gd, opcache, imagick, exif, fileinfo |
| Health check | `php /usr/local/bin/healthcheck.php` (PHP execution + MariaDB query + WP core files) |
| Container boundary | No host port, no Docker socket, no privileged, no host PID/network, no cap_add, restart unless-stopped, stop_grace_period 60s |
| Docker log rotation | `json-file` 10 MB × 5 files (compose logging block) |

## Confluence rollback (optional homepage swap)

Confluence and WordPress both claim `${WORKSPACE_DOMAIN}` and the apex `${DOMAIN_NAME}` through Traefik — **only one may run at a time**. Confluence is an optional rollback definition in [`shared/confluence/compose.yml`](../../../shared/confluence/compose.yml) (ADR-012).

**Rollback to Confluence:**

1. Stop the WordPress default homepage:

    ```bash
    docker compose stop webappwpress
    ```

2. In [`docker-compose.yml`](../../../docker-compose.yml), replace `- compose/webapp.yml` with `- shared/confluence/compose.yml` (tracked file, edited via a reviewed change — not ad hoc on the host).
3. Start Confluence:

    ```bash
    docker compose up -d --build webappconf
    ```

**Roll forward to WordPress:** reverse steps 2 and 3 (`compose/webapp.yml` is the default).

Confluence data (`${APPS_DATA}/webapp/confluence` and PostgreSQL `${WORKSPACE_DBNAME}`) is preserved across both directions. Never run `docker compose down -v`.

## Database credentials (dedicated least-privilege account)

WordPress does **not** use the MariaDB administrative credentials. The credential boundary is:

| Credential | Variables | Used by |
|---|---|---|
| MariaDB administration/provisioning | `DB_ADMIN_USER` / `DB_ADMIN_PASSWORD` | The one-shot `webappwpressdbinit` provisioner and approved administration/backup tooling only |
| WordPress application runtime | `WORDPRESS_DB_USER` / `WORDPRESS_DB_PASSWORD` | `webappwpress` (dedicated, least-privilege) |

The `webappwpress` container receives **only** the dedicated account; `DB_ADMIN_USER`/`DB_ADMIN_PASSWORD` are never passed to it. Password values live in the Git-ignored runtime `.env` only.

### One-shot database provisioner

`webappwpressdbinit` (in [`compose/webapp.yml`](../../../compose/webapp.yml), profile `provisioning`) is a short-lived service that creates/updates, idempotently:

- the WordPress database `${WORKSPACE_DBNAME}` (`utf8mb4`);
- the dedicated user `${WORDPRESS_DB_USER}` (password set from `WORDPRESS_DB_PASSWORD`);
- database-scoped grants only: `SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, INDEX, CREATE TEMPORARY TABLES, LOCK TABLES` on `${WORKSPACE_DBNAME}.*`.

It never grants global privileges (`ALL ON *.*`, `CREATE USER`, `GRANT OPTION`, `SUPER`, `FILE`, `PROCESS`, `RELOAD`, `SHUTDOWN` are never granted to the WordPress account). Credentials are passed to the MariaDB client through temporary `0600` defaults files removed by a trap — never on the command line, in logs, or in image layers.

Run it **before the first WordPress start** and **after any credential rotation**:

```bash
docker compose --profile provisioning run --rm webappwpressdbinit
```

The service exits after provisioning and is removed by `--rm`; it is never part of `docker compose up -d`.

### Credential rotation

1. Schedule a brief maintenance window (or accept a short mismatch window during low traffic).
2. Set the new password in the protected runtime `.env` as `WORDPRESS_DB_PASSWORD`.
3. Run the provisioner: `docker compose --profile provisioning run --rm webappwpressdbinit` (updates the MariaDB account password idempotently).
4. Recreate only WordPress: `docker compose up -d --no-deps webappwpress`.
5. Validate health (`docker compose ps webappwpress`) and application access.
6. Roll back by restoring the previous protected value in `.env` and repeating steps 3–4.

Old passwords are never kept in Git or logs.

## Configuration

Set in `.env` (see [`env.example`](../../../env.example)):

| Variable | Description |
|---|---|
| `WORKSPACE_DOMAIN` | Homepage hostname (default `www.${DOMAIN_NAME}`) |
| `WORKSPACE_DBNAME` | MariaDB database name |
| `WORDPRESS_DB_USER` / `WORDPRESS_DB_PASSWORD` | Dedicated WordPress database account (provisioned by `webappwpressdbinit`) |
| `DB_ADMIN_USER` / `DB_ADMIN_PASSWORD` | MariaDB administration (provisioner/backup only — never passed to `webappwpress`) |
| `MARIADB_HOST` / `MARIADB_PORT` | MariaDB connection target (`inframariadb:3306`) |
| `APPS_DATA` | Host path for the data bind mount |
| `TIME_ZONE` | Container timezone |

Container settings applied by the compose file:

| Setting | Value | Purpose |
|---|---|---|
| `WORDPRESS_DB_HOST` | `${MARIADB_HOST}` | Database host (`inframariadb`) |
| `WORDPRESS_DB_NAME` | `${WORKSPACE_DBNAME}` | Database name |
| `WORDPRESS_DB_USER` / `WORDPRESS_DB_PASSWORD` | `${WORDPRESS_DB_USER}` / `${WORDPRESS_DB_PASSWORD}` | Dedicated least-privilege credentials |
| `WORDPRESS_CONFIG_EXTRA` | `define('DISALLOW_FILE_EDIT', true);` | Disables the built-in plugin/theme file editor (ADR-012 hardening) |

`DISALLOW_FILE_EDIT` is applied through the image's own `WORDPRESS_CONFIG_EXTRA` templating hook in the generated `wp-config.php`; the file is never hand-edited.

## Web-access hardening (ADR-012)

### Public-access policy

WordPress and the Keystone OIDC endpoints are **deliberately public through HTTPS with no global IP allowlist and no reverse-proxy Basic Auth** (owner decision, 2026-12). WordPress is the main family website, and Keystone OIDC must serve relying parties (Forgejo, oCIS) and mobile/travelling users that arrive from untrusted networks. Blocking by IP or hiding the endpoints behind Basic Auth would break the OIDC authorization-code flow, which requires public reachability of discovery, JWKS, authorize, token, and userinfo plus the WordPress login page.

Routes that must stay public:

| Route | Purpose |
|---|---|
| `/` | Public site |
| `/wp-login.php` | WordPress login (Keystone OIDC redirects unauthenticated users here) |
| `/wenisch-tech/keystone-oidc/.well-known/openid-configuration` | OIDC discovery |
| `/wenisch-tech/keystone-oidc/oauth/authorize` | OIDC authorization endpoint |
| `/wenisch-tech/keystone-oidc/oauth/token` | OIDC token endpoint |
| `/wenisch-tech/keystone-oidc/oauth/userinfo` | OIDC userinfo |
| `/wenisch-tech/keystone-oidc/oauth/jwks` | OIDC signing keys |
| `/wp-admin/admin-ajax.php`, `/wp-json/` | Frontend AJAX and REST (BuddyBoss/block themes) |

Protection of these routes is layered at the application: WordPress authentication, Wordfence login/brute-force controls, disabled self-registration, and path-specific Traefik rate limits (below). Owner-managed passkey/TOTP enforcement is a future improvement.

### Path-specific rate limits

Sensitive paths carry steeper Traefik rate limits than the global `secure-chain` (20 req/s, burst 50). The limiters are per client IP (Traefik remote address — ServiceHub topology is Internet -> Traefik with no upstream proxy, so spoofed `X-Forwarded-For` from any client is ignored).

| Path | Router | Limit (average / burst per client IP) |
|---|---|---|
| `/wp-login.php*` | `webappwpress-login` | 5/s, burst 15 |
| Keystone `/oauth/token` | `webappwpress-keystone-token` | 10/s, burst 20 |

These are independent token buckets (`wp-login-ratelimit`, `keystone-token-ratelimit` in [`shared/traefik/advanced/middlewares-security.yml`](../../../shared/traefik/advanced/middlewares-security.yml)); exhausting one does not throttle normal browsing. `admin-ajax.php`, `/wp-json/`, media upload, and plugin updates are intentionally **not** rate-limited to avoid breaking frontend/admin flows.

### WordPress administration

A Traefik `wp-admin-allowlist` middleware pattern exists (disabled by default) for restricting `/wp-admin/` to `TRUSTED_IP`. It is generated by `scripts/gen-admin-rules.py` into the git-ignored `shared/traefik/advanced/admin-routers.yml` and is **not attached to any router** — the middleware is inert until deliberately wired up. **Do not enable it without owner approval and testing**: a blanket `/wp-admin/` IP block breaks `admin-ajax.php` frontend calls and REST routes. Enabling means restricting the router rule to `/wp-admin/` and attaching the middleware — see [Traefik — WordPress admin-path IP restriction](traefik.md#wordpress-admin-path-ip-restriction-optional-disabled-by-default).

### XML-RPC

`xmlrpc.php` is **blocked at nginx** ([`10-wordpress.inc`](../../../shared/wordpress/etc/nginx/http.d/10-wordpress.inc), `deny all`). No approved integration uses XML-RPC: no WordPress mobile apps, no Jetpack, no remote publishing, and pingbacks/trackbacks are unused. Re-enabling requires an owner-approved integration and a documentation update.

### Container boundary

Verified: no host port published (Traefik routes over the Docker network), no Docker socket mount, no `privileged: true`, no host PID/network mode, no `cap_add`. Only `/var/www/html` is writable; the healthcheck runs PHP + MariaDB queries without exposing credentials. Uploads stay writable but PHP execution under `wp-content/uploads` is blocked by nginx (`deny all`). Docker local log rotation (`json-file`, 10 MB × 5) bounds container log growth; see [Docker log rotation](../LOG-TROUBLESHOOTING.md).

### Security headers

Traefik `secure-headers@file` is the single authoritative header layer for the WordPress route: HSTS (180 days, **no** `includeSubDomains` until every subdomain is verified HTTPS-only), `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: SAMEORIGIN`, and a restrictive `Permissions-Policy` disabling unused capabilities. nginx sets none of these, so no duplication. CSP is **deferred**: no report collector exists, and a report-only policy without a collector is unobservable (see [Traefik security middlewares](traefik.md#security-middlewares)).

### Request-size limits (residual risk)

The WordPress login (`/wp-login.php`) inherits the global nginx `client_max_body_size 768M` limit. This is generous because an exact-match nginx `location = /wp-login.php` block would change how WordPress resolves the route (it is a real file) and risk breaking the Keystone OIDC login flow that depends on the standard WordPress login page. The Keystone token endpoint (`/wenisch-tech/keystone-oidc/oauth/token`) is capped at 64 KB via an exact-match nginx `location` (it never carries a large body). Media uploads, plugin/theme uploads, and admin AJAX all require the 768 MB limit. A path-specific limit for `/wp-login.php` remains deferred — if implemented, it must be tested against the Keystone OIDC login redirect and BuddyBoss frontend flows.

## Plugin and theme inventory (owner review pending)

Generated from the running instance 2026-12-07; classification is advisory, no plugin was changed:

| Component | Classification | Notes |
|---|---|---|
| Keystone OIDC v3.1.0 (pinned) | REQUIRED | Central IdP (ADR-012); version/checksum pinned in the Dockerfile |
| Wordfence | SECURITY OVERLAP | Login/brute-force controls active; overlaps iThemes |
| iThemes Security | SECURITY OVERLAP | Overlaps Wordfence; consolidation requires owner approval |
| BuddyBoss | OWNER REVIEW | Frontend/AJAX usage drives admin-path restriction caveats |
| Inactive/unused plugins/themes | OWNER REVIEW | Remove after owner review |

> Plugin/theme names beyond the four above are inventoried in the running instance, not in this repository; the owner should export the list from WP admin (Plugins/Themes screens) before removal decisions. Nothing was deleted or deactivated in this task.

## Database credential exposure (accepted residual risk)

The current WordPress deployment receives the existing MariaDB account through Docker environment variables. This is accepted for the current small, operator-controlled deployment. Docker/host administrators can inspect these values, and compromise of WordPress may expose the database credential. The current account privilege scope must therefore be treated as an **accepted risk, not as least-privilege isolation**.

Concretely:

- Only trusted operators with host or Docker daemon access can inspect container environment values. Ordinary WordPress users and unauthenticated website users cannot access the container command line or Docker inspection APIs.
- Anyone with root, Docker daemon, Docker socket, Compose-host, or equivalent container-management access can inspect container configuration and environment values. Docker daemon access is effectively host-root-equivalent and must remain restricted to trusted operators.
- Container environment variables may also be exposed by diagnostics, support bundles, crash reports, careless `docker inspect`, full environment dumps, or compromised processes.
- WordPress/PHP application compromise may still expose database credentials, because the application must use them — regardless of whether they arrive through environment variables or files.
- Moving the credentials to files would change the exposure mechanics but would **not** reduce database privileges.
- Using the existing/default MariaDB administrator or cross-database account means a WordPress compromise may affect databases beyond WordPress.

The WordPress image expects the target database to already exist. WordPress does not create the MariaDB database — the MariaDB initialization path (see [`env.example`](../../../env.example) `MARIADB_DATABASES` and `shared/mariadb/create-multiple-databases.sh`) remains responsible for creating it. WordPress must stay in `MARIADB_DATABASES` or its database will not be created on first MariaDB start.

The real credential values live only in the Git-ignored runtime `.env`. They must never appear in tracked Compose files, `env.example`, Dockerfiles, scripts, documentation, build arguments, image labels, health-check output, or logs.

## Outbound egress policy

WordPress has the `internet` policy in [`scripts/egress-policies.conf`](../../../scripts/egress-policies.conf) — full internet minus the global blocked-range set. This covers core/plugin/theme updates, vulnerability feeds, Keystone plugin operations, email APIs and package/signature retrieval. A restricted destination allowlist may be evaluated later, once real destinations are measured. See [Container egress controls](../EGRESS-CONTROLS.md).

## Data & persistence

| Container path | Host path | Purpose |
|---|---|---|
| `/var/www/html` | `${APPS_DATA}/webapp/wordpress` | WordPress core, plugins, themes, uploads and `wp-config.php` |

The image aligns `www-data` with UID/GID `1000` (`WWW_DATA_UID` / `WWW_DATA_GID`) so the bind mount is writable by the host user.

## Setup (first boot)

1. Provision the WordPress database and dedicated account (with MariaDB healthy):

    ```bash
    docker compose --profile provisioning run --rm webappwpressdbinit
    ```

2. Start WordPress (with Traefik and MariaDB healthy):

    ```bash
    docker compose up -d webappwpress
    ```

3. Open `https://${WORKSPACE_DOMAIN}/wp-admin/install.php` and complete the WordPress installer.

## Health check

`webappwpress` runs a container-local health check (`php /usr/local/bin/healthcheck.php`) that verifies:

- PHP execution;
- MariaDB connectivity and authentication using the **dedicated** WordPress credentials;
- the correct WordPress database — a stable core table (`${table_prefix}users`) must exist and be readable, so a missing or corrupt WordPress schema is detected.

It prints only `healthy` / `unhealthy` — no credentials, configuration, plugin inventory, or stack traces. The check is read-only: it opens no session, triggers no authentication side effect, and runs no plugin cron. During first boot it reports unhealthy until the installer has created the schema; the 60 s start period covers that window.

## Operations

```bash
# Start / restart
docker compose up -d webappwpress

# Rebuild after a Dockerfile or config change
docker compose up -d --build webappwpress

# Follow logs
docker compose logs -f webappwpress
```

## Files

| Path | Purpose |
|---|---|
| [`compose/webapp.yml`](../../../compose/webapp.yml) | Default homepage service definition (`webappwpress`) |
| [`shared/wordpress/compose.yml`](../../../shared/wordpress/compose.yml) | Standalone optional fragment (not used by default) |
| [`shared/wordpress/Dockerfile`](../../../shared/wordpress/Dockerfile) | Image build (`FROM wordpress:fpm-alpine`) + Nginx/supervisord/PHP + healthcheck.php |
| [`shared/wordpress/etc/nginx/nginx.conf`](../../../shared/wordpress/etc/nginx/nginx.conf) | Nginx base configuration |
| [`shared/wordpress/etc/nginx/http.d/00-common.inc`](../../../shared/wordpress/etc/nginx/http.d/00-common.inc) | Shared locations (caching, hidden-file denial) |
| [`shared/wordpress/etc/nginx/http.d/10-wordpress.inc`](../../../shared/wordpress/etc/nginx/http.d/10-wordpress.inc) | WordPress rewrite and PHP-FPM proxying |
| [`shared/wordpress/etc/supervisord.conf`](../../../shared/wordpress/etc/supervisord.conf) | Runs PHP-FPM and Nginx in one container |
| [`shared/wordpress/etc/healthcheck.php`](../../../shared/wordpress/etc/healthcheck.php) | Container-local readiness check (PHP + MariaDB + WP core) |

## See also

- [Confluence](confluence.md) — optional rollback homepage (stopped by default)
- [MariaDB](mariadb.md) — database backend
- [Traefik](traefik.md) — edge routing and TLS
- [Root README — Web Applications](../../../README.md#web-applications)
