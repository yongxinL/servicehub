---
project: ServiceHub
project_code: SVCHUB
document_type: RUNBOOK
document_id: RUNBOOK-ADR-012-OWNER-VALIDATION
title: ADR-012 Owner Validation Checklist — WordPress and Keystone OIDC Migration
<<<<<<< HEAD
version: "1.1"
=======
version: "1.0"
>>>>>>> dev/adr-012-wordpress-oidc-mariadb
status: Planned
lifecycle_stage: Operations
owner: George Li
maintainer: George Li
created: 2026-12-03
<<<<<<< HEAD
updated: 2026-12-04
=======
updated: 2026-12-03
>>>>>>> dev/adr-012-wordpress-oidc-mariadb
tags:
  - servicehub
  - runbook
  - identity
  - wordpress
  - keystone-oidc
  - adr-012
  - owner-review
related_documents:
  - ADR-012
  - DEPLOYMENT
  - MONITORING-ALERTING
  - BACKUP-RESTORE
  - docs/operations/services/wordpress.md
  - docs/operations/services/forgejo.md
  - docs/operations/services/owncloud.md
---

# ADR-012 Owner Validation Checklist — WordPress and Keystone OIDC Migration

## Purpose

This runbook is the single authoritative owner validation checklist for the ADR-012 migration:

<<<<<<< HEAD
> **WordPress as the default ServiceHub homepage, Keystone OIDC as the proposed identity provider, MariaDB for WordPress/Keystone, PostgreSQL for Forgejo.**
=======
> **WordPress as the default ServiceHub homepage, Keystone OIDC as the proposed identity provider, MariaDB for WordPress/Keystone, PostgreSQL retained for Forgejo.**
>>>>>>> dev/adr-012-wordpress-oidc-mariadb

It records the automated Phase 4 evidence already obtained and defines the interactive owner tests required before Forgejo or oCIS OIDC cutover.

---

## Phase Status

| Phase | Status | Meaning |
|-------|--------|---------|
| Automated container and provider readiness | **COMPLETE** | All Phase 1–4 automated work finished and committed. |
| Owner interactive identity validation | **PENDING** | Interactive WordPress/Keystone tests must be performed by the owner. |
| Relying-party migration authorisation | **NOT GRANTED** | Forgejo and oCIS OIDC migration must not begin until owner acceptance is recorded below. |

**Overall closure:**

```text
PHASE 4 AUTOMATED READINESS CLOSED — OWNER MANUAL VALIDATION PENDING
```

This runbook closes the automated Phase 4 scope **without** authorising Forgejo or oCIS cutover.

---

<<<<<<< HEAD
## Merge Status

The ADR-012 foundation is ready for merge as a staged foundation. Relying-party cutovers are separate phases.

```text
ADR-012 FOUNDATION READY FOR MERGE
OWNER MANUAL IDENTITY VALIDATION AND RELYING-PARTY CUTOVERS REMAIN OPEN
```

The owner may merge the foundation without authorising relying-party cutover.

---

=======
>>>>>>> dev/adr-012-wordpress-oidc-mariadb
## Record of Automated Phase 4 Evidence

The following automated validations have been completed and recorded in the commit history. They are **not** re-tests for the owner; they are the evidence baseline.

### Keystone OIDC Discovery and JWKS

| Item | Automated Result | Reference |
|------|------------------|-----------|
| Discovery endpoint reachable | ✅ HTTP 200 via exact path `/wenisch-tech/keystone-oidc/.well-known/openid-configuration` | `scripts/keystone-check.sh` |
| Nginx exception is path-specific | ✅ Only `/wenisch-tech/keystone-oidc/.well-known/openid-configuration` allowed; all other dot-prefixed paths blocked (`.env`, `.git/config`, `.htaccess`, `.well-known/acme-challenge`, plugin `.env` files) | `shared/wordpress/etc/nginx/http.d/00-common.inc` |
| Discovery JSON valid | ✅ | `scripts/keystone-check.sh` |
| Issuer and endpoints use expected HTTPS hostname | ✅ All endpoints on `https://www.onelijia.local/...` (no localhost, private IPs, or HTTP) | `scripts/keystone-check.sh` |
| Authorization Code flow advertised | ✅ `response_types_supported: ["code"]` | Discovery document |
| Refresh-token grant advertised | ✅ `grant_types_supported: ["authorization_code", "refresh_token"]` | Discovery document |
| RS256 is the only advertised ID-token signing algorithm | ✅ `id_token_signing_alg_values_supported: ["RS256"]` | Discovery document |
| PKCE S256 and plain advertised | ✅ `code_challenge_methods_supported: ["S256", "plain"]` | Discovery document; ServiceHub design must use S256 only |
| End-session endpoint advertised | **NOT PRESENT** — RP-initiated logout via this URL not supported | Discovery document |

