---
project: ServiceHub
project_code: SVCHUB
document_type: ADR
document_id: ADR-012
title: Adopt WordPress and Keystone OIDC with MariaDB as the Sole Relational Database Engine
version: "1.1"
status: Accepted
decision_basis: Current Confluence homepage, Authentik IdP on PostgreSQL, Forgejo on PostgreSQL, stopped Forgejo/oCIS, running WordPress with Keystone OIDC on MariaDB
lifecycle_stage: Design
owner: George Li
maintainer: George Li
created: 2026-12-03
updated: 2026-12-03
approved_by: George Li (Project Owner, 2026-12-03)
approval_mode: Owner decision recorded before implementation (commit 1bf643d reviewed; ACCEPT ADR-012)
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

# ADR-012: Adopt WordPress and Keystone OIDC with MariaDB as the Sole Relational Database Engine

## Context

ServiceHub currently runs a dual-engine relational database architecture:

- **PostgreSQL** (`infrapgsql`) backs **Authentik** (identity), **Forgejo** (source control), and the AI platform (`aiserv`, outside default OCI scope).
- **MariaDB** (`inframariadb`) backs **WordPress** and **Keystone OIDC**.

Current default OCI deployment (per `docker-compose.yml` includes):

| Compose domain | Services | Database |
|---|---|---|
| `compose/infra.yml` | `infrapgsql`, `inframariadb`, `infraauth`, `infraauthwrk` | PostgreSQL + MariaDB |
| `compose/devops.yml` | `devopsforgejo` (depends on `infrapgsql`, `infraauth`) | PostgreSQL |
| `compose/webapp.yml` | `webappwpress` (modified, uncommitted), `webappocis`, `webappocisinit` | MariaDB (WordPress), PostgreSQL (oCIS via Authentik) |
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
- `compose/webapp.yml` has been modified (uncommitted) to define `webappwpress` as the default web application using MariaDB; Confluence is preserved in `shared/confluence/compose.yml` as an optional rollback fragment.
- The deployment workflow `.forgejo/workflows/61-deploy.yml` still targets `webappconf`.
- Egress policy, observability probes/alerts/dashboards, and documentation still reference Confluence and Authentik.
- Backup workflow dumps PostgreSQL databases explicitly; MariaDB/WordPress has no logical database dump, though the full `${APPS_DATA}` archive covers the WordPress volume.
- WordPress has no complete Compose healthcheck covering nginx, PHP-FPM, WordPress execution, and MariaDB connectivity.
- `DISALLOW_FILE_EDIT` is not set in `wp-config.php`.
- Overlapping WordPress security plugins (Wordfence + iThemes Security) are present; this is not an approved steady-state design.
- Forgejo is currently configured for PostgreSQL (`FORGEJO__database__DB_TYPE=postgres`) with a dedicated database `${SOURCECODE_DBNAME}` included in `POSTGRES_DATABASES`. Migration to MariaDB is required.
- The AI platform (`aiserv` in `compose/aiserv.yml`) uses PostgreSQL but is **outside** the default OCI deployment per ADR-009. This ADR covers only the default OCI stack.
- PostgreSQL exporter (`postgres.alloy`), PostgreSQL dashboard (`servicehub-database.json`), PostgreSQL alerts (`servicehub-postgresql-critical`), and PostgreSQL-specific runbook entries currently exist in the observability stack.

## Decision

We will:

