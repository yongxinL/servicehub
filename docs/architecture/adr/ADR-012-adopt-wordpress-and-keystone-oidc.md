---
project: ServiceHub
project_code: SVCHUB
document_type: ADR
document_id: ADR-012
title: Adopt WordPress as the Default Web Application and Keystone OIDC as the ServiceHub Identity Provider
version: "1.0"
status: Proposed
decision_basis: Current Confluence homepage, Authentik IdP, stopped Forgejo/oCIS, running WordPress with Keystone OIDC installed
lifecycle_stage: Design
owner: George Li
maintainer: George Li
created: 2026-12-03
updated: 2026-12-03
tags:
  - servicehub
  - architecture
  - identity
  - wordpress
  - keystone-oidc
  - authentik
  - confluence
related_documents:
  - ARCHITECTURE
  - ADR-002
  - ADR-004
  - ADR-008
  - ADR-009
  - ADR-010
  - DEPLOYMENT-ARCHITECTURE
  - MONITORING-ALERTING
  - BACKUP-RESTORE
---

# ADR-012: Adopt WordPress as the Default Web Application and Keystone OIDC as the ServiceHub Identity Provider

## Context

ServiceHub currently runs:

- **Confluence** (`webappconf`) as the default homepage on PostgreSQL, protected by Traefik with `secure-chain` middleware and compression, with restricted egress policy.
- **Authentik** (`infraauth`, `infraauthwrk`) as the central OIDC identity provider with PostgreSQL, worker, forward-auth middleware, and outpost capabilities.
- **Forgejo** (`devopsforgejo`) on PostgreSQL with local authentication only — OIDC explicitly disabled.
- **oCIS** (`webappocis`) configured for Authentik OIDC but currently stopped.
- **Grafana** protected by `TRUSTED_IP` plus built-in authentication.

Runtime state as of 2026-12-03:

| Service | Status | Notes |
|---------|--------|-------|
| `webappwpress` | Running | WordPress + Keystone OIDC v3.1.0, BuddyBoss, Wordfence, iThemes Security |
| `inframariadb` | Running (healthy) | Database `svchub_workspace` with WP + Keystone tables |
| `routetraefik` | Running (healthy) | Edge routing |
| `devopsforgejo` | Stopped | Forgejo 16, OIDC disabled |
| `webappocis` | Stopped | oCIS 8.2.0, configured for Authentik OIDC |
| `infraauth`/`infraauthwrk` | Stopped | Authentik 2026.8 |
| Observability stack | Stopped | Alloy, VictoriaMetrics, VictoriaLogs, Grafana |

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

## Decision

We will:

1. Make **WordPress** the default ServiceHub web application (`webappwpress` in `compose/webapp.yml`), backed by MariaDB.
2. Stop **Confluence** by default; preserve it only as an optional rollback/alternative definition under `shared/confluence/compose.yml`.
3. Propose **Keystone OIDC** as the ServiceHub OIDC provider, running inside WordPress.
4. Migrate **Forgejo** and **oCIS** to Keystone OIDC clients individually, after per-application compatibility testing.
5. Retain **Authentik** in the deployment (stopped, data preserved) until both Forgejo and oCIS pass end-to-end OIDC validation, emergency local access is proven, backup/restore of Keystone material is tested, and the owner accepts the cutover.
6. Keep **Grafana** outside this migration (`TRUSTED_IP` + built-in auth).
7. Maintain **OCI APM disabled**, VictoriaMetrics retention at 90 days, VictoriaLogs at 30 days (per ADR-010).

## Alternatives Considered