### JWKS Validation

| Item | Automated Result |
|------|------------------|
| JWKS reachable | ✅ HTTP 200 at `/wenisch-tech/keystone-oidc/oauth/jwks` |
| JWKS contains usable RSA/RS256 signing key | ✅ `kty: RSA`, `alg: RS256`, `use: sig`, stable `kid: e1fafc476e5f85ad` |

### Supported Claims (Observed)

```text
sub
iss
aud
iat
exp
name
given_name
family_name
preferred_username
email
email_verified
roles
```

### Known Limitation — `email_verified`

> **Keystone OIDC 3.1.0 reports `email_verified=true` when the `email` scope is requested; it does not consult an independent WordPress email-verification state.**

This is **not** validated email ownership. It is a plugin behaviour the owner must decide how to handle (see Owner Decision F).

### Automated Flow Tests (curl-level, no secrets)

| Test | Automated Result |
|------|------------------|
| Unauthenticated authorize with valid client + registered redirect → redirects to `wp-login.php` | ✅ |
| Invalid client_id rejected | ✅ HTTP 400 `{"error":"invalid_client"}` |
| Unregistered redirect_uri rejected | ✅ HTTP 400 |
| Wildcard redirect_uri rejected | ✅ HTTP 400 |
| PKCE S256 accepted at authorize endpoint | ✅ |

### Keystone Plugin Installation

| Property | Value |
|----------|-------|
| Version | 3.1.0 (image-managed) |
| Source | Official GitHub release `v3.1.0` |
| SHA256 | `c866b56119da31cfab8653b2d047f36e2327e1213289992acb742e3c6fbf60d7` |
| Installation model | Image-managed, version-pinned (`ARG KEYSTONE_OIDC_VERSION=3.1.0`, `ARG KEYSTONE_OIDC_SHA256=...`) |
| Upgrade/rollback | Bump/revert `ARG` values and rebuild image |

### WordPress Hardening (Automated Baseline)

| Control | Status |
|---------|--------|
| `DISALLOW_FILE_EDIT=true` | Effective (via `WORDPRESS_CONFIG_EXTRA`) |
| Self-registration disabled | `users_can_register=0` |
| HTTPS mandatory | Traefik terminates TLS |
| PHP execution in uploads blocked | nginx `deny all` on `/wp-content/uploads/.*\.php$` |
| Dotfiles remain blocked | nginx `location ~ /\.` denies all other dot-prefixed paths |
<<<<<<< HEAD
| Dedicated WordPress MariaDB account | `svc_wordpress` (least-privilege grants only) |
| MariaDB admin credentials absent from WordPress container | `DB_ADMIN_*` not in `webappwpress` environment |
| Health check validates PHP + MariaDB + WP schema | `php /usr/local/bin/healthcheck.php` |
| WordPress egress supports update endpoints | `internet` policy allows `api.wordpress.org`, `downloads.wordpress.org` |

=======
| XML-RPC blocked | nginx `location = /xmlrpc.php { deny all; }` |
| WordPress uses existing MariaDB admin account | `DB_ADMIN_USER`/`DB_ADMIN_PASSWORD` from runtime `.env` |
| Health check validates PHP + MariaDB + WP schema | `php /usr/local/bin/healthcheck.php` |
| WordPress egress supports update endpoints | `internet` policy allows `api.wordpress.org`, `downloads.wordpress.org` |

### Web-Access Hardening (this task)