1. Make **WordPress** the default ServiceHub web application (`webappwpress` in `compose/webapp.yml`), backed by MariaDB.
2. Stop **Confluence** by default; preserve it only as an optional rollback/alternative definition under `shared/confluence/compose.yml`.
3. Propose **Keystone OIDC** as the ServiceHub OIDC provider, running inside WordPress.
4. Migrate **Forgejo** and **oCIS** to Keystone OIDC clients individually, after per-application compatibility testing.
5. **Migrate Forgejo from PostgreSQL to MariaDB** as part of this architecture change.
6. Make **MariaDB the sole relational database engine** in the final default ServiceHub stack.
7. Retire **PostgreSQL** from the default stack after Forgejo migration, Authentik retirement, dependency removal, validation, owner acceptance, and a rollback period.
8. Retain **Authentik** in the deployment (stopped, data preserved) until both Forgejo and oCIS pass end-to-end OIDC validation, emergency local access is proven, backup/restore of Keystone material is tested, and the owner accepts the cutover.
9. Keep **Grafana** outside this migration (`TRUSTED_IP` + built-in auth).
10. Maintain **OCI APM disabled**, VictoriaMetrics retention at 90 days, VictoriaLogs at 30 days (per ADR-010).

Explicit target architecture:

```
WordPress + Keystone OIDC  -> MariaDB
Forgejo                    -> MariaDB
oCIS                       -> Keystone OIDC, subject to compatibility gate
Grafana                    -> TRUSTED_IP + built-in authentication
Confluence                 -> optional and stopped by default
Authentik                  -> retired from default stack after validation
PostgreSQL                 -> retired from default stack after migration and rollback gate
```

Constraints:

- Keystone OIDC in WordPress is the target IdP replacing Authentik.
- Forgejo is migrated from PostgreSQL to MariaDB.
- MariaDB is the only relational database engine required by the final default stack.
- PostgreSQL remains temporarily available only for migration safety and rollback.
- No PostgreSQL data or volume is deleted as part of the migration implementation.
- The MariaDB-only state cannot be claimed while any active default service, exporter, backup workflow, alert, dashboard, deployment workflow, or runbook still requires PostgreSQL.

## Alternatives Considered

| Option | Benefits | Drawbacks | Reason Not Chosen |
|---|---|---|---|
| **WordPress + Keystone OIDC + MariaDB-only (proposed)** | Single family site + IdP; one database engine; fewer containers; simpler mental model; leverages existing WordPress/MariaDB investment | WordPress becomes security/availability critical; Keystone OIDC less mature; cross-engine migration risk; shared MariaDB failure domain | Best fit for <10-user family deployment; owner intent |
| Retain and simplify Authentik + dual engines | Proven IdP; full OIDC/SAML/LDAP; no Forgejo migration risk | Server+worker+outpost overhead; separate PostgreSQL; incomplete Forgejo/oCIS integration; additional monitoring/alerting | Operational overhead not justified for <10 users |
| Keep Forgejo on PostgreSQL, WordPress on MariaDB | No cross-engine migration; stable known state | Two database engines in default stack; dual backup/monitoring/ops; two exporters; two dashboards; two alert sets | Contradicts single-engine simplification goal |
| Migrate WordPress to PostgreSQL instead | Single engine (PostgreSQL) | WordPress native on MySQL/MariaDB; Confluence already on PostgreSQL; MariaDB already running for WordPress; Keystone OIDC uses WP DB | WordPress/MariaDB is the natural pairing; less migration overall |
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
- Migrating Forgejo to MariaDB consolidates to a single relational engine, simplifying backup, monitoring, capacity planning, and operations.
- The migration is reversible: Authentik, Confluence, and PostgreSQL data/volumes are preserved; rollback is documented.
- Existing ServiceHub conventions (Compose domains, naming, egress, observability, backup) are preserved.

## Decision Drivers

- Fewer services and lower memory/operational overhead.
- Simplified family user management in WordPress.
- Single relational database engine (MariaDB).
- WordPress already acts as the main family site.
- Standards-based OIDC.
- Reversible migration with explicit gates.
- Existing ServiceHub deployment and governance conventions.
- Security and availability trade-offs acknowledged.

## Consequences

### Positive