| Option | Benefits | Drawbacks | Reason Not Chosen |
|--------|----------|-----------|-------------------|
| **WordPress + Keystone OIDC (proposed)** | Single family site + IdP; fewer containers; simpler mental model; leverages existing WordPress investment | WordPress becomes security/availability critical; Keystone OIDC less mature than dedicated IdPs; plugin/upgrade coupling | Best fit for <10-user family deployment; owner intent |
| Retain and simplify Authentik | Proven IdP; full OIDC/SAML/LDAP; dedicated security focus | Server+worker+outpost overhead; separate PostgreSQL; incomplete Forgejo/oCIS integration; additional monitoring/alerting | Operational overhead not justified for <10 users |
| Pocket ID | Simple, Go-based, OIDC-only | Early project; no WordPress integration; separate container | Not integrated with family site |
| Direct Microsoft Entra ID | Enterprise-grade; managed | Vendor lock-in; cost; external dependency | Conflicts with self-hosted philosophy |
| Keycloak / ZITADEL | Full-featured IdPs | Additional Java/Go containers; operational complexity; separate DBs | Overhead not justified |
| Local application authentication only | Zero IdP complexity | No SSO; duplicated accounts; no central MFA/policy | Doesn't meet Forgejo/oCIS OIDC requirement |
| Do nothing (keep Confluence + Authentik) | Stable known state | Confluence resource heavy; Authentik overhead; two identity systems; no family site integration | Owner has decided to replace |

## Rationale

The chosen option satisfies the context because:

- WordPress already serves as the main family site; making it the canonical homepage and user directory eliminates a separate CMS.
- Keystone OIDC runs inside WordPress, avoiding a dedicated IdP container, database, and monitoring surface.
- Fewer active containers (Confluence + Authentik server/worker removed from default) reduces memory and operational overhead.
- OIDC is a standard protocol; Forgejo and oCIS both support external OIDC providers.
- The migration is reversible: Authentik and Confluence data/volumes are preserved; rollback is documented.
- Existing ServiceHub conventions (Compose domains, naming, egress, observability, backup) are preserved.

## Consequences

### Positive

- Fewer default containers (Confluence, Authentik server, Authentik worker, Authentik initialiser removed from default `docker compose up`).
- Single family user directory in WordPress; administrators manage users in one place.
- Lower memory footprint and simpler backup surface.
- Stale Authentik outpost/worker tasks and forward-auth middleware removed from active default path after retirement.
- Simpler homepage architecture (PHP-FPM + nginx vs. Tomcat + Java).
- OIDC discovery, JWKS, and client management in WordPress admin UI.

### Negative

- WordPress becomes a **security-critical and availability-critical** component: a WordPress outage or compromise can block Forgejo and oCIS authentication.
- Keystone OIDC is less mature than Authentik/Keycloak/ZITADEL; fewer OIDC features, smaller community, less audit history.
- WordPress core/plugin/theme updates can disrupt SSO if not managed carefully.
- Backup and recovery scope expands: MariaDB logical dumps, Keystone client registrations, signing material, WordPress users/roles, security plugin config must all be covered and tested.
- oCIS compatibility may block final Authentik retirement (hard gate).
- WordPress administrators must not automatically become Forgejo/oCIS administrators.
- Overlapping security plugins (Wordfence + iThemes) create operational ambiguity; one authoritative suite required.

### Follow-up Obligations

- Fix nginx to allow OIDC discovery without weakening dot-file protection (path-specific rule).
- Implement complete WordPress healthcheck (nginx + PHP-FPM + WP execution + MariaDB).
- Add `DISALLOW_FILE_EDIT=true` and passkey/TOTP enforcement for all IdP users.
- Add MariaDB logical dump to backup workflow.
- Update deployment workflow to deploy `webappwpress` instead of `webappconf`.
- Add `webappwpress internet` egress policy; evaluate restricted allowlist after measuring destinations.
- Migrate Alloy `logical_service` from `confluence` → `wordpress`.
- Replace Confluence probes/alerts with WordPress probes/alerts.
- Update dashboards, documentation, runbooks.
- Configure Forgejo Keystone OIDC client and validate.
- Configure oCIS Keystone OIDC client and validate (or block on incompatibility).
- Owner acceptance of identity cutover.
- Stop Authentik without data deletion.
- Document rollback procedures.