| Control | Status |
|---------|--------|
| WordPress/Keystone public access (no IP allowlist, no Basic Auth) | Intact — owner decision; verified by `scripts/keystone-check.sh` |
| WordPress login rate limit | Traefik `wp-login-ratelimit` 5/s burst 15 on `/wp-login.php*` |
| Keystone token endpoint rate limit | Traefik `keystone-token-ratelimit` 10/s burst 20 on `/oauth/token` |
| Grafana login rate limit | Traefik `grafana-login-ratelimit` 5/s burst 15 on `/login` (behind `grafana-allowlist`) |
| Traefik dashboard auth rate limit | Traefik `dashboard-auth-ratelimit` 5/s burst 10 (behind IP allowlist + Basic Auth) |
| 9Router API rate limit | Traefik `routeniner-api-ratelimit` 100/min burst 30 on `/v1` (no allowlist, no Basic Auth) |
| 9Router UI rate limit | Traefik `routeniner-ui-ratelimit` 5/s burst 10 (behind IP allowlist + Basic Auth) |
| Grafana strong password policy | `GF_AUTH_BASIC_PASSWORD_POLICY=true` (min 12 chars, upper/lower/number/special for new/changed) |
| Security headers (Traefik `secure-headers`) | HSTS 180d, nosniff, strict-origin-when-cross-origin, SAMEORIGIN, restrictive Permissions-Policy; no `includeSubDomains` |
| CSP | Deferred — no report collector |
| WordPress admin IP restriction | Pattern exists (`wp-admin-allowlist`), **disabled by default**; do not enable without testing |
| Docker log rotation | All services: `json-file` 10 MB × 5 files |
| Container grace period | WordPress, Grafana, Traefik, MariaDB: `stop_grace_period: 60s` |
| Request size limit | Keystone token endpoint: 64 KB at nginx; WordPress login inherits global 768 MB (residual risk, documented) |
| Client-IP source | Direct remote address (Internet -> Traefik; no upstream proxy, no X-Forwarded-For trust) |

>>>>>>> dev/adr-012-wordpress-oidc-mariadb
### Security Suite Status

> **Wordfence Free is the recommended pilot suite.**
>
> iThemes Security Pro remains active until the owner confirms that no user depends on its WebAuthn/passkey or passwordless-login features.

Both suites currently active with overlapping login controls. Do not claim consolidation is complete.

### Backup and Restore Evidence

| Item | Result |
|------|--------|
| MariaDB logical dump | Succeeded (1.7 MB, 88 tables) |
| Isolated database restore rehearsal | ✅ 88 tables, 2 Keystone clients, 1 user restored into isolated DB |
| Active database untouched | Verified before and after rehearsal |
| Full fresh-container restore | **Owner/manual** — not yet performed |

---

## Owner Manual Validation Checklist

Use one row per test. Mark each row when complete.

| Test | Expected Result | Actual Result | Date | Owner Decision | Evidence/Reference |
|------|-----------------|---------------|------|----------------|---------------------|

### A. WordPress Administrator Recovery

| Test | Expected Result |
|------|-----------------|
| Owner can log in to WordPress with the intended administrator account. | Login succeeds; dashboard accessible. |
| At least two independent administrator recovery methods are available. | Documented (e.g., password + backup email + Wordfence 2FA bypass). |
| Recovery method does not depend on Forgejo, oCIS, or Authentik. | Verified — local WordPress + MariaDB only. |
| Owner can recover access if Wordfence blocks login. | Procedure documented and tested. |
| Owner can disable a broken security plugin through the approved emergency procedure. | Procedure documented (SFTP/CLI `wp plugin deactivate`). |
| Recovery credentials/codes stored in owner's protected password/recovery vault. | Confirmed. |

### B. Security-Suite Decision

| Test | Expected Result |
|------|-----------------|
| Confirm whether any account currently uses iThemes WebAuthn/passkeys. | Yes / No / N/A — documented per account. |
| Confirm whether any account currently uses iThemes passwordless login. | Yes / No / N/A — documented per account. |
| Confirm Wordfence login security is configured and reachable. | Wordfence 2FA/TOTP or login security active and tested. |
| Decide whether to retain iThemes temporarily or deactivate it. | **Retain Temporarily** / **Deactivate Now** — recorded. |
| Record the selected pilot suite. | **Wordfence Free** (owner preference) / Other. |
| If iThemes is deactivated, verify administrator login and Keystone authorization still work. | Verified after deactivation. |
| Do not run both suites permanently with overlapping login controls. | Confirmed — overlapping controls eliminated. |

### C. Passkey and TOTP Policy

| Test | Expected Result |
|------|-----------------|
| Select the pilot authentication method. | **Passkey** / **TOTP** / **Both** — recorded. |
| Enroll at least two authenticators/recovery methods for every administrator. | Verified per admin account. |
| Test one successful authentication. | Successful login recorded. |
| Test cancellation/failure. | Cancellation handled gracefully; failure logged. |
| Test recovery when the primary device is unavailable. | Secondary authenticator / recovery code used successfully. |
| Confirm no user is locked out before enforcement. | Grace period defined; zero lockouts confirmed. |
| Define a grace period before mandatory enforcement. | e.g., 30 days — recorded. |

### D. Keystone Authorization Flow