- Fewer default containers (Confluence, Authentik server, Authentik worker, Authentik initialiser, PostgreSQL removed from default `docker compose up`).
- Single family user directory in WordPress; administrators manage users in one place.
- Single relational database engine (MariaDB) for WordPress/Keystone and Forgejo.
- Lower memory footprint and simpler backup/monitoring surface.
- Stale Authentik outpost/worker tasks and forward-auth middleware removed from active default path after retirement.
- PostgreSQL exporter, dashboard, alerts, and backup logic removed from default path after retirement.
- Simpler homepage architecture (PHP-FPM + nginx vs. Tomcat + Java).
- OIDC discovery, JWKS, and client management in WordPress admin UI.

### Negative

- WordPress becomes a **security-critical and availability-critical** component: a WordPress outage or compromise can block Forgejo and oCIS authentication.
- Keystone OIDC is less mature than Authentik/Keycloak/ZITADEL; fewer OIDC features, smaller community, less audit history.
- WordPress core/plugin/theme updates can disrupt SSO if not managed carefully.
- Backup and recovery scope expands: MariaDB logical dumps for WordPress/Keystone and Forgejo, Keystone client registrations, signing material, WordPress users/roles, security plugin config must all be covered and tested.
- oCIS compatibility may block final Authentik retirement (hard gate).
- Forgejo cross-engine migration introduces one-time data integrity risk.
- WordPress administrators must not automatically become Forgejo/oCIS administrators.
- Overlapping security plugins (Wordfence + iThemes) create operational ambiguity; one authoritative suite required.
- Shared MariaDB failure domain for WordPress/Keystone and Forgejo.

### Follow-up Obligations

- Fix nginx to allow OIDC discovery without weakening dot-file protection (path-specific rule).
- Implement complete WordPress healthcheck (nginx + PHP-FPM + WP execution + MariaDB).
- Add `DISALLOW_FILE_EDIT=true` and passkey/TOTP enforcement for all IdP users.
- Add separate MariaDB logical dumps to backup workflow for WordPress/Keystone and Forgejo.
- Update deployment workflow to deploy `webappwpress` instead of `webappconf`.
- Add `webappwpress internet` egress policy; evaluate restricted allowlist after measuring destinations.
- Migrate Alloy `logical_service` from `confluence` → `wordpress`.
- Replace Confluence probes/alerts with WordPress probes/alerts.
- Update dashboards, documentation, runbooks.
- Configure Forgejo Keystone OIDC client and validate.
- Configure oCIS Keystone OIDC client and validate (or block on incompatibility).
- Migrate Forgejo from PostgreSQL to MariaDB using a supported, validated method.
- Reconcile Forgejo data pre/post migration and run functional tests.
- Owner acceptance of Forgejo database migration and identity cutover.
- Stop Authentik without data deletion.
- Verify no active default PostgreSQL dependency remains.
- Stop PostgreSQL without data deletion.
- Remove PostgreSQL exporter, dashboard, alerts, and backup logic from default stack.
- Replace Database dashboard with MariaDB coverage.
- Document rollback procedures.

## Risks

| Risk | Mitigation |
|---|---|
| Keystone OIDC discovery blocked by nginx | Add path-specific nginx exception for `/wenisch-tech/keystone-oidc/.well-known/` before cutover |
| Keystone OIDC missing required oCIS claims | Hard gate: if oCIS cannot work with Keystone, Authentik remains; do not retire |
| WordPress compromise affects Forgejo/oCIS | Strong WordPress hardening (TOTP/passkeys, `DISALLOW_FILE_EDIT`, minimal plugins, security monitoring, tested restore) |
| WordPress upgrade/plugin update breaks SSO | Staged updates; test in staging; pin Keystone OIDC version in image; rollback image tag |
| MariaDB outage affects both site and identity | Monitor MariaDB health; alert on replication/connection failures; tested logical backup/restore |
| Forgejo/oCIS local admin access lost | Explicitly configure and test local break-glass accounts before disabling local auth |
| Overlapping WordPress security plugins | Owner selects single authoritative suite; remove the other |
| Backup lacks MariaDB logical dump | Add `mariadb-dump` step to backup workflow before cutover |
| Client secrets exposed | Store in runtime `.env`/secrets; never in Git, image layers, Compose, docs |
| **Cross-engine migration loss** (Forgejo PostgreSQL→MariaDB) | Supported migration method; rehearsal; maintenance window; reconciliation; preserved old database; application-level tests; rollback |
| **Collation/encoding differences** (Forgejo) | Validated `utf8mb4` charset/collation; test non-ASCII names, descriptions, issues, comments, filenames; schema/index validation |
| **Forgejo database cutover downtime** | Scheduled maintenance; write freeze; defined go/no-go gate; rollback time objective |
| **Single MariaDB failure domain** (WordPress + Forgejo) | Separate databases/users; resource monitoring; tested backups/restores; capacity alerts; connection isolation; documented recovery priority |
| **Premature PostgreSQL removal** | Explicit dependency inventory; retirement gate; preserved data and Compose rollback path; separate physical deletion approval |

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

