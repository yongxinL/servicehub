---
project: ServiceHub
project_code: SVCHUB
document_type: ADR
document_id: ADR-012
title: Adopt WordPress as the Default Web Application and Keystone OIDC as the ServiceHub Identity Provider
version: "2.0"
status: Accepted
decision_basis: Current Confluence homepage, Authentik IdP on PostgreSQL, Forgejo on PostgreSQL, stopped Forgejo/oCIS, running WordPress with Keystone OIDC on MariaDB; owner scope correction 2026-12-04
lifecycle_stage: Design
owner: George Li
maintainer: George Li
created: 2026-12-03
updated: 2026-12-04
approved_by: George Li (Project Owner, 2026-12-03)
approval_mode: Owner decision recorded before implementation (commit 1bf643d reviewed; ACCEPT ADR-012)
implementation_status: Foundation implemented; relying-party migrations pending owner validation
tags:
  - servicehub
  - architecture
  - identity
  - wordpress
  - keystone-oidc
  - authentik
  - confluence
  - mariadb
  - postgresql
  - forgejo
related_documents:
  - ARCHITECTURE
  - ADR-002
  - ADR-003
  - ADR-004
  - ADR-007
  - ADR-008
  - ADR-009
  - ADR-010
  - DEPLOYMENT-ARCHITECTURE
  - MONITORING-ALERTING
  - BACKUP-RESTORE
---

# ADR-012: Adopt WordPress as the Default Web Application and Keystone OIDC as the ServiceHub Identity Provider

## Context

ServiceHub currently runs a dual-engine relational database architecture:

- **PostgreSQL** (`infrapgsql`) backs **Authentik** (identity), **Forgejo** (source control), and the AI platform (`aiserv`, outside default OCI scope).
- **MariaDB** (`inframariadb`) backs **WordPress** and **Keystone OIDC**.

Current default OCI deployment (per `docker-compose.yml` includes):

| Compose domain | Services | Database |
|---|---|---|
| `compose/infra.yml` | `infrapgsql`, `inframariadb`, `infraauth`, `infraauthwrk` | PostgreSQL + MariaDB |
| `compose/devops.yml` | `devopsforgejo` (depends on `infrapgsql`, `infraauth`) | PostgreSQL |
| `compose/webapp.yml` | `webappwpress`, `webappocis`, `webappocisinit` | MariaDB (WordPress), PostgreSQL (oCIS via Authentik) |
| `compose/obsvce.yml` | `obsvcegrafana`, `obsvcevm`, `obsvcevlogs`, `obsvcealloy` | — |
| `compose/route.yml` | `routetraefik`, `routeniner` | — |

Runtime state as of 2026-12-03:

| Service | Status | Database | Notes |
|---|---|---|---|
| `webappwpress` | Running | MariaDB (`svchub_workspace`) | WordPress + Keystone OIDC v3.1.0, BuddyBoss, Wordfence, iThemes Security |
| `inframariadb` | Running (healthy) | — | Database `svchub_workspace` with WP + Keystone tables |
| `routetraefik` | Running (healthy) | — | Edge routing |
| `devopsforgejo` | **Stopped** | PostgreSQL | Forgejo 16, `DB_TYPE=postgres`, OIDC disabled |
| `webappocis` | **Stopped** | Authentik → PostgreSQL | oCIS 8.2.0, configured for Authentik OIDC |
| `infraauth`/`infraauthwrk` | **Stopped** | PostgreSQL | Authentik 2026.8 |
| `infrapgsql` | **Stopped** | — | PostgreSQL 16 |
| Observability stack | **Stopped** | — | Alloy, VictoriaMetrics, VictoriaLogs, Grafana |

Key observations:

- ServiceHub has fewer than 10 users; WordPress is intended to be the principal family website.
- Keystone OIDC v3.1.0 is already installed in the WordPress runtime with two test clients registered, but its OIDC discovery endpoint is blocked by an nginx `location ~ /\.` rule (HTTP 403).
- JWKS endpoint works (`/wenisch-tech/keystone-oidc/oauth/jwks` returns 200).
- Reported capabilities: RS256, Authorization Code flow, scopes `openid profile email roles`, claims `sub preferred_username email email_verified roles`.
- `compose/webapp.yml` has been modified to define `webappwpress` as the default web application using MariaDB; Confluence is preserved in `shared/confluence/compose.yml` as an optional rollback fragment.
- The deployment workflow `.forgejo/workflows/61-deploy.yml` targets `webappwpress`.
- Egress policy, observability probes/alerts/dashboards, and documentation still reference Confluence and Authentik.
- Backup workflow dumps PostgreSQL databases explicitly; MariaDB/WordPress has no logical database dump, though the full `${APPS_DATA}` archive covers the WordPress volume.
- WordPress has no complete Compose healthcheck covering nginx, PHP-FPM, WordPress execution, and MariaDB connectivity.
- `DISALLOW_FILE_EDIT` is not set in `wp-config.php`.
- Overlapping WordPress security plugins (Wordfence + iThemes Security) are present; this is not an approved steady-state design.
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- Forgejo is currently configured for PostgreSQL (`FORGEJO__database__DB_TYPE=postgres`) with a dedicated database `${SOURCECODE_DBNAME}` included in `POSTGRES_DATABASES`. **Forgejo will remain on PostgreSQL.**
========
- Forgejo is currently configured for MariaDB (`FORGEJO__database__DB_TYPE=mysql`) with a dedicated database `${SOURCECODE_DBNAME}` included in `MARIADB_DATABASES`.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- The AI platform (`aiserv` in `compose/aiserv.yml`) uses PostgreSQL but is **outside** the default OCI deployment per ADR-009. This ADR covers only the default OCI stack.
- PostgreSQL exporter (`postgres.alloy`), PostgreSQL dashboard (`servicehub-database.json`), PostgreSQL alerts (`servicehub-postgresql-critical`), and PostgreSQL-specific runbook entries currently exist in the observability stack.

