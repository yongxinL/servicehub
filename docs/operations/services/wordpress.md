# WordPress — ServiceHub

> **Default ServiceHub homepage / CMS** (PHP-FPM + Nginx) and the intended Keystone OIDC provider (ADR-012).

## Overview

[WordPress](https://wordpress.org/) runs on a custom `wordpress:fpm-alpine` image with Nginx and PHP-FPM managed by supervisord. It serves `WORKSPACE_DOMAIN` plus the apex `${DOMAIN_NAME}`.

WordPress is the default web application, defined by the `webappwpress` service in [`compose/webapp.yml`](../../../compose/webapp.yml) and built from [`shared/wordpress/Dockerfile`](../../../shared/wordpress/Dockerfile) (`FROM wordpress:fpm-alpine`). It is backed by [MariaDB](mariadb.md). The [Keystone OIDC](https://github.com/wenisch-tech/wordpress-keystone-oidc) plugin is installed in the running WordPress instance and is the target identity provider for Forgejo and oCIS.

[Confluence](confluence.md) is preserved as an optional, stopped-by-default rollback definition in [`shared/confluence/compose.yml`](../../../shared/confluence/compose.yml). Only one homepage can run at a time — Confluence and WordPress both claim `WORKSPACE_DOMAIN` and the apex domain.

> **Migration status (ADR-012):** the Keystone OIDC migration is **not** complete. The nginx discovery exception, the pinned Keystone OIDC plugin, and the WordPress hardening baseline are in place, but Forgejo and oCIS are **not** yet Keystone OIDC clients, and Authentik and PostgreSQL are **not** retired. Owner interactive validation is **PENDING** — see [ADR-012 Owner Validation Checklist](../runbooks/ADR-012-OWNER-VALIDATION.md).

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

1. Stop the WordPress default homepage:

    ```bash
    docker compose stop webappwpress
    ```

2. In [`docker-compose.yml`](../../../docker-compose.yml), replace `- compose/webapp.yml` with `- shared/confluence/compose.yml`.
3. Start Confluence:

    ```bash
    docker compose up -d --build webappconf
    ```

To switch back to WordPress, reverse steps 2 and 3 (`compose/webapp.yml` is the default). Confluence data (`${APPS_DATA}/webapp/confluence` and PostgreSQL `${WORKSPACE_DBNAME}`) is preserved across both directions.

## Configuration

Set in `.env` (see [`env.example`](../../../env.example)):

| Variable | Description |
|---|---|
| `WORKSPACE_DOMAIN` | Homepage hostname (default `www.${DOMAIN_NAME}`) |
| `WORKSPACE_DBNAME` | MariaDB database name (must be in `MARIADB_DATABASES`) |
| `DB_ADMIN_USER` / `DB_ADMIN_PASSWORD` | Shared MariaDB credentials |
| `MARIADB_HOST` / `MARIADB_PORT` | MariaDB connection target (`inframariadb:3306`) |
| `APPS_DATA` | Host path for the data bind mount |
| `TIME_ZONE` | Container timezone |

Container settings applied by the compose file:

| Setting | Value | Purpose |
|---|---|---|
| `WORDPRESS_DB_HOST` | `${MARIADB_HOST}` | Database host (`inframariadb`) |
| `WORDPRESS_DB_NAME` | `${WORKSPACE_DBNAME}` | Database name |
| `WORDPRESS_DB_USER` / `WORDPRESS_DB_PASSWORD` | `${DB_ADMIN_USER}` / `${DB_ADMIN_PASSWORD}` | Database credentials |
| `WORDPRESS_CONFIG_EXTRA` | `define('DISALLOW_FILE_EDIT', true);` | Disables the built-in plugin/theme file editor (ADR-012 hardening) |

`WORDPRESS_DB_*` are the only WordPress database variables; they map to `MARIADB_HOST`, `WORKSPACE_DBNAME` and the shared `DB_ADMIN_*` credentials in [`compose/webapp.yml`](../../../compose/webapp.yml). There is no separate WordPress credential set — do not add one without also updating `shared/mariadb/create-multiple-databases.sh`.

`DISALLOW_FILE_EDIT` is applied through the image's own `WORDPRESS_CONFIG_EXTRA` templating hook in the generated `wp-config.php`; the file is never hand-edited.

### Database credential exposure (accepted residual risk)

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

1. Start WordPress (after switching the include, with Traefik and MariaDB healthy):

    ```bash
    docker compose up -d webappwpress
    ```

2. Open `https://${WORKSPACE_DOMAIN}/wp-admin/install.php` and complete the WordPress installer.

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
