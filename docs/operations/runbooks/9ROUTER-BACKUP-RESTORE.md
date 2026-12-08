# 9Router Backup and Restore Runbook

- **Service:** `aiserv9router` (Compose: `compose/aiserv.yml`)
- **ADR-011 experimental** — Tier 2 backup scope
- **Version:** 1.1
- **Status:** Draft (file-level backup verified; container-level restore, upgrade and rollback not yet executed)

---

## Persistent State Inventory

| Host Path | Container Path | Description |
|-----------|----------------|-------------|
| `${APPS_DATA}/aiserv/9router/db/data.sqlite` | `/app/data/db/data.sqlite` | Primary SQLite database (providers, API keys, combos, usage, quota) |
| `${APPS_DATA}/aiserv/9router/db/backups/` | `/app/data/db/backups/` | Automatic SQLite backups (internal rotation) |
| `${APPS_DATA}/aiserv/9router/jwt-secret` | `/app/data/jwt-secret` | JWT signing secret (auto-generated if `JWT_SECRET` unset) |
| `${APPS_DATA}/aiserv/9router/machine-id` | `/app/data/machine-id` | Machine identity (regenerating it changes instance identity) |

> Verified in the deployed container (2026-11-03): `jwt-secret` and `machine-id` live directly in `/app/data` (not under a `data-home/` subdirectory). The container has an empty `/app/data-home` and `/root/.9router -> /app/data-home` symlink, but no secret is materialised there.

**Total backup scope:** `${APPS_DATA}/aiserv/9router/`

---

## Backup Classification (ADR-007)

| Tier | Cadence | Scope | Method |
|------|---------|-------|--------|
| **Tier 2** | Weekly (default Sunday 02:30) | `${APPS_DATA}/aiserv/9router/` | Full archive via backup workflow (`forgejo/71-backup.yml`) |

**Consistency:** Crash-consistent file copy. SQLite is in WAL mode; backup may contain incomplete transactions. Post-restore functional test required.

---

## Backup Procedure (Automated)

The existing backup workflow handles `aiserv/9router` as part of the full `APPS_DATA` archive.

### Trigger
- Scheduled: Weekly via Forgejo Actions (see `forgejo/71-backup.yml`)
- Manual: `workflow_dispatch` with `full` input

### What Runs
1. Archive `${APPS_DATA}/aiserv/9router/` (alongside other route/domain dirs)
2. Verify SHA-256 of archive
3. Copy to Home Server and/or Google Drive (Crypt remote)
4. Record artifact metadata in workflow summary

### Exclusions
None — entire `${APPS_DATA}/aiserv/9router/` included.

---

## Restore Procedure

### Prerequisites
- Access to backup target (Home Server or Google Drive)
- ServiceHub host with `docker compose` available
- Tier 2 archive for desired date

### Steps

1. **Stop the service**
   ```bash
   docker compose stop aiserv9router
   ```

2. **Extract archive to staging**
   ```bash
   mkdir -p /tmp/niner-restore
   tar -xzf <archive.tar.gz> -C /tmp/niner-restore
   ```

3. **Verify extracted content**
   ```bash
   ls -la /tmp/niner-restore/aiserv/9router/
   # Should show: db/, jwt-secret, machine-id
   ```

4. **Replace persistent directory**
   ```bash
   # Backup current state (safety)
   mv ${APPS_DATA}/aiserv/9router ${APPS_DATA}/aiserv/9router.pre-restore.$(date +%s)
   # Restore
   mv /tmp/niner-restore/aiserv/9router ${APPS_DATA}/aiserv/9router
   ```

5. **Inspect ownership before changing it**
   ```bash
   # Effective user of the running container (do not assume a fixed UID):
   docker compose exec aiserv9router id
   # Ownership currently on disk:
   ls -ln ${APPS_DATA}/aiserv/9router/
   ls -ln ${APPS_DATA}/aiserv/9router/db/
   ```
   Only if the restored files are not owned by the user the container actually
   runs as, align them to the UID/GID observed above:
   ```bash
   chown -R <observed-uid>:<observed-gid> ${APPS_DATA}/aiserv/9router
   chmod -R 750 ${APPS_DATA}/aiserv/9router
   ```
   Skip the `chown` when the observed ownership already matches.