## Decision

We will:

1. Make **WordPress** the default ServiceHub web application (`webappwpress` in `compose/webapp.yml`), backed by MariaDB.
2. Stop **Confluence** by default; preserve it only as an optional rollback/alternative definition under `shared/confluence/compose.yml`.
3. Propose **Keystone OIDC** as the ServiceHub OIDC provider, running inside WordPress.
4. Migrate **Forgejo** and **oCIS** to Keystone OIDC clients individually, after per-application compatibility testing.
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
5. **Retain Forgejo on PostgreSQL** — no database engine migration is required or planned for Forgejo.
6. Make **MariaDB** the database engine for WordPress and Keystone OIDC.
7. Retain **PostgreSQL** as the database engine for Forgejo (and the AI platform outside the default OCI stack).
========
5. **Use MariaDB as the Forgejo database engine** (`devopsforgejo` connects to `inframariadb` with `${SOURCECODE_DBNAME}`).
6. Make **MariaDB** the database engine for WordPress, Keystone OIDC, and Forgejo.
7. Retain **PostgreSQL** only for components that still require it (the AI platform outside the default OCI stack, and Authentik until its retirement is accepted).
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
8. Retain **Authentik** in the deployment (stopped, data preserved) until both Forgejo and oCIS pass end-to-end OIDC validation, emergency local access is proven, backup/restore of Keystone material is tested, and the owner accepts the cutover.
9. Keep **Grafana** outside this migration (`TRUSTED_IP` + built-in auth).
10. Maintain **OCI APM disabled**, VictoriaMetrics retention at 90 days, VictoriaLogs at 30 days (per ADR-010).

Explicit target architecture:

```
WordPress + Keystone OIDC  -> MariaDB
Forgejo                    -> PostgreSQL
oCIS                       -> Keystone OIDC, subject to compatibility gate
Grafana                    -> TRUSTED_IP + built-in authentication
Confluence                 -> optional and stopped by default
Authentik                  -> retained until Forgejo and oCIS OIDC migrations are accepted
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
PostgreSQL                 -> retained as Forgejo's active database engine
========
PostgreSQL                 -> retained only for confirmed remaining dependencies
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
```

Constraints:

- Keystone OIDC in WordPress is the target IdP replacing Authentik.
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- Forgejo remains on PostgreSQL; no cross-engine database migration is required.
- MariaDB is the database engine for WordPress and Keystone OIDC.
- PostgreSQL is retained as Forgejo's active database engine.
========
- MariaDB is the database engine for WordPress, Keystone OIDC, and Forgejo.
- PostgreSQL is retained only for components with a confirmed active dependency; its removal is a later owner-approved cleanup.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- Both database engines remain in the default stack.

## Alternatives Considered

| Option | Benefits | Drawbacks | Reason Not Chosen |
|---|---|---|---|
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
| **WordPress + Keystone OIDC + dual engines (proposed)** | Single family site + IdP; Forgejo stays on proven PostgreSQL; avoids cross-engine migration risk; leverages existing WordPress/MariaDB investment | Two database engines in default stack; dual backup/monitoring/ops | Best fit for <10-user family deployment; avoids risky cross-engine migration; owner intent |
| Retain and simplify Authentik + dual engines | Proven IdP; full OIDC/SAML/LDAP; no Forgejo migration risk | Server+worker+outpost overhead; separate PostgreSQL; incomplete Forgejo/oCIS integration; additional monitoring/alerting | Operational overhead not justified for <10 users |
| WordPress + Keystone OIDC + MariaDB-only (Forgejo to MariaDB) | Single database engine; simplified backup/monitoring | Cross-engine migration risk; data integrity concerns; couples identity and database migration | Migration risk not justified for <10 users; ForgeJo already stable on PostgreSQL |
========
| **WordPress + Keystone OIDC + Forgejo on MariaDB (proposed)** | Single family site + IdP; one relational engine for the default OCI stack; leverages existing WordPress/MariaDB investment; simplified backup/monitoring | PostgreSQL still required for the AI platform and Authentik until their retirement is accepted; cross-engine cutover for Forgejo requires verified data handling | Best fit for <10-user family deployment; owner intent |
| Retain and simplify Authentik + dual engines | Proven IdP; full OIDC/SAML/LDAP; no Forgejo migration risk | Server+worker+outpost overhead; separate PostgreSQL; incomplete Forgejo/oCIS integration; additional monitoring/alerting | Operational overhead not justified for <10 users |
| WordPress + Keystone OIDC + Forgejo on PostgreSQL | No cross-engine cutover for Forgejo; stable known state | Two database engines in default stack; dual backup/monitoring/ops | Superseded by owner decision 2026-12-06 |
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
| Migrate WordPress to PostgreSQL instead | Single engine (PostgreSQL) | WordPress native on MySQL/MariaDB; MariaDB already running for WordPress; Keystone OIDC uses WP DB | WordPress/MariaDB is the natural pairing; less migration overall |
| Pocket ID | Simple, Go-based, OIDC-only | Early project; no WordPress integration; separate container | Not integrated with family site |
| Direct Microsoft Entra ID | Enterprise-grade; managed | Vendor lock-in; cost; external dependency | Conflicts with self-hosted philosophy |
| Keycloak / ZITADEL | Full-featured IdPs | Additional Java/Go containers; operational complexity; separate DBs | Overhead not justified |
| Local application authentication only | Zero IdP complexity | No SSO; duplicated accounts; no central MFA/policy | Doesn't meet Forgejo/oCIS OIDC requirement |
| Do nothing (keep Confluence + Authentik + dual engines) | Stable known state | Confluence resource heavy; Authentik overhead; two identity systems; two databases; no family site integration | Owner has decided to replace |