Using a dedicated test-only client created by the owner (record its `client_id` and `redirect_uri` here — **do not place the client secret in this document**):

| Test | Expected Result |
|------|-----------------|
| Exact redirect URI is registered. | `redirect_uri` in client record matches test value exactly. |
| No wildcard redirect URI is accepted. | Wildcard (`*`) or pattern returns HTTP 400. |
| Authorization redirects to WordPress login when signed out. | HTTP 302 to `wp-login.php?redirect_to=...` |
| Successful WordPress login resumes the OIDC authorization flow. | After login, user returns to authorization endpoint and consent/approval screen appears. |
| Cancelled/failed login does not issue a code. | No `code` parameter on redirect after cancellation. |
| State is preserved. | `state` parameter echoed back unchanged on redirect. |
| PKCE S256 succeeds. | Authorization with `code_challenge_method=S256` + valid verifier yields code. |
| Invalid PKCE verifier fails. | Invalid verifier results in token exchange error. |
| Authorization code can be exchanged once. | Token endpoint returns `access_token`, `id_token`, `refresh_token`. |
| Reusing the code fails. | Second exchange with same code returns error. |
| Expired code fails. | Code older than configured lifetime returns error. |

### E. ID Token and UserInfo

Using a trusted local OIDC diagnostic client or owner-operated tool (e.g., `oidc-client-ts`, `curl` + `jq`, or a browser-based decoder):

| Test | Expected Result |
|------|-----------------|
| `iss` exactly matches the discovery issuer. | `iss == https://www.onelijia.local/wenisch-tech/keystone-oidc` |
| `aud` matches the test client. | `aud == test_client_id` |
| `alg` is RS256. | `alg == RS256` |
| `kid` exists in JWKS. | `kid` from token header resolves in JWKS. |
| Signature verifies against JWKS. | Cryptographic verification passes. |
| `exp` and `iat` are valid. | `exp` in future, `iat` in recent past, no clock skew issues. |
| Nonce is correct when used. | ID token `nonce` matches authorization request `nonce`. |
| `sub` is stable across two separate authorizations for the same user. | `sub` identical (e.g., `"1"`) across both authorizations. |
| UserInfo `sub` matches the ID token `sub`. | `sub` values identical. |
| `preferred_username` and `email` are acceptable for future account linking. | Values match WordPress user record; format acceptable. |

### F. `email_verified` Owner Decision

The plugin **hardcodes `email_verified=true` when the `email` scope is used**; it does not consult WordPress email-verification state.

The owner must select **one** before relying-party migration:

| Option | Description |
|--------|-------------|
| **[ ] ACCEPT WITH CONTROL** | Every WordPress IdP account is administrator-created and manually verified. Forgejo/oCIS must not use `email_verified` for automatic administrative trust. |
| **[ ] REQUIRE MITIGATION** | Clients (Forgejo, oCIS) must ignore `email_verified` for account trust/linking. |
| **[ ] REQUIRE KEYSTONE CHANGE** | Migration cannot proceed until Keystone suppresses or derives the claim from actual WordPress email-verification state. |

**Owner selection:** `[ ] ACCEPT WITH CONTROL` / `[ ] REQUIRE MITIGATION` / `[ ] REQUIRE KEYSTONE CHANGE`

Record rationale:

### G. Refresh and Revocation Behaviour

| Test | Expected Result |
|------|-----------------|
| Confirm whether refresh tokens are issued for the intended scopes/client. | Yes / No / N/A — recorded. |
| Test refresh-token use. | Token endpoint returns new `access_token` and (optionally) new `refresh_token`. |
| Test rotation/reuse behaviour where supported. | Old refresh token invalidated after use; new one issued (if rotation enabled). |
| Test user disablement and future authorization. | Disabled WordPress user → authorization fails; no new code issued. |
| Test password reset and future authorization. | Password reset does not invalidate existing tokens unless explicitly revoked. |
| Record whether existing tokens/sessions remain active. | Yes / No — recorded per test. |
| Record the operational response for compromised accounts. | Procedure documented (revoke refresh tokens, force re-auth). |

### H. Logout / Session Behaviour

Because no end-session endpoint is advertised:

| Test | Expected Result |
|------|-----------------|
| Test logout from the test relying party. | Relying party clears its session; redirect behaviour observed. |
| Determine whether the WordPress session remains active. | After RP logout, WordPress session still valid / expired — recorded. |
| Determine whether a second authorization silently signs the user back in. | If WordPress session active, second authorize may skip login — recorded. |
| Record the acceptable logout model for Forgejo and oCIS. | RP-local logout / global session kill — decision recorded. |
| Do not claim global single logout. | Confirmed — not claimed. |