- [ ] nginx permits the discovery path `/wenisch-tech/keystone-oidc/.well-known/openid-configuration` without weakening unrelated dot-file protection (path-specific `location` exception).
- [ ] Discovery returns the expected HTTPS issuer (`https://${WORKSPACE_DOMAIN}/wenisch-tech/keystone-oidc/`) and endpoints.
- [ ] JWKS is reachable and returns valid RSA keys.
- [ ] RS256 is advertised and verified by clients.
- [ ] Authorization, token, userinfo, and JWKS endpoints respond correctly.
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

## Forgejo PostgreSQL-to-MariaDB Migration Gate

This is a distinct, mandatory gate. The ADR explicitly rejects the assumption that PostgreSQL `pg_dump` can be imported directly into MariaDB.

### Compatibility Verification

Require confirmation against the exact deployed **Forgejo 16** release for:

- MariaDB/MySQL support (driver, configuration syntax).
- Supported MariaDB versions (currently MariaDB 11.8 in `inframariadb`).
- Character set and collation (`utf8mb4`).
- Migration tooling or application-level transfer process.
- Schema migration behaviour.
- Rollback compatibility.

Do not assume generic Gitea or newer Forgejo documentation applies unchanged.

### Database Target

Require:

- Dedicated MariaDB database for Forgejo (separate from WordPress/Keystone database).
- Dedicated least-privilege MariaDB user for Forgejo.
- Character set: `utf8mb4`.
- Collation: verified compatible with Forgejo 16 and deployed MariaDB 11.8.
- TLS/network boundary: repository-consistent internal database access (same `subnet` network).
- No hard-coded credentials; environment variables from protected runtime configuration.

### Migration Method

Require one of:

- An officially supported Forgejo application-level migration/export/import method.
- A tested database conversion process compatible with Forgejo 16.
- Another evidence-backed method approved during implementation discovery.

**Stop condition**: If no supported integrity-preserving method is available, the implementation phase stops with `FORGEJO POSTGRESQL-TO-MARIADB MIGRATION METHOD UNAVAILABLE`.

### Required Preservation

The migration must preserve and verify, where applicable:

- Users and authentication identities.
- Organisations and teams.
- Repositories and repository ownership.
- Issues, labels, milestones, comments, and attachments.
- Pull requests and review state.
- Releases and attachments.
- Webhooks and deploy keys.
- External authentication/OAuth source state.
- Actions workflows, runners, variables, secrets references, and job metadata.
- Packages, if used.
- LFS metadata and objects.
- Mirrors, if used.
- Application settings and version/schema state.

### Downtime and Cutover

Require:

- A maintenance window.
- Write quiescence or stopped Forgejo during final transfer.
- Final PostgreSQL backup before migration.
- Target MariaDB backup after migration.
- Configuration switch (`FORGEJO__database__DB_TYPE=mysql`, host, database, user, password).
- Health and functional tests.
- Owner acceptance before leaving the old database unused.

### Reconciliation

Require pre/post evidence such as:

- Schema/version state.
- Table and row counts for key domains.
- User, organisation, repository, issue, pull request, release, webhook, and Actions counts.
- Repository filesystem count and checks.
- LFS integrity where used.
- Git clone/fetch/push by HTTP and SSH.
- Login through local and OIDC paths.
- Webhook delivery.
- Actions execution.
- Backup and restore validation.

### Rollback

Require rollback to:

- Previous Forgejo configuration (`DB_TYPE=postgres`, PostgreSQL host/database/user).
- Preserved PostgreSQL service (`infrapgsql`).
- Preserved PostgreSQL Forgejo database.
- Unchanged repository/LFS files (mounted at `${APPS_DATA}/devops/forgejo/data`).

No PostgreSQL data deletion is allowed during the rollback period.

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

- [ ] Supported WordPress (current), PHP 8.3, nginx, MariaDB 11.8 versions.
- [ ] Minimal approved plugin/theme inventory documented; unused plugins removed.
- [ ] **One authoritative security suite** (Wordfence **or** iThemes Security, not both).
- [ ] Passkeys **or** TOTP enforced for all users with IdP access.
- [ ] At least two recovery methods for WordPress administrators.
- [ ] `DISALLOW_FILE_EDIT=true` in `wp-config.php`.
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
- **Deployment workflow**: `.forgejo/workflows/61-deploy.yml` must deploy `webappwpress` (not `webappconf`); `webappconf` handling becomes explicit and optional.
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

PostgreSQL-to-MariaDB migration for Forgejo:

```
devopsforgejo -> PostgreSQL
    ->
devopsforgejo -> MariaDB
```

Future implementation must update:

- **Alloy `logical_service` mappings**: `webappconf`→`confluence` becomes `webappwpress`→`wordpress` (container and Traefik label pipelines). `devopsforgejo` remains `forgejo`.
- **Logs and container selectors**: Replace `confluence` with `wordpress`.
- **Internal probes**: Replace `confluence` (`http://webappconf:8090/status`) with WordPress readiness endpoint (nginx + PHP-FPM + WP execution + MariaDB).
- **Public probes**: Replace `confluence-public` (`https://${WORKSPACE_DOMAIN}`) with WordPress HTTPS probe.
- **Alerts**: Replace `servicehub-confluence-critical` with `servicehub-wordpress-critical` targeting new probes.
- **PostgreSQL exporter** (`shared/grafana/alloy/postgres.alloy`): Remove or conditionally load only when PostgreSQL is active in the default stack.
- **PostgreSQL dashboard** (`servicehub-database.json`): Replace with MariaDB dashboard covering WordPress/Keystone and Forgejo databases.
- **PostgreSQL alert** (`servicehub-postgresql-critical`): Remove or archive.
- **Backup alerts/runbooks**: Update to reflect MariaDB logical dumps for WordPress/Keystone and Forgejo.
- **MariaDB metrics, health, capacity, connection, query, lock, and backup coverage**: Implement using a supported exporter or service metrics compatible with the repository's Alloy/VictoriaMetrics architecture.
- **Dashboards**: Applications and Overview dashboards present WordPress instead of Confluence; preserve UIDs/panel IDs where possible. Database dashboard transitions from PostgreSQL-only to accurate MariaDB coverage.
- **Documentation and runbooks**: Update `ARCHITECTURE.md`, `COMPONENT-CATALOGUE.md`, `DEPLOYMENT-ARCHITECTURE.md`, service guides, deployment runbook, backup/restore runbook.
- **Historical data**: Confluence, Authentik, and PostgreSQL telemetry retained until normal 30-day log / 90-day metric retention expires.

Any unavailable MariaDB metric must be documented rather than simulated.

### MariaDB Dashboard Target Coverage

The replacement Database dashboard should cover:

- Availability (up/down, connection test).
- Connections (current, max, by state where available).
- Database size (per database where available).
- Query/statement health (slow queries, errors where safely available).
- Buffer/cache indicators (InnoDB buffer pool hit ratio, etc.).
- Locks/deadlocks.
- Temporary objects/bytes where available.
- Replication only if configured.
- Backup success and age.
- Storage growth.