## Rationale

The chosen option satisfies the context because:

- WordPress already serves as the main family site; making it the canonical homepage and user directory eliminates a separate CMS.
- Keystone OIDC runs inside WordPress, avoiding a dedicated IdP container, database, and monitoring surface.
- Fewer active containers (Confluence + Authentik server/worker removed from default) reduces memory and operational overhead.
- OIDC is a standard protocol; Forgejo and oCIS both support external OIDC providers.
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- **Forgejo remains on PostgreSQL**, avoiding a risky cross-engine database migration that couples database and identity changes.
- PostgreSQL backup, observability, and runbooks are already established for Forgejo.
========
- **Forgejo uses MariaDB**, consolidating the default OCI stack to a single relational engine and simplifying backup/monitoring.
- PostgreSQL backup, observability, and runbooks are retained for the AI platform and Authentik until their retirement is accepted.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- The migration is reversible: Authentik, Confluence, and PostgreSQL data/volumes are preserved; rollback is documented.
- Existing ServiceHub conventions (Compose domains, naming, egress, observability, backup) are preserved.

## Decision Drivers

- Fewer active containers (Confluence + Authentik server/worker removed from default) reduces memory and operational overhead.
- Simplified family user management in WordPress.
- WordPress already acts as the main family site.
- Standards-based OIDC.
- Reversible migration with explicit gates.
- Existing ServiceHub deployment and governance conventions.
- **Avoid coupling identity migration with database engine migration.**
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- **Retain proven, stable Forgejo on PostgreSQL.**
========
- **Consolidate Forgejo onto MariaDB** — one relational engine for the default OCI stack.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- Existing ServiceHub deployment and governance conventions.
- Security and availability trade-offs acknowledged.

## Consequences

### Positive

- Fewer active containers (Confluence, Authentik server, Authentik worker, Authentik initialiser removed from default `docker compose up`).
- Single family user directory in WordPress; administrators manage users in one place.
- Lower memory footprint and simpler backup/monitoring surface for the identity/web layer.
- Stale Authentik outpost/worker tasks and forward-auth middleware removed from active default path after retirement.
- Simpler homepage architecture (PHP-FPM + nginx vs. Tomcat + Java).
- OIDC discovery, JWKS, and client management in WordPress admin UI.

### Negative

- WordPress becomes a **security-critical and availability-critical** component: a WordPress outage or compromise can block Forgejo and oCIS authentication.
- Keystone OIDC is less mature than Authentik/Keycloak/ZITADEL; fewer OIDC features, smaller community, less audit history.
- WordPress core/plugin/theme updates can disrupt SSO if not managed carefully.
- Backup and recovery scope expands: MariaDB logical dumps for WordPress/Keystone, Keystone client registrations, signing material, WordPress users/roles, security plugin config must all be covered and tested.
- oCIS compatibility may block final Authentik retirement (hard gate).
- WordPress administrators must not automatically become Forgejo/oCIS administrators.
- Overlapping security plugins (Wordfence + iThemes) create operational ambiguity; one authoritative suite required.
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- ServiceHub continues operating both MariaDB and PostgreSQL; both engines require updates, backup, monitoring, and recovery procedures.
- PostgreSQL cannot be removed with Authentik alone.
========
- ServiceHub continues operating both MariaDB and PostgreSQL (PostgreSQL retained for AI platform and Authentik); both engines require updates, backup, monitoring, and recovery procedures.
- PostgreSQL cannot be removed until the AI platform and Authentik are retired.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md

### Follow-up Obligations

- Fix nginx to allow OIDC discovery without weakening dot-file protection (path-specific rule) — **DONE**.
- Implement complete WordPress healthcheck (nginx + PHP-FPM + WP execution + MariaDB) — **DONE**.
- Add `DISALLOW_FILE_EDIT=true` and passkey/TOTP enforcement for all IdP users.
- Add MariaDB logical dump to backup workflow for WordPress/Keystone.
- Update deployment workflow to deploy `webappwpress` instead of `webappconf` — **DONE**.
- Add `webappwpress internet` egress policy; evaluate restricted allowlist after measuring destinations — **DONE**.
- Migrate Alloy `logical_service` from `confluence` → `wordpress`.
- Replace Confluence probes/alerts with WordPress probes/alerts.
- Update dashboards, documentation, runbooks.
- Configure Forgejo Keystone OIDC client and validate.
- Configure oCIS Keystone OIDC client and validate (or block on incompatibility).
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- Owner acceptance of Forgejo and oCIS identity cutover.
- Stop Authentik without data deletion.
========
- **Forgejo uses MariaDB; no PostgreSQL-to-MariaDB data migration is documented** — new/empty Forgejo instances initialise directly on MariaDB.
- Owner acceptance of Forgejo identity cutover.
- Stop Authentik without data deletion.
- Verify no active default PostgreSQL dependency remains **beyond the AI platform**.
- Stop PostgreSQL without data deletion.
- Remove Authentik and its probes/alerts/egress/documentation from default stack.
- Replace Database dashboard with MariaDB coverage for WordPress/Keystone and Forgejo databases.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- Document rollback procedures.