### I. Full Restore Rehearsal

| Test | Expected Result |
|------|-----------------|
| Restore a fresh WordPress container against an isolated restored MariaDB database. | New container starts, connects to restored DB. |
| Confirm WordPress becomes healthy. | `docker compose ps` → `healthy`; health check passes. |
| Confirm Keystone plugin version and checksum. | `3.1.0` matches `c866b56119da31cfab8653b2d047f36e2327e1213289992acb742e3c6fbf60d7`. |
| Confirm client registrations are present. | `wp_oidc_clients` rows match pre-backup count and `client_id` values. |
| Confirm JWKS is available. | `/oauth/jwks` returns 200 with same `kid`. |
| Record JWKS `kid` before backup and after restore. | `kid` values identical — confirmed / not identical — investigate. |
| Confirm whether signing identity is preserved. | Yes / No — recorded. |
| Confirm the active WordPress database is untouched. | Verified — active DB row counts unchanged. |
| Remove isolated test resources after validation. | Isolated DB and test container dropped; confirmed. |

---

<<<<<<< HEAD
## Foundation Merge Decision

```text
[ ] ACCEPT FOUNDATION FOR MERGE
=======
## Final Phase 4 Owner Decision

```text
[ ] ACCEPT PHASE 4 MANUAL VALIDATION
>>>>>>> dev/adr-012-wordpress-oidc-mariadb
[ ] REQUEST CHANGES
[ ] DEFER
```

<<<<<<< HEAD
---

## Identity Cutover Decision

```text
[ ] NOT YET AUTHORISED
```

The owner may merge the foundation without authorising relying-party cutover.

=======
**State explicitly:**

```text
Forgejo and oCIS migration must not begin until the owner records acceptance.
```

>>>>>>> dev/adr-012-wordpress-oidc-mariadb
---

## Phase Closure Status

```text
Automated container and provider readiness: COMPLETE
Owner interactive identity validation: PENDING
Relying-party migration authorisation: NOT GRANTED
```

```text
PHASE 4 AUTOMATED READINESS CLOSED — OWNER MANUAL VALIDATION PENDING
```

This closes the automated Phase 4 scope without authorising Forgejo or oCIS cutover.

---

<<<<<<< HEAD
## Post-Merge Tracking

The following phases remain after foundation merge:

1. Owner manual Keystone OIDC validation (Section A–J of this runbook).
2. Security-suite decision (Wordfence vs. iThemes).
3. Full fresh-container restore rehearsal.
4. Forgejo OIDC migration planning and implementation (identity only; database stays PostgreSQL).
5. oCIS compatibility analysis and OIDC migration.
6. Owner acceptance of both relying parties.
7. Authentik stop without data deletion.
8. Rollback observation period.
9. Separate final Authentik removal decision.

**ForgeJo database migration is NOT included in this list.**

---

=======
>>>>>>> dev/adr-012-wordpress-oidc-mariadb
## Rollback References

| Scenario | Rollback Action |
|----------|-----------------|
| WordPress nginx change (discovery exception) | Remove the `location = /wenisch-tech/keystone-oidc/.well-known/openid-configuration` block; rebuild. |
| Keystone plugin version bump | Revert `ARG KEYSTONE_OIDC_VERSION` and `ARG KEYSTONE_OIDC_SHA256` in `shared/wordpress/Dockerfile`; rebuild. |
| nginx uploads PHP block | Remove `location ~* /wp-content/uploads/.*\.php$` block; rebuild. |
| WordPress dedicated DB credentials | Restore `DB_ADMIN_USER`/`DB_ADMIN_PASSWORD` in `webappwpress` environment; reprovision. |
| Keystone OIDC client secrets | Regenerate in WordPress admin; update relying parties. |
| WordPress site data | Restore from MariaDB logical dump (see `BACKUP-RESTORE.md`). |
| Security plugin deactivation | `wp plugin deactivate iThemes-security-pro` (or similar via SFTP/CLI). |

---

## Validation

- `git diff --check` — passes
- Relative Markdown links verified manually (link checker not available)
- No secrets, recovery codes, or private tokens in this document
- No implementation files changed in this commit
- Working tree clean after commit

---

## Commit and Push

```bash
git add docs/operations/runbooks/ADR-012-OWNER-VALIDATION.md
git commit -m "docs(identity): add ADR-012 owner validation checklist"
git push origin adr-012-wordpress-oidc-mariadb
```