## Backup and Restore Consequences

Required additions:

- **Separate logical MariaDB dumps** for WordPress/Keystone (`svchub_workspace`) and Forgejo (dedicated database) using `mariadb-dump` on schedule.
- **Final PostgreSQL dump** before Forgejo cutover (preserved for rollback).
- Retention and integrity checks for both MariaDB dumps.
- Protected backup of runtime configuration and OIDC secrets.
- Forgejo repository and LFS filesystem backups (covered by full `${APPS_DATA}` archive; verify).
- Tested MariaDB restoration of WordPress/Keystone.
- Tested MariaDB restoration of Forgejo.
- Application validation after restore (login, repositories, Actions, OIDC).
- Preservation of PostgreSQL backup/data during the rollback period.

**A full `${APPS_DATA}` filesystem archive is not a substitute for application-consistent MariaDB logical backups.**

## Migration Plan

Required sequence:

1. **Accept ADR-012** (this document).
2. **Complete WordPress default deployment integration**:
   - Update `.forgejo/workflows/61-deploy.yml` for `webappwpress`.
   - Add `webappwpress internet` to `scripts/egress-policies.conf`.
   - Implement complete WordPress healthcheck.
   - Add `DISALLOW_FILE_EDIT=true` (image or runtime).
3. **Harden WordPress and choose one security suite**.
4. **Fix and validate Keystone OIDC discovery/JWKS/endpoints**:
   - nginx path-specific exception for `/wenisch-tech/keystone-oidc/.well-known/`.
   - Validate discovery, JWKS, endpoints, RS256.
   - Pin Keystone OIDC version in image (reproducible).
5. **Establish MariaDB logical backups and tested WordPress/Keystone restore**:
   - Add MariaDB logical dump for `svchub_workspace` to backup workflow.
   - Test restore of MariaDB + WordPress + Keystone.
6. **Inventory Forgejo PostgreSQL state and select the supported migration method**.
7. **Perform a non-production/rehearsal Forgejo PostgreSQL-to-MariaDB migration**.
8. **Reconcile data and run Forgejo functional tests**.
9. **Configure and test Forgejo Keystone OIDC**.
10. **Configure and test oCIS Keystone OIDC**.
11. **Stop if the oCIS compatibility gate fails**.
12. **Schedule the final Forgejo database maintenance window**.
13. **Create final PostgreSQL backup and migrate Forgejo to MariaDB**:
    - Stop Forgejo.
    - Dump PostgreSQL.
    - Convert/import to MariaDB (dedicated database/user).
    - Update Forgejo config to MariaDB.
    - Start Forgejo.
14. **Validate Forgejo database, repositories, LFS, Git protocols, webhooks, Actions, and OIDC**.
15. **Obtain owner acceptance**.
16. **Stop Authentik without deleting its data**: `docker compose stop infraauth infraauthwrk infraauthinit`; preserve volumes, DB, secrets.
17. **Verify no active default PostgreSQL dependency remains**.
18. **Stop PostgreSQL without deleting its data**: `docker compose stop infrapgsql`; preserve volumes, DB.
19. **Observe the owner-approved rollback window**.
20. **Remove Authentik and PostgreSQL from the default deployment** in a later controlled phase.
21. **Defer physical identity/database data deletion** to a separate owner-approved task.
22. **Keep optional Confluence rollback documented**.

## Rollback

Conceptual rollback steps (to be detailed in runbook):