## Risks

| Risk | Mitigation |
|---|---|
| Keystone OIDC discovery blocked by nginx | Add path-specific nginx exception for `/wenisch-tech/keystone-oidc/.well-known/` before cutover — **DONE** |
| Keystone OIDC missing required oCIS claims | Hard gate: if oCIS cannot work with Keystone, Authentik remains; do not retire |
| WordPress compromise affects Forgejo/oCIS | Strong WordPress hardening (TOTP/passkeys, `DISALLOW_FILE_EDIT`, minimal plugins, security monitoring, tested restore) |
| WordPress upgrade/plugin update breaks SSO | Staged updates; test in staging; pin Keystone OIDC version in image; rollback image tag |
| MariaDB outage affects both site and identity | Monitor MariaDB health; alert on replication/connection failures; tested logical backup/restore |
| Forgejo/oCIS local admin access lost | Explicitly configure and test local break-glass accounts before disabling local auth |
| Overlapping WordPress security plugins | Owner selects single authoritative suite; remove the other |
| Backup lacks MariaDB logical dump | Add `mariadb-dump` step to backup workflow before cutover |
| Client secrets exposed | Store in runtime `.env`/secrets; never in Git, image layers, Compose, docs |
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
| Single MariaDB failure domain (WordPress/Keystone) | Separate databases/users; resource monitoring; tested backups/restores; capacity alerts; connection isolation; documented recovery priority |
| **PostgreSQL remains for Forgejo** | Maintain established PostgreSQL backup, observability, and runbooks; no forced retirement |
========
| oCIS compatibility blocks Authentik retirement | Accepted gate: Authentik remains if Keystone cannot meet oCIS requirements |
| ServiceHub continues dual-engine operation | Both engines have established backup/monitoring; scope limited to default OCI stack |
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md

## Security Architecture

- **HTTPS-only issuer and endpoints**: Traefik terminates TLS; WordPress sees `X-Forwarded-Proto: https`.
- **OIDC discovery and JWKS validation**: Clients must use discovery (`/.well-known/openid-configuration`) and JWKS; no hard-coded endpoints.
- **RS256 signatures**: Keystone advertises RS256; clients must verify via JWKS.
- **Authorization Code Flow**: Required; no implicit/hybrid flows.
- **PKCE**: Where clients support it (Forgejo 16 supports PKCE for OIDC).
- **Exact redirect URIs**: No wildcards; each client gets precise HTTPS callback URL.
- **Separate client IDs/secrets**: One per application (Forgejo, oCIS); never shared.
- **Secrets outside Git**: Runtime `.env` and Forgejo/Gitea secret store only.
- **No secrets in Compose, images, reports, commands, documentation**.
- **Minimal scopes**: Start with `openid profile email`; `roles` only if proven necessary.
- **No automatic admin mapping**: WordPress Administrator ≠ Forgejo/oCIS admin; application roles managed in each application.
- **Mandatory strong auth for IdP users**: Passkeys or TOTP enforced before final cutover.
- **Local break-glass accounts**: Forgejo and oCIS local administrator accounts retained and tested.
- **Protected WordPress recovery admin**: At least two recovery methods for WordPress administrators.
- **Wordfence + iThemes overlap**: Recorded as unresolved; owner must choose one authoritative security suite before production acceptance.

## Identity and Claims Model

| Claim | Intended Use | Risk / Requirement |
|---|---|---|
| `sub` | Stable subject identifier (WordPress user ID as string) | Must be stable across WordPress updates; test rename/delete scenarios |
| `preferred_username` | WordPress login username | Must be unique in Forgejo/oCIS; collision handling required |
| `name` | Display name | Optional |
| `email` | Primary email; used for account linking | Must be verified (`email_verified`); collision handling |
| `email_verified` | Trust signal for email | Keystone sets based on WP user email verification; required for linking |
| `roles` | WordPress roles array (e.g., `["administrator","editor"]`) | **Not** a general group substitute; do not auto-map to application roles |

Requirements:
- Account-linking policy: email-based linking with explicit admin approval for collisions.
- Username/email change behaviour: Keystone `sub` remains stable; applications must handle claim changes.
- User disablement/deletion: Must revoke tokens and block new logins; test refresh-token revocation.
- Refresh-token revocation: Keystone supports token revocation; validate per client.
- Separate application-role administration unless an explicit safe mapping is owner-approved.

## Keystone OIDC Readiness Gate

Keystone OIDC is **not ready** for production IdP cutover until:

- [x] nginx permits the discovery path `/wenisch-tech/keystone-oidc/.well-known/openid-configuration` without weakening unrelated dot-file protection (path-specific `location` exception).
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- [x] Discovery returns the expected HTTPS issuer (`https://${WORKSPACE_DOMAIN}/wenisch-tech/keystone-oidc/`) and endpoints.
- [x] JWKS is reachable and returns valid RSA keys.
- [x] RS256 is advertised and verified by clients.
- [x] Authorization, token, userinfo, and JWKS endpoints respond correctly.
========
- [ ] Discovery returns the expected HTTPS issuer (`https://${WORKSPACE_DOMAIN}/wenisch-tech/keystone-oidc/`) and endpoints.
- [ ] JWKS is reachable and returns valid RSA keys.
- [ ] RS256 is advertised and verified by clients.
- [ ] Authorization, token, userinfo, and JWKS endpoints respond correctly.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- [ ] Client secrets are handled outside Git (runtime `.env`/Forgejo secrets).
- [ ] Logout/session behaviour is understood and tested (RP-initiated logout, IdP-initiated logout, back-channel logout if supported).
- [ ] Backup and restore of client registrations (`wp_oidc_clients`), tokens (`wp_oidc_tokens`), auth codes (`wp_oidc_auth_codes`), and signing material is proven.
- [ ] Signing key rotation procedure documented and tested.