## Risks

| Risk | Mitigation |
|------|------------|
| Keystone OIDC discovery blocked by nginx | Add path-specific nginx exception for `/wenisch-tech/keystone-oidc/.well-known/` before cutover |
| Keystone OIDC missing required oCIS claims | Hard gate: if oCIS cannot work with Keystone, Authentik remains; do not retire |
| WordPress compromise affects Forgejo/oCIS | Strong WordPress hardening (TOTP/passkeys, `DISALLOW_FILE_EDIT`, minimal plugins, security monitoring, tested restore) |
| WordPress upgrade/plugin update breaks SSO | Staged updates; test in staging; pin Keystone OIDC version in image; rollback image tag |
| MariaDB outage affects both site and identity | Monitor MariaDB health; alert on replication/connection failures; tested logical backup/restore |
| Forgejo/oCIS local admin access lost | Explicitly configure and test local break-glass accounts before disabling local auth |
| Overlapping WordPress security plugins | Owner selects single authoritative suite; remove the other |
| Backup lacks MariaDB logical dump | Add `mariadb-dump` step to backup workflow before cutover |
| Client secrets exposed | Store in runtime `.env`/secrets; never in Git, image layers, Compose, docs |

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
|-------|--------------|-------------------|
| `sub` | Stable subject identifier (WordPress user ID as string) | Must be stable across WordPress updates; test rename/delete scenarios |
| `preferred_username` | WordPress login username | Must be unique in Forgejo/oCIS; collision handling required |
| `name` | Display name | Optional |
| `email` | Primary email; used for account linking | Must be verified (`email_verified=true`); collision handling |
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

Future implementation must update:

- **Alloy `logical_service` mappings**: `webappconf`→`confluence` becomes `webappwpress`→`wordpress` (container and Traefik label pipelines).
- **Logs and container selectors**: Replace `confluence` with `wordpress`.
- **Internal probes**: Replace `confluence` (`http://webappconf:8090/status`) with WordPress readiness endpoint (nginx + PHP-FPM + WP execution + MariaDB).
- **Public probes**: Replace `confluence-public` (`https://${WORKSPACE_DOMAIN}`) with WordPress HTTPS probe.
- **Alerts**: Replace `servicehub-confluence-critical` with `servicehub-wordpress-critical` targeting new probes.
- **Dashboards**: Applications and Overview dashboards present WordPress instead of Confluence; preserve UIDs/panel IDs where possible.
- **Documentation and runbooks**: Update `ARCHITECTURE.md`, `COMPONENT-CATALOGUE.md`, `DEPLOYMENT-ARCHITECTURE.md`, service guides, deployment runbook, backup/restore runbook.
- **Historical data**: Confluence and Authentik telemetry retained until normal 30-day log / 90-day metric retention expires.

## Backup and Restore Consequences

Required additions:

- **Explicit MariaDB logical dumps** (not only full `${APPS_DATA}` archive) using `mariadb-dump` on schedule.
- **WordPress files and uploads** (covered by full archive; verify).
- **Plugin/theme inventory** or image reproducibility (pinned tags, build args).
- **Keystone tables**: `wp_oidc_clients`, `wp_oidc_tokens`, `wp_oidc_auth_codes`.
- **Signing keys/options** (Keystone key material in WP database/options).
- **WordPress users and roles**.
- **Security plugin configuration**.
- **Runtime configuration and secrets** through existing protected backup process (`.env`, `egress-policies.conf`).
- **Tested restoration** of MariaDB + WordPress + Keystone state as a unit.
- **Authentik and Confluence data retained** during rollback period (no `docker compose down -v`, no identity data deletion).

A full `${APPS_DATA}` archive is **not a substitute** for application-consistent MariaDB logical backups.

## Migration Plan

Stages:

1. **Approve ADR-012** (this document).
2. **Complete WordPress default deployment integration**:
   - Update `.forgejo/workflows/61-deploy.yml` for `webappwpress`.
   - Add `webappwpress internet` to `scripts/egress-policies.conf`.
   - Implement complete WordPress healthcheck.
   - Add `DISALLOW_FILE_EDIT=true` (image or runtime).
3. **Fix discovery endpoint and validate Keystone**:
   - nginx path-specific exception for `/wenisch-tech/keystone-oidc/.well-known/`.
   - Validate discovery, JWKS, endpoints, RS256.
   - Pin Keystone OIDC version in image (reproducible).
4. **Establish database and WordPress backup/restore**:
   - Add MariaDB logical dump to backup workflow.
   - Test restore of MariaDB + WordPress + Keystone.
5. **Configure Forgejo client and test**:
   - Create Keystone client for Forgejo.
   - Configure Forgejo `[openid]` with exact callback, discovery, scopes.
   - Test all Forgejo compatibility gate items.
6. **Configure oCIS client and test**:
   - Create Keystone client for oCIS.
   - Configure oCIS OIDC env vars.
   - Test all oCIS compatibility gate items.
   - **If blocked**: stop, report, retain Authentik.
7. **Owner visual/functional acceptance** of both OIDC logins.
8. **Stop Authentik without deleting data**: `docker compose stop infraauth infraauthwrk infraauthinit`; preserve volumes, DB, secrets.
9. **Observe for owner-approved rollback period**.
10. **Remove Authentik from default deployment** in a later accepted phase (separate ADR or amendment).
11. **Keep optional Confluence rollback documented**.
12. **Defer physical data deletion** to a separate owner-approved task.

## Rollback

Conceptual rollback steps (to be detailed in runbook):

- Re-enable Authentik services: `docker compose up -d infraauthinit infraauth infraauthwrk`.
- Restore prior Forgejo/oCIS issuer/client configuration from protected runtime configuration (`.env`/secrets).
- Restore previous secrets from protected runtime configuration.
- Restore Confluence only if homepage rollback is required: include `shared/confluence/compose.yml` in place of `compose/webapp.yml`.
- Preserve all databases and volumes (no `docker compose down -v`, no identity data deletion).
- Update deployment workflow to deploy `webappconf` if Confluence restored.
- Re-enable Authentik probes/alerts/egress/documentation.

## Alternatives Considered

See **Alternatives Considered** table above.

WordPress + Keystone OIDC is proposed for this small deployment because it consolidates the family site and identity into one application the owner already manages, reducing container count and operational surface. The trade-off is greater coupling and lower IdP maturity compared to a dedicated IdP (Authentik/Keycloak/ZITADEL). This is accepted given the <10-user context and reversible design.

## Deferred Items

Explicitly deferred (require separate owner decision):

- Final WordPress security plugin/edition selection (Wordfence vs. iThemes Security vs. other).
- Permanent passkey/TOTP enforcement policy details (rollout timeline, exceptions).
- Authentik data deletion date (after rollback period expires).
- Confluence data deletion/archive date.
- Final WordPress restricted egress allowlist (after destination measurement).
- Production cutover date.
- Any OCI APM enablement.

## Acceptance Criteria

ADR-012 moves from **Proposed** to **Accepted** only when the owner approves:

- [ ] Architecture and risks as documented.
- [ ] Forgejo compatibility plan and test approach.
- [ ] oCIS compatibility gate and hard-stop condition.
- [ ] WordPress hardening prerequisites.
- [ ] Backup and restore requirements (MariaDB logical dump, Keystone state, tested restore).
- [ ] Rollback plan.
- [ ] Observability changes (probes, alerts, dashboards, logical_service).
- [ ] Staged implementation plan (this ADR's Migration Plan).

**Implementation completion is separate from ADR acceptance.** Each migration stage produces its own commit and validation.

---

## Validation

This ADR has been reviewed against the Phase 1 discovery evidence and current repository state. It contains no client secrets, passwords, keys, runtime tokens, protected values, or fabricated compatibility claims.