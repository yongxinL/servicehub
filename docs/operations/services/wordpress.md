# WordPress — ServiceHub

> **Default ServiceHub homepage / CMS** (PHP-FPM + Nginx) and the intended Keystone OIDC provider (ADR-012).

## Overview

[WordPress](https://wordpress.org/) runs on a custom `wordpress:fpm-alpine` image with Nginx and PHP-FPM managed by supervisord. It serves `WORKSPACE_DOMAIN` plus the apex `${DOMAIN_NAME}`.

WordPress is the default web application, defined by the `webappwpress` service in [`compose/webapp.yml`](../../../compose/webapp.yml) and built from [`shared/wordpress/Dockerfile`](../../../shared/wordpress/Dockerfile) (`FROM wordpress:fpm-alpine`). It is backed by [MariaDB](mariadb.md). The [Keystone OIDC](https://github.com/wenisch-tech/wordpress-keystone-oidc) plugin is installed in the running WordPress instance and is the target identity provider for Forgejo and oCIS.

[Confluence](confluence.md) is preserved as an optional, stopped-by-default rollback definition in [`shared/confluence/compose.yml`](../../../shared/confluence/compose.yml). Only one homepage can run at a time — Confluence and WordPress both claim `WORKSPACE_DOMAIN` and the apex domain.

> **Migration status (ADR-012):** the Keystone OIDC migration is **not** complete. Keystone OIDC discovery is currently blocked by the nginx dot-file rule, Forgejo and oCIS are not yet Keystone OIDC clients, and Authentik and PostgreSQL are **not** retired.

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

## Confluence rollback (optional homepage swap)

Confluence and WordPress both claim `${WORKSPACE_DOMAIN}` and the apex `${DOMAIN_NAME}` through Traefik — **only one may run at a time**. Confluence is an optional rollback definition in [`shared/confluence/compose.yml`](../../../shared/confluence/compose.yml) (ADR-012).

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
| `HOMEPAGE_INCLUDE` | Optional homepage override (`shared/confluence/compose.yml` for Confluence rollback; unset = default WordPress) |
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
- [Root README — Homepage](../../../README.md#homepage)