## Forgejo Compatibility Gate

Validation against **Forgejo 16** required for:

- [ ] External OIDC/OAuth2 authentication configuration (`app.ini` `[openid]` section).
- [ ] Exact callback URL (e.g., `https://${SOURCECODE_DOMAIN}/user/oauth2/oidc/callback`).
- [ ] Discovery/issuer URL configuration.
- [ ] User registration and linking (email-based; no auto-admin).
- [ ] Username/email claim mapping (`preferred_username`, `email`, `email_verified`).
- [ ] Logout (RP-initiated and IdP-initiated) and session behaviour.
- [ ] Disabled user behaviour (Keystone user disabled → Forgejo login blocked).
- [ ] Client-secret rotation procedure.
- [ ] Local administrator fallback (break-glass account tested).
- [ ] No automatic privilege escalation from WordPress roles.
- [ ] Local Forgejo authentication remains available during pilot.

## oCIS Compatibility Gate

Validation against **oCIS 8.2.0** required for:

- [ ] Issuer/discovery URL configuration (`OCIS_OIDC_ISSUER`).
- [ ] Client ID and secret (`WEB_OIDC_CLIENT_ID` / secret).
- [ ] Scopes: `openid profile email` initially; additional only if required.
- [ ] Required claims: `sub`, `preferred_username`, `email`, `email_verified`.
- [ ] `sub` and user-ID semantics: stable, compatible with oCIS user provisioning/Graph API.
- [ ] User directory/IDM/LDAP dependencies: can oCIS operate with Keystone as sole identity source, or does it require LDAP/IDM for user metadata, groups, shares?
- [ ] Browser, desktop, mobile, WebDAV redirect URIs where applicable.
- [ ] Refresh-token operation and lifetime.
- [ ] Account provisioning (auto-provision on first login) and disablement.
- [ ] Logout (RP-initiated, IdP-initiated, global session termination).
- [ ] Emergency local/admin recovery path (break-glass account tested).

**Hard stop condition**:

> If Keystone OIDC cannot provide the claims or directory semantics required by this oCIS deployment, Authentik must not be retired. This phase stops with `OCIS KEYSTONE OIDC COMPATIBILITY BLOCKED`.

## WordPress Hardening Prerequisites

Before permanent IdP cutover, the following must be satisfied:

- [x] Supported WordPress (current), PHP 8.3, nginx, MariaDB 11.8 versions.
- [ ] Minimal approved plugin/theme inventory documented; unused plugins removed.
- [ ] **One authoritative security suite** (Wordfence **or** iThemes Security, not both).
- [ ] Passkeys **or** TOTP enforced for all users with IdP access.
- [ ] At least two recovery methods for WordPress administrators.
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- [ ] `DISALLOW_FILE_EDIT=true` in `wp-config.php` — **DONE**.
========
- [x] `DISALLOW_FILE_EDIT=true` in `wp-config.php`.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- [ ] Owner-approved plugin/theme update strategy (staged, pinned, testable).
- [ ] No open self-registration unless explicitly intended for family use.
- [ ] Restricted administrator use (dedicated admin accounts, not daily drivers).
- [ ] Protected backups (off-site, encrypted, tested).
- [ ] Tested restore of WordPress + MariaDB + Keystone state.
- [ ] Audit/security monitoring (failed logins, plugin changes, file integrity).
- [ ] Exact OIDC redirect URIs documented per client.

**Do not claim these controls are complete merely because Wordfence and iThemes are installed.**

## Availability and Failure Consequences

- **WordPress outage** can block new Forgejo and oCIS logins; existing sessions may continue depending on token lifetime and application behaviour.
- **MariaDB outage** affects both website and identity.
- **Plugin/PHP/nginx failures** can affect identity endpoints.
- **Maintenance mode and plugin updates** can affect login availability.
- **Emergency local accounts** for Forgejo and oCIS are mandatory and must be tested.
- Owner must test identity outage and rollback scenarios before cutover.

## Deployment and Egress Consequences

- **Canonical default service**: `webappwpress` (defined in `compose/webapp.yml`).
- **Deployment workflow**: `.forgejo/workflows/61-deploy.yml` deploys `webappwpress`; `webappconf` handling is explicit and optional.
- **Egress policy**: Initial `webappwpress internet` (required for core/plugin/theme updates, vulnerability feeds, OIDC metadata, email APIs, package/signature retrieval). A restricted allowlist may be evaluated **only after** real destinations are measured and documented.
- **Confluence**: Remains explicit, optional, and stopped by default in `shared/confluence/compose.yml`.
- **Routes**: Must never allow WordPress and Confluence to claim the same hostname simultaneously.

## Observability Consequences

Active identity migration:

```
webappconf / confluence
    ->
webappwpress / wordpress
```

<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
========
Forgejo remains on PostgreSQL — no database engine migration.

>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
Future implementation must update:

- **Alloy `logical_service` mappings**: `webappconf`→`confluence` becomes `webappwpress`→`wordpress` (container and Traefik label pipelines). `devopsforgejo` remains `forgejo`.
- **Logs and container selectors**: Replace `confluence` with `wordpress`.
- **Internal probes**: Replace `confluence` (`http://webappconf:8090/status`) with WordPress readiness endpoint (nginx + PHP-FPM + WP execution + MariaDB).
- **Public probes**: Replace `confluence-public` (`https://${WORKSPACE_DOMAIN}`) with WordPress HTTPS probe.
- **Alerts**: Replace `servicehub-confluence-critical` with `servicehub-wordpress-critical` targeting new probes.
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- **PostgreSQL exporter** (`shared/grafana/alloy/postgres.alloy`): **Retained** for Forgejo and Authentik PostgreSQL monitoring.
- **PostgreSQL dashboard** (`servicehub-database.json`): **Retained** — updated to include both PostgreSQL and MariaDB coverage.
- **PostgreSQL alert** (`servicehub-postgresql-critical`): **Retained** for PostgreSQL availability monitoring.
- **Backup alerts/runbooks**: Updated to reflect MariaDB logical dumps for WordPress/Keystone.
- **MariaDB metrics, health, capacity, connection, query, lock, and backup coverage**: Implement using a supported exporter or service metrics compatible with the repository's Alloy/VictoriaMetrics architecture.
- **Dashboards**: Applications and Overview dashboards present WordPress instead of Confluence; preserve UIDs/panel IDs where possible. Database dashboard includes both PostgreSQL and MariaDB coverage.
========
- **PostgreSQL exporter** (`shared/grafana/alloy/postgres.alloy`): Retain for ForgeJo and AI platform; remove only if no active default service uses PostgreSQL.
- **PostgreSQL dashboard** (`servicehub-database.json`): Retain for ForgeJo; add MariaDB coverage for WordPress/Keystone.
- **PostgreSQL alert** (`servicehub-postgresql-critical`): Retain for ForgeJo.
- **Backup alerts/runbooks**: Update to reflect MariaDB logical dumps for WordPress/Keystone.
- **MariaDB metrics, health, capacity, connection, query, lock, and backup coverage**: Implement using a supported exporter or service metrics compatible with the repository's Alloy/VictoriaMetrics architecture.
- **Dashboards**: Applications and Overview dashboards present WordPress instead of Confluence; preserve UIDs/panel IDs where possible. Database dashboard includes both PostgreSQL (ForgeJo) and MariaDB (WordPress/Keystone) coverage.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- **Documentation and runbooks**: Update `ARCHITECTURE.md`, `COMPONENT-CATALOGUE.md`, `DEPLOYMENT-ARCHITECTURE.md`, service guides, deployment runbook, backup/restore runbook.
- **Historical data**: Confluence, Authentik, and PostgreSQL telemetry retained until normal 30-day log / 90-day metric retention expires.

Any unavailable MariaDB metric must be documented rather than simulated.

### MariaDB Dashboard Target Coverage

The Database dashboard should cover **both** PostgreSQL and MariaDB:

- Availability (up/down, connection test) for both engines.
- Connections (current, max, by state where available) for both engines.
- Database size (per database where available) for both engines.
- Query/statement health (slow queries, errors where safely available) for both engines.
- Buffer/cache indicators (InnoDB buffer pool hit ratio for MariaDB; shared buffers for PostgreSQL).
- Locks/deadlocks for both engines.
- Temporary objects/bytes where available.
- Replication only if configured.
- Backup success and age for both engines.
- Storage growth for both engines.

## Backup and Restore Consequences

Required additions:

<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
- **MariaDB logical dumps** for WordPress/Keystone (`svchub_workspace`) using `mariadb-dump` on schedule.
- **PostgreSQL logical dumps** for Forgejo (and Authentik) continue as before via existing workflow.
- Retention and integrity checks for both database dumps.
- Protected backup of runtime configuration and OIDC secrets.
- Forgejo repository and LFS filesystem backups (covered by full `${APPS_DATA}` archive; verify).
- Tested MariaDB restoration of WordPress/Keystone.
========
- **Separate logical MariaDB dumps** for WordPress/Keystone (`svchub_workspace`) and Forgejo (`svchub_sourcecode`) using `mariadb-dump` on schedule.
- Retention and integrity checks for the MariaDB dumps.
- Protected backup of runtime configuration and OIDC secrets.
- Forgejo repository and LFS filesystem backups (covered by full `${APPS_DATA}` archive; verify) — separate from the SQL dump.
- Tested MariaDB restoration of WordPress/Keystone and Forgejo.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- Application validation after restore (login, repositories, Actions, OIDC).
- Preservation of PostgreSQL backup/data for the AI platform and Authentik.

**A full `${APPS_DATA}` filesystem archive is not a substitute for application-consistent database logical backups.**

## Migration Plan

Required sequence:

1. **Accept ADR-012** (this document).
2. **Complete WordPress default deployment integration** — **DONE**:
   - Update `.forgejo/workflows/61-deploy.yml` for `webappwpress`.
   - Add `webappwpress internet` to `scripts/egress-policies.conf`.
   - Implement complete WordPress healthcheck.
   - Add `DISALLOW_FILE_EDIT=true` (image or runtime).
3. **Harden WordPress and choose one security suite**.
4. **Fix and validate Keystone OIDC discovery/JWKS/endpoints** — **DONE**:
   - nginx path-specific exception for `/wenisch-tech/keystone-oidc/.well-known/`.
   - Validate discovery, JWKS, endpoints, RS256.
   - Pin Keystone OIDC version in image (reproducible).
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
5. **Establish MariaDB logical backups and tested WordPress/Keystone restore** — **DONE**:
   - Add MariaDB logical dump for `svchub_workspace` to backup workflow.
   - Test restore of MariaDB + WordPress + Keystone.