- Re-enable Authentik services: `docker compose up -d infraauthinit infraauth infraauthwrk`.
- Restore prior Forgejo/oCIS issuer/client configuration from protected runtime configuration (`.env`/secrets).
- Restore previous secrets from protected runtime configuration.
- Restore ForgeJo to PostgreSQL: restore PostgreSQL dump to `infrapgsql`, revert ForgeJo config to `DB_TYPE=postgres`, start `infrapgsql` and `devopsforgejo`.
- Restore Confluence only if homepage rollback is required: include `shared/confluence/compose.yml` in place of `compose/webapp.yml`.
- Preserve all databases and volumes (no `docker compose down -v`, no identity data deletion).
- Update deployment workflow to deploy `webappconf` if Confluence restored.
- Re-enable Authentik probes/alerts/egress/documentation.
- Re-enable PostgreSQL exporter, dashboard, alerts if PostgreSQL restored.

## Alternatives Considered

See **Alternatives Considered** table above.

WordPress + Keystone OIDC with MariaDB-only is proposed for this small deployment because it consolidates the family site and identity into one application the owner already manages, reducing container count and operational surface. The trade-off is greater coupling, lower IdP maturity compared to a dedicated IdP (Authentik/Keycloak/ZITADEL), and a one-time cross-engine migration risk for Forgejo. This is accepted given the <10-user context and reversible design with explicit gates.

The MariaDB-only direction is chosen over dual-engine operation because it eliminates the second database engine's backup, monitoring, capacity planning, and operational overhead — a meaningful simplification for a <10-user deployment. The shared MariaDB failure domain is acknowledged and mitigated by separate databases/users, monitoring, and tested restores.

## Deferred Items

Explicitly deferred (require separate owner decision):

- Final WordPress security plugin/edition selection (Wordfence vs. iThemes Security vs. other).
- Permanent passkey/TOTP enforcement policy details (rollout timeline, exceptions).
- Authentik data deletion date (after rollback period expires).
- Confluence data deletion/archive date.
- Final WordPress restricted egress allowlist (after destination measurement).
- Production cutover date.
- Any OCI APM enablement.
- Physical PostgreSQL data/volume deletion date.
- Final PostgreSQL archive retention.
- Exact Forgejo cross-engine migration method until implementation discovery validates it.
- Final MariaDB monitoring/exporter selection if not yet approved.
- Final MariaDB capacity thresholds.
- Production database cutover date.

## Acceptance Criteria

ADR-012 moves from **Proposed** to **Accepted** only when the owner approves:

- [ ] Architecture and risks as documented.
- [ ] WordPress plus Keystone OIDC as the target IdP.
- [ ] Forgejo migration from PostgreSQL to MariaDB.
- [ ] MariaDB as the sole final relational engine.
- [ ] The cross-engine migration discovery and rehearsal requirement.
- [ ] Data reconciliation and application test requirements.
- [ ] The PostgreSQL retirement gate.
- [ ] MariaDB logical backup and tested restore requirements.
- [ ] Preservation and rollback of PostgreSQL data.
- [ ] MariaDB observability replacement plan.
- [ ] Forgejo compatibility plan and test approach.
- [ ] oCIS compatibility gate and hard-stop condition.
- [ ] WordPress hardening prerequisites.
- [ ] Backup and restore requirements (MariaDB logical dumps for WordPress/Keystone and ForgeJo, Keystone state, tested restore).
- [ ] Rollback plan.
- [ ] Observability changes (probes, alerts, dashboards, logical_service, PostgreSQL removal, MariaDB coverage).
- [ ] Staged implementation plan (this ADR's Migration Plan).

**Implementation completion is separate from ADR acceptance.** Each migration stage produces its own commit and validation.

---

## Validation

This ADR has been reviewed against the Phase 1 discovery evidence and current repository state. It contains no client secrets, passwords, keys, runtime tokens, protected values, or fabricated compatibility claims. Runtime observations are dated and separated from target decisions.

## Owner Validation Runbook

The single authoritative owner validation checklist for this migration is:

> [`RUNBOOK-ADR-012-OWNER-VALIDATION`](../../operations/runbooks/ADR-012-OWNER-VALIDATION.md)

It records automated Phase 4 evidence, defines interactive owner tests, records the `email_verified` decision gate, and records the final owner acceptance decision. Forgejo and oCIS migration must not begin until the owner records acceptance in that runbook.