# Pocket ID — ServiceHub Identity Provider (Interim Authentik Replacement)

> Pocket ID is a lightweight, passkey-based OIDC provider replacing Authentik. Long-term identity target is Keystone OIDC on WordPress (ADR-012).

## Overview

[Pocket ID](https://pocket-id.org/) runs as the `infrapocketid` service in [`compose/infra.yml`](../../../compose/infra.yml) and is built from [`shared/pocketid/Dockerfile`](../../../shared/pocketid/Dockerfile) (`FROM pocketid/pocket-id:${IMAGE_TAG}`). It is routed through Traefik at `https://${IDENTITY_DOMAIN}`, stores SQLite data under `${APPS_DATA}/infra/pocketid`, and provides OIDC endpoints for relying parties (oCIS, Forgejo).

The build passes `IDENTITY_TAG` (default `v3.1.0`) to the Dockerfile as `IMAGE_TAG` and tags the result `infrapocketid:latest`.

Pocket ID does **not** provide: forward auth/outpost, SAML, LDAP, SCIM, or provisioning. Those Authentik-specific features are not portable and must be migrated or replaced.

## Service Details

| Detail | Value |
|---|---|
| Service name | `infrapocketid` |
| Compose file | `compose/infra.yml` |
| Image | `infrapocketid:latest` |
| Build context | `shared/pocketid/` |
| Base image | `pocketid/pocket-id:${IDENTITY_TAG}` |
| Internal port | 1411 |
| Public route | `https://${IDENTITY_DOMAIN}` |
| Authentication | Passkey (no password-based login) |
| Data persistence | `${APPS_DATA}/infra/pocketid/data` → `/app/data` |
| Cache | `${APPS_DATA}/infra/pocketid/cache` → `/app/cache` |
| Health check | `/app/pocket-id healthcheck` every 30s |
| Database | SQLite (internal, no external DB required) |

The Pocket ID container runs as UID 65532 (non-root).

## Configuration in `.env`

Set these values in `.env`; [`env.example`](../../../env.example) contains the defaults and placeholders.

| Variable | Description |
|---|---|
| `IDENTITY_DOMAIN` | Public Pocket ID hostname, default `login.${DOMAIN_NAME}` |
| `IDENTITY_TAG` | Pocket ID image tag, default `v3.1.0` |
| `IDENTITY_ENCRYPTION_KEY` | Strong encryption key (`openssl rand -base64 32`); maps to Pocket ID `ENCRYPTION_KEY` |

**Deprecated (Authentik only — keep for reference until migration complete, then remove):**
- `IDENTITY_PASSWORD` — Authentik admin password (no Pocket ID equivalent; passkey-only)
- `IDENTITY_SECRET` — Authentik secret key (do not reuse; generate new `IDENTITY_ENCRYPTION_KEY`)
- `IDENTITY_DBNAME` — Authentik PostgreSQL database name (Pocket ID uses SQLite)

Do not record the Pocket ID encryption key in documentation or Git. It is stored only in the runtime `.env`.

## Pocket ID OIDC Setup

Perform this one-time setup before registering relying parties:

1. **First boot**: Open `https://${IDENTITY_DOMAIN}/admin` and enrol an administrator passkey. This is the initial setup — Pocket ID has no default password.
2. **Create OIDC clients** for each relying party:
   - **oCIS**: Callback URLs `https://${CLOUD_DOMAIN}/oidc-callback.html`, `https://${CLOUD_DOMAIN}/oidc-silent-redirect.html`, `https://${CLOUD_DOMAIN}/`; Scopes `openid profile email`; Public client (PKCE)
   - **Forgejo**: Callback URL `https://${SOURCECODE_DOMAIN}/user/oauth2/oidc/callback`; Scopes `openid profile email`; Confidential client (store client secret in Forgejo)
3. Copy each client ID into the corresponding `.env` variable (`CLOUD_OIDC_CLIENT_ID` for oCIS; Forgejo stores secret in its configuration).
4. Confirm `CLOUD_OIDC_ISSUER` (oCIS) matches the Pocket ID issuer: `https://${IDENTITY_DOMAIN}`.

## Traefik Routing

The router uses `secure-chain@file` middleware (rate limit + security headers). No forward auth middleware is attached — Pocket ID handles authentication directly via its own endpoints.

OIDC endpoints that must remain public:
- `/.well-known/openid-configuration` (discovery)
- `/oauth/authorize` (authorization)
- `/oauth/token` (token)
- `/oauth/userinfo` (userinfo)
- `/oauth/jwks` (JWKS)
- `/admin` (admin UI — passkey protected)

## Backup and Recovery

Pocket ID data is under `${APPS_DATA}/infra/pocketid/`:

- `${APPS_DATA}/infra/pocketid/data` — SQLite database, encryption key
- `${APPS_DATA}/infra/pocketid/cache` — runtime cache

**Both must be backed up together** for a consistent restore. The `IDENTITY_ENCRYPTION_KEY` from `.env` is required to decrypt the database.

Restore procedure:
1. Stop container: `docker compose stop infrapocketid`
2. Restore `${APPS_DATA}/infra/pocketid/` from backup
3. Ensure `.env` contains the correct `IDENTITY_ENCRYPTION_KEY`
4. Start: `docker compose up -d infrapocketid`
5. Verify admin UI access and OIDC endpoints

## Operations

```bash
# Start / restart
docker compose up -d infrapocketid

# Rebuild after Dockerfile or config change
docker compose up -d --build infrapocketid

# Follow logs
docker compose logs -f infrapocketid

# Validate Compose after changes
docker compose config --quiet
```

## Security Notes

- Pocket ID is **passkey-only** — no password authentication exists. Administrator passkey enrolment on first boot is mandatory.
- The `IDENTITY_ENCRYPTION_KEY` protects the SQLite database. Never share or log it. Regeneration requires full data re-enrollment.
- No forward auth/outpost — relying parties must use OIDC authorization code flow directly.
- No SAML, LDAP, SCIM, or provisioning — migrate those Authentik-dependent integrations.
- Keep `TRUSTED_IP` allowlist focused on Grafana/Traefik dashboard only; Pocket ID admin is protected by passkey.

## Files

| Path | Purpose |
|---|---|
| [`shared/pocketid/Dockerfile`](../../../shared/pocketid/Dockerfile) | Image build (`FROM pocketid/pocket-id:${IMAGE_TAG}`) |
| [`compose/infra.yml`](../../../compose/infra.yml) | Service definition with Traefik labels and healthcheck |

## Related Documentation

- [Authentik](authentik.md) — legacy IdP (preserved for rollback via `shared/authentik/compose.yml`)
- [oCIS](owncloud.md) — relying party (OIDC client setup)
- [Forgejo](forgejo.md) — relying party (OIDC configuration)
- [WordPress](wordpress.md) — Keystone OIDC (long-term IdP target, ADR-012)
- [ADR-012](../../architecture/adr/ADR-012-adopt-wordpress-and-keystone-oidc-as-servicehub-identity-provider.md) — identity migration architecture
- [ADR-004](../../architecture/adr/ADR-004-use-authentik-for-central-identity.md) — legacy Authentik ADR (superseded)