6. **Configure and test Forgejo Keystone OIDC**.
7. **Configure and test oCIS Keystone OIDC**.
8. **Stop if the oCIS compatibility gate fails**.
9. **Obtain owner acceptance** of both Forgejo and oCIS OIDC migrations.
10. **Stop Authentik without deleting its data**: `docker compose stop infraauth infraauthwrk infraauthinit`; preserve volumes, DB, secrets.
11. **Observe the owner-approved rollback window**.
12. **Remove Authentik from the default deployment** in a later controlled phase.
13. **Defer physical identity/database data deletion** to a separate owner-approved task.
14. **Keep optional Confluence rollback documented**.
15. **PostgreSQL remains active for Forgejo** — no database engine migration for Forgejo.
========
5. **Establish MariaDB logical backups and tested restore**:
   - Add MariaDB logical dump for `svchub_workspace` (WordPress/Keystone) and `svchub_sourcecode` (Forgejo) to backup workflow.
   - Test restore of MariaDB + WordPress + Keystone, and MariaDB + Forgejo.
6. **Move Forgejo to MariaDB** (compose configuration, `MARIADB_DATABASES` entry, dependency on `inframariadb`).
7. **Configure and test Forgejo Keystone OIDC**.
8. **Configure and test oCIS Keystone OIDC**.
9. **Stop if the oCIS compatibility gate fails**.
10. **Obtain owner acceptance of Forgejo identity cutover**.
11. **Stop Authentik without deleting its data**: `docker compose stop infraauth infraauthwrk infraauthinit`; preserve volumes, DB, secrets.
12. **Verify no active default PostgreSQL dependency remains beyond the AI platform**.
13. **Observe the owner-approved rollback window**.
14. **Remove Authentik and PostgreSQL exporter/alerts from default deployment** in a later controlled phase.
15. **Defer physical identity/database data deletion** to a separate owner-approved task.
16. **Keep optional Confluence rollback documented**.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md

## Rollback

Conceptual rollback steps (to be detailed in runbook):

- Re-enable Authentik services: `docker compose up -d infraauthinit infraauth infraauthwrk`.
- Restore prior Forgejo/oCIS issuer/client configuration from protected runtime configuration (`.env`/secrets).
- Restore previous secrets from protected runtime configuration.
<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
========
- Restore Forgejo to PostgreSQL: restore the PostgreSQL dump to `infrapgsql`, revert Forgejo config to `DB_TYPE=postgres` with `HOST=${POSTGRES_HOST}:${POSTGRES_PORT}`, start `infrapgsql` and `devopsforgejo`.
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- Restore Confluence only if homepage rollback is required: include `shared/confluence/compose.yml` in place of `compose/webapp.yml`.
- Preserve all databases and volumes (no `docker compose down -v`, no identity data deletion).
- Update deployment workflow to deploy `webappconf` if Confluence restored.
- Re-enable Authentik probes/alerts/egress/documentation.
- PostgreSQL continues running for Forgejo; no PostgreSQL rollback needed.

<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
## Alternatives Considered — Rationale

WordPress + Keystone OIDC with dual-engine (MariaDB for WordPress/Keystone, PostgreSQL for Forgejo) is proposed for this small deployment because it consolidates the family site and identity into one application the owner already manages, reducing container count and operational surface. The trade-off is greater coupling and lower IdP maturity compared to a dedicated IdP (Authentik/Keycloak/ZITADEL). This is accepted given the <10-user context and reversible design with explicit gates.

The dual-engine direction is chosen over MariaDB-only because it avoids a risky cross-engine database migration for Forgejo, which is already stable on PostgreSQL. The operational overhead of maintaining both engines is acceptable for a <10-user deployment and preserves the proven ForgeJo/PostgreSQL stack.

## Deferred Items

Explicitly deferred (require separate owner decision):

- Final WordPress security plugin/edition selection (Wordfence vs. iThemes Security vs. other).
- Permanent passkey/TOTP enforcement policy details (rollout timeline, exceptions).
- Authentik data deletion date (after rollback period expires).
- Confluence data deletion/archive date.
- Final WordPress restricted egress allowlist (after destination measurement).
- Production cutover date.
- Any OCI APM enablement.
- Physical PostgreSQL data/volume deletion date (deferred; not coupled with Authentik).
- Final PostgreSQL archive retention.
- Final MariaDB monitoring/exporter selection if not yet approved.
- Final MariaDB capacity thresholds.
- Production database cutover date.

========
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
## Acceptance Criteria

ADR-012 is **Accepted** (2026-12-03, scope corrected 2026-12-04).

<<<<<<<< HEAD:docs/architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md
**Foundation acceptance** (completed):