6. **Start the service**
   ```bash
   docker compose up -d aiserv9router
   ```

7. **Post-restore functional test**
   - Wait for container healthy: `docker compose ps aiserv9router`
   - Access dashboard from `TRUSTED_IP`: `https://cerberus.${DOMAIN_NAME}/dashboard`
   - Verify API keys still work:
     ```bash
     curl -H "Authorization: Bearer <EXISTING_API_KEY>" \
          https://cerberus.${DOMAIN_NAME}/v1/models
     ```
   - Verify providers connected in dashboard UI

8. **Clean up staging**
   ```bash
   rm -rf /tmp/niner-restore
   ```

---

## Credential Rotation After Restore

If the backup is suspected compromised:

1. **Regenerate JWT secret** (auto-generated at restart if missing, or set `JWT_SECRET` in `.env`)
2. **Regenerate client API keys** via 9Router dashboard → Settings → API Keys
3. **Update all clients** (Claude Code, Codex CLI, OpenCode) with new keys
4. **Re-enter NVIDIA API key** via dashboard (not in backup scope if rotated)

---

## Upgrade Procedure

The deployment follows the owner-approved moving `latest` tag policy (ADR-011 Stage 4). `compose/route.yml` is not edited on upgrade; the resolved image identity is recorded instead.

### Pre-Upgrade
1. Review upstream release notes for breaking changes
2. Record the currently deployed image ID and repository digest:
   ```bash
   docker compose inspect aiserv9router --format '{{.Image}}'
   docker images --digests decolua/9router
   ```
3. Create Tier 2 backup (on-demand): `workflow_dispatch` with `full` — or stop the service and archive `${APPS_DATA}/aiserv/9router/` directly for a consistency-safe SQLite copy

### Upgrade
1. `docker compose pull aiserv9router`
2. `docker compose up -d aiserv9router` (recreates only `aiserv9router`)
3. Run the validation checklist above

### Rollback
1. Re-tag the previously recorded image identity as `decolua/9router:latest` (or pin the recorded digest in an override file)
2. `docker compose up -d aiserv9router`
3. Run the validation checklist above

> **Version note (2026-11-03):** these steps were reviewed against the deployed
> container but not executed (no container recreation was authorised during
> runtime validation). Upgrade and rollback remain NOT RUN; run the
> verification checklist after every execution.

> **Risk:** `latest` is mutable. A later pull can deploy different software without changing `compose/route.yml`. Every upgrade must record the resolved image identity and include post-upgrade validation.

---

## Validation Checklist

| Check | Method | Expected |
|-------|--------|----------|
| Container starts | `docker compose ps aiserv9router` | `Up` (no container healthcheck is defined for this service) |
| Dashboard accessible | Browser from `TRUSTED_IP` | Login page → dashboard |
| API key valid | `curl /v1/models` with Bearer | JSON model list |
| Providers connected | Dashboard UI → Providers | All previously connected providers still present |
| SQLite intact | Dashboard → Usage/Stats | Historical data present |

---

## Emergency Contacts

- **Owner:** Project Owner (per `docs/governance/governance-adoption.md`)
- **Escalation:** Stop and report if restore fails or data corruption detected

---

## Related Documents

- [niner.md](../services/niner.md)
- [BACKUP-RESTORE.md](BACKUP-RESTORE.md)
- [ADR-007: Dual-Target Backup and Recovery](../../architecture/adr/ADR-007-adopt-dual-target-backup-and-recovery.md)
- [ADR-011: 9Router AI Gateway](../../architecture/adr/ADR-011-adopt-9router-as-servicehub-ai-gateway.md)