- [x] Architecture and risks as documented.
- [x] WordPress plus Keystone OIDC as the target IdP.
- [x] Forgejo remains on PostgreSQL; MariaDB for WordPress/Keystone.
- [x] The cross-engine database migration for Forgejo is explicitly removed.
- [x] PostgreSQL is retained as Forgejo's active database engine.
- [x] MariaDB logical backup and tested restore requirements for WordPress/Keystone.
- [x] Preservation and rollback of PostgreSQL data (for ForgeJo/Authentik).
- [x] MariaDB observability plan.
- [ ] Forgejo compatibility plan and test approach.
- [ ] oCIS compatibility gate and hard-stop condition.
- [ ] WordPress hardening prerequisites.
- [ ] Backup and restore requirements (MariaDB logical dumps for WordPress/Keystone, PostgreSQL for Forgejo, tested restore).
- [ ] Rollback plan.
- [ ] Observability changes (probes, alerts, dashboards, logical_service — PostgreSQL retained).
========
- [ ] Architecture and risks as documented.
- [ ] WordPress plus Keystone OIDC as the target IdP.
- [ ] Forgejo uses MariaDB (`FORGEJO__database__DB_TYPE=mysql`); no cross-engine database migration documented.
- [ ] MariaDB for WordPress/Keystone/Forgejo; PostgreSQL only for remaining confirmed dependencies.
- [ ] Data reconciliation and application test requirements.
- [ ] The PostgreSQL retirement gate (only after the AI platform and Authentik no longer require it).
- [ ] MariaDB logical backup and tested restore requirements.
- [ ] Preservation and rollback of PostgreSQL data.
- [ ] MariaDB observability replacement plan.
- [ ] Forgejo compatibility plan and test approach.
- [ ] oCIS compatibility gate and hard-stop condition.
- [ ] WordPress hardening prerequisites.
- [ ] Backup and restore requirements (MariaDB logical dumps for WordPress/Keystone/Forgejo, Keystone state, tested restore).
- [ ] Rollback plan.
- [ ] Observability changes (probes, alerts, dashboards, logical_service, PostgreSQL retention, MariaDB coverage).
>>>>>>>> dev/adr-012-wordpress-oidc-mariadb:docs/architecture/adr/ADR-012-adopt-wordpress-as-the-default-web-application-and-keystone-oidc-as-the-servicehub-identity-provider.md
- [ ] Staged implementation plan (this ADR's Migration Plan).

**Implementation completion is separate from ADR acceptance.** Each migration stage produces its own commit and validation.

---

## Implementation Status

| Area | Status |
|---|---|
| ADR-012 architecture accepted | **DONE** (2026-12-03, 2026-12-04 correction) |
| WordPress default web application | **DONE** (`webappwpress` in `compose/webapp.yml`) |
| Confluence optional/stopped by default | **DONE** (`shared/confluence/compose.yml` rollback fragment) |
| WordPress on MariaDB with dedicated least-privilege account | **DONE** (`svc_wordpress`) |
| One-shot database provisioning (`webappwpressdbinit`) | **DONE** |
| WordPress health check (PHP + MariaDB + WP schema) | **DONE** |
| WordPress egress policy (`internet`) and hardening baseline | **DONE** |
| Keystone OIDC 3.1.0 pinned and image-managed | **DONE** |
| OIDC discovery and JWKS reachable and validated | **DONE** |
| RS256 and Authorization Code metadata present | **DONE** |
| WordPress/Keystone backup and isolated database restore tested | **DONE** |
| Automated owner-validation runbook (`scripts/keystone-check.sh`, `RUNBOOK-ADR-012-OWNER-VALIDATION.md`) | **DONE** |
| Interactive tests correctly marked as owner manual tests | **DONE** |

## Not Completed (Foundation Gaps)

| Area | Status |
|---|---|
| Owner interactive OIDC validation | PENDING |
| Final `email_verified` decision | PENDING |
| Security-suite consolidation (Wordfence vs. iThemes) | PENDING |
| Passkey/TOTP rollout | PENDING |
| Full fresh-container restore rehearsal | PENDING |
| Forgejo OIDC migration (identity only, DB stays PostgreSQL) | PENDING |
| oCIS OIDC compatibility validation and migration | PENDING |
| Authentik retirement | PENDING |
| Production deployment/cutover | PENDING |
| MariaDB observability implementation | PENDING |

---

## Rationale for Retaining PostgreSQL for Forgejo

The owner has directed that Forgejo remains on PostgreSQL because:

- Forgejo is already operating stably on PostgreSQL 16 with a dedicated database (`${SOURCECODE_DBNAME}`) and least-privilege credentials.
- Cross-engine database migration (PostgreSQL → MariaDB) creates data-integrity and rollback risk that is not justified for a <10-user deployment.
- The deployment has fewer than 10 users; there is no capacity-driven need to migrate database engines.
- Reducing one database engine does not justify adding a risky migration to the identity/web migration project — identity migration and database migration should not be coupled.
- PostgreSQL backup, observability (exporter, dashboard, alerts), and runbooks are already established and operational for Forgejo.
- PostgreSQL will remain the active database engine for Forgejo (and the AI platform outside the default OCI stack).

Future database-engine consolidation (migrating Forgejo to MariaDB, or WordPress to PostgreSQL) is explicitly deferred and would require a separate future ADR with its own discovery, risk analysis, and owner approval.

---

## Validation

This ADR has been reviewed against the Phase 1 discovery evidence, Phase 3/4 implementation evidence, and current repository state. It contains no client secrets, passwords, keys, runtime tokens, protected values, or fabricated compatibility claims. Runtime observations are dated and separated from target decisions.

---

## Owner Validation Runbook

The single authoritative owner validation checklist for this migration is:

> [`RUNBOOK-ADR-012-OWNER-VALIDATION`](../../operations/runbooks/ADR-012-OWNER-VALIDATION.md)

It records automated Phase 4 evidence, defines interactive owner tests, records the `email_verified` decision gate, and records the final owner acceptance decision. Forgejo and oCIS OIDC migration must not begin until the owner records acceptance in that runbook.
