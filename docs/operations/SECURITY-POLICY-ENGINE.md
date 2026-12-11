# ServiceHub Unified Security Policy Engine — Candidate Design

> **Status:** Candidate (mock-tested + isolated real-kernel validated + runtime-integration prepared). Not active.
> The current `gen-admin-rules.py` and `firewall.sh` remain authoritative until
> owner approval.
>
> **Required final status:**
> - **INBOUND COMPILER PARITY READY FOR OWNER TESTING**
> - **OUTBOUND PLANNER READY FOR OWNER REVIEW**
> - **FOCUSED OUTBOUND CORRECTIONS VALIDATED IN ISOLATION**
> - **LIVE APPLY NOT RUN; NO COMMIT**

---

## Operator Interface (simplified)

```bash
bash scripts/setup.sh                           # .env setup + initialize runtime policy if missing
bash scripts/setup.sh --validate-only           # non-mutating validation
bash scripts/setup.sh --refresh-security        # initialize if needed; validate; apply inbound + outbound
bash scripts/setup.sh --apply-inbound           # initialize if needed; compile/activate Traefik only
bash scripts/setup.sh --apply-outbound          # initialize if needed; apply outbound firewall only
bash scripts/setup.sh --status                  # redacted combined status; no mutation
bash scripts/setup.sh --install-outbound-executor  # explicit one-time protected executor install
bash scripts/setup.sh --runtime-readiness       # dynamic readiness: lists ONLY missing prerequisites
```

No extra seed/write flags are needed for initialization. `--seed-security-policy`
remains available as an optional **diagnostic preview** (dry-run unless
`--commit` is passed explicitly); it is not part of normal usage.

### Command table

| Command | Behavior | Exit semantics |
|---------|----------|-----------------|
| No arguments | Initialize `.env`; initialize the runtime policy **only if missing**; continue the existing safe setup behavior | Non-zero if the runtime policy cannot be initialized |
| `--validate-only` | No writes, no firewall changes. Validates `.env`, the tracked template and the Compose config. Separates configuration validity from activation readiness. Reports `RUNTIME POLICY: PRESENT/MISSING/INVALID` | Non-zero on **configuration** failure; 0 on configuration pass (activation readiness reported separately) |
| `--refresh-security` | Initialize if missing → validate → apply inbound, then outbound. Reports both independently | Non-zero if inbound fails (outbound is **not** attempted) or outbound fails; `Security Refresh Complete` is printed only when both succeeded |
| `--apply-inbound` | Initialize if missing → compile in user-owned temp space → install via narrow privileged helper → verify Traefik loaded it | Non-zero if compilation fails, installer fails, or Traefik did not load the new provider (last known-good preserved) |
| `--apply-outbound` | Initialize if missing → plan, validate and apply the outbound firewall through the protected executor | Non-zero if planning, validation or the apply fails |
| `--status` | Redacted status of `.env`, the runtime policy, inbound routers, outbound state and the watcher. Never mutates | Always 0 (informational) |
| `--install-outbound-executor` | Explicit one-time installation of root-owned, non-user-writable outbound executor | Non-zero if install fails; preserves previous version for rollback |
| `--install-outbound-timer` | Explicit one-time installation of systemd timer units (preview with --dry-run) | Non-zero if install fails |
| `--runtime-readiness` | Dynamic report: lists ONLY missing prerequisites, no satisfied steps | 0 if all ready, 1 if actions required (no mutation) |

**Failure rules**

- An invalid runtime YAML stops the run **before** any inbound or outbound
  mutation. There is no silent fallback to the tracked default for a live
  apply.
- A missing provider mount or a missing protected executor returns non-zero
  with a precise next step.
- A policy refresh never triggers a full-stack container recreation.

---

## Authority Boundary

| Artifact | Role | Owner | Change cadence |
|----------|------|-------|----------------|
| `shared/traefik/policy/security-policies.yml` | **Initialization template only** (Git) | Repository owner | Code review + commit |
| `${APPS_DATA}/shared/gateway/security-policies.yml` | **Runtime authority** | Operator on the host | Direct edits, never overwritten automatically |
| `${APPS_DATA}/shared/gateway/traefik-config-runtime.yml` | **Generated output** | `security-policy.py` | Regenerated; never hand-edited |
| `${APPS_DATA}/shared/gateway/provider/` | **Watched Traefik provider directory** | `setup.sh` | Re-assembled on every inbound apply |

**Precedence for every live operation:** runtime YAML → (only when the runtime
YAML is absent, and only for a *preview*) the tracked template. The tracked
template is **never** consulted as an active policy source after
initialization. A tracked-template update does **not** replace the runtime
policy; the difference is reported informationally as drift.

**Legacy `egress-policies.conf`:** not compared, converted, merged or
migrated. It is retired only after a successful, validated activation.

---

## Current vs Target Architecture

### Current (live, unchanged)

```
.env ──► scripts/gen-admin-rules.py ──► shared/traefik/advanced/admin-routers.yml
                                              │  (Traefik file provider watches this dir)
                                              ▼
                                       routetraefik (live)

${APPS_DATA}/shared/gateway/egress-policies.conf ──► scripts/firewall.sh apply
                                              ▼
                                    DOCKER-USER chain (live)
```

### Target (candidate, not activated)

```
shared/traefik/policy/security-policies.yml   ← Tracked initialization TEMPLATE
        │                                       (never an active policy source
        │                                        after initialization)
        ▼
${APPS_DATA}/shared/gateway/security-policies.yml   ← Runtime AUTHORITY (operator-managed)
        │
        ├──► scripts/security-policy.py compile-inbound ──► ${APPS_DATA}/shared/gateway/traefik-config-runtime.yml
        │                                                    │
        │                                                    ▼
        │                              ${APPS_DATA}/shared/gateway/provider/   ← ONLY watched dir
        │                              (traefik-config-runtime.yml + middlewares-*.yml)
        │
        └──► scripts/security-policy.py plan-outbound ──► scripts/apply-outbound-rules.sh (privileged executor)
```

**Both remain in place.** The legacy path stays live until a separately
approved cutover; the candidate is exercised in preview mode only.

---

## DEV Decision: Direct Runtime YAML Adoption (No Legacy Conversion)

ServiceHub is a personal **development** environment. The owner decided to
adopt the unified security YAML **directly**:

> **DEV decision: direct runtime YAML adoption; no legacy .conf
> conversion/parity gate.**

The tracked YAML is the approved intended policy, including
`webappwpress: internet`. Consequences:

- The runtime-policy initialization **never reads, parses, merges or
  compares** `egress-policies.conf`. There is no semantic parity gate and no
  owner-decision round trip before initialization.
- The old `.conf` is **not** edited to make comparisons pass. It stays as the
  live legacy enforcement until the unified engine is activated and validated.
- No prolonged legacy cutover or dual-policy observation period is required.
  Cleanup follows **successful activation**, not before it.

**"No migration required" is not "permission to interrupt the current
firewall or website."** Live activation still needs explicit owner approval;
the active files and references are removed only after validated activation.

---

## Automatic Runtime Policy Initialization

The initialization is an internal setup operation, not a Git commit. The
algorithm (implemented in `scripts/security-policy.py`):

1. Resolve `${APPS_DATA}` from the **parsed `.env`** (never from the
   inherited shell environment alone).
2. Compute the tracked template and the runtime policy paths.
3. Validate the tracked template (full inbound + outbound schema) before the
   first seed.
4. If the runtime YAML exists: validate it and preserve it **byte-for-byte**.
   It is never merged or overwritten. If it is invalid → **stop** (fail
   closed).
5. If the runtime YAML is missing: verify safe directory ownership and
   permissions, refuse symlinked directories and symlinked targets, then
   create the file **atomically** (temp file + `os.link`, mode `0640`,
   group inherited from the gateway directory).
6. Concurrency-safe: the create is **no-clobber** (`os.link` fails with
   `FileExistsError` when another process won the race). The loser's file is
   preserved and the race is reported.
7. Re-validate the runtime file after creation and report `seeded` or
   `preserved` — never any secret values.
8. If the gateway directory is owned by root (`0750`) and the operator lacks
   write permission, privilege is requested for the **narrow write only**
   (directory creation + the atomic file write) — never for the whole setup,
   and never by weakening the permissions to `0777`.
9. The legacy `.conf` is never read for this operation.

**Drift:** when the runtime policy differs from the tracked template, the
difference is reported informationally. The runtime policy stays
authoritative.

---

## Narrow Privilege Elevation (normal-user operation)

Operators run `bash scripts/setup.sh` as their normal user. Sudo is requested
only for narrowly scoped operations that actually require root — never for
the whole script.

**Inbound apply flow (`--apply-inbound`)**

1. Run as the normal user; parse and validate `.env` and the authoritative
   runtime YAML.
2. Compile the candidate Traefik YAML to a private operator-owned
   `mktemp -d` directory (mode `0700`, file mode `0600`).
3. Validate the YAML (no unresolved placeholders, valid syntax).
4. Request sudo **only** for the protected install via
   `scripts/install-traefik-config.py --write` (`sudo python3 ...`).
5. The installer (`scripts/install-traefik-config.py`) enforces:

   - destination derived from `--apps-data` (never an arbitrary path);
   - approved filenames only;
   - source must be a regular file (symlinks refused);
   - source digest must match the caller's digest (TOCTOU protection);
   - destination must exist, must not be a symlink, must not have a
     symlinked parent, must not be group/other-writable;
   - atomic install with a preserved `.previous` version for rollback;
   - post-install verification of ownership, mode and digest;
   - unexpected entries are REJECTED and preserved (never auto-deleted);
   - candidate validation (duplicate routers, undefined middleware refs)
     runs before publish, with rollback to the prior known-good set on failure.
6. Router-level verification states: `GENERATED`, `INSTALLED`, `HEALTHY`,
   `ROUTERS VERIFIED`, `ACTIVE/FUNCTIONALLY VERIFIED`,
   `VERIFICATION UNAVAILABLE`. A healthcheck plus no provider errors is
   `HEALTHY`-level evidence only — it is NOT proof the file provider loaded
   the new routers.
7. Automatic API verification is unavailable by design: the protected API
   requires the operator's plaintext password and `TRAEFIK_BAAUTH` stores
   only an htpasswd HASH (never used as an HTTP password). Report
   `VERIFICATION UNAVAILABLE` with manual steps; `--refresh-security` stops
   before outbound apply in this state (non-zero, `PENDING VERIFICATION`).
8. Report `CONFIG GENERATED / ACTIVATION PENDING` if the mount or provider
   is not active — never claim success merely because files were written.

### Manual protected-API verification (operator, from an allowlisted client)

```bash
curl --user 'Captain.Li' \
  https://traefik.onelijia.com/api/http/routers
```

Curl prompts for the password. Avoid `-k` unless there is a documented
certificate-trust problem. Confirm expected routers are present with
`status=enabled`, `provider=file`, correct priorities and middleware
chains, and no `admin-routers` entries. The scripts never execute this
query or log its response.

**Protected executor installation (`--install-outbound-executor`)**

1. Show a redacted installation plan (dry-run, no elevation).
2. Request elevation only for the install
   (`sudo python3 scripts/install-outbound-executor.py --write`).
3. The installer places root-owned, non-user-writable copies of
   `outbound-executor.py` and `security-policy.py` under
   `/usr/local/lib/servicehub/scripts/` and excludes
   `mock-netfilter.py`, `outbound-test-adapter.py` and tests.
4. Verify installed ownership, permissions and `python3 -I` import isolation
   after the install.
5. Idempotent; never installs the timer or applies firewall rules.

**Never do:** `sudo bash scripts/setup.sh`. Use `sudo python3 <installer>`
with explicit validated arguments only.

---

## Configuration Validation vs Activation Readiness

`--validate-only` reports two independent dimensions:

- **Configuration validation:** `.env`, template validity, Compose config,
  outbound policy syntax, client-IP regression, required commands, directory
  security. Exit code reflects THIS only.
- **Runtime activation readiness:** runtime policy presence/validity, Traefik
  provider mount, protected executor. Reported informationally; `PENDING`
  here does NOT fail configuration validation.

A protected `0750` root-owned gateway directory is **not** a configuration
error — the operator reaches it through narrow sudo operations. It is
reported as `ROOT-OWNED (operator uses sudo for write)` with
`Privileged installation required: YES`.

---

## Overview
This document describes a proposed unified security policy engine that
replaces the current split between:

- `scripts/gen-admin-rules.py` (inbound Traefik admin routers)
- `scripts/firewall.sh` + `scripts/egress-policies.conf` (outbound Docker egress)

with a single versioned YAML policy source, a Python compiler/validator,
and a narrow privileged executor.

---

## Architecture

```
shared/traefik/policy/security-policies.yml   ← Tracked initialization TEMPLATE
        │
        ▼
${APPS_DATA}/shared/gateway/security-policies.yml   ← Runtime AUTHORITY (operator-managed)
        │
        ├──► scripts/security-policy.py compile-inbound ──► user-owned temp candidate
        │                                                    │
        │                                                    ▼
        │                              scripts/install-traefik-config.py (sudo, narrow)
        │                                                    │
        │                                                    ▼
        │                              ${APPS_DATA}/shared/gateway/provider/  ← ONLY watched dir
        │
        └──► scripts/security-policy.py plan-outbound ──► protected root-owned executor
```

### Key Files

| File | Role | Managed by |
|------|------|------------|
| `shared/traefik/policy/security-policies.yml` | Version-controlled initialization template | Git (owner) |
| `${APPS_DATA}/shared/gateway/security-policies.yml` | Runtime authoritative copy | Operator |
| `${APPS_DATA}/shared/gateway/traefik-config-runtime.yml` | Generated Traefik dynamic config | `security-policy.py` |
| `${APPS_DATA}/shared/gateway/provider/` | The ONLY watched Traefik provider directory | `setup.sh` |
| `${APPS_DATA}/shared/gateway/traefik-config-runtime.yml.previous` | Previous known-good backup | `setup.sh` |
| `scripts/security-policy.py` | Generic policy engine | Python |
| `scripts/test-security-policy.py` | Unified test suite | Python |
| `scripts/apply-outbound-rules.sh` | Privileged outbound executor | Shell (narrow) |
| `scripts/keystone-check.py` | Keystone OIDC parity | Python |

---

## Why `traefik-config-runtime.yml` is Generated Output

The file `${APPS_DATA}/shared/gateway/traefik-config-runtime.yml` is **generated
output**, not a human-edited policy file, because:

1. It embeds runtime secrets (`TRAEFIK_BAAUTH` hash, `TRUSTED_IP` CIDRs)
2. It must be atomically installed with backup/rollback
3. It is consumed by Traefik's file provider — no manual edits survive reload
4. Source of truth is `security-policies.yml` + `.env` runtime values

**The generated output contains fully resolved runtime values, not placeholders.**
Normal reports are redacted; the actual runtime file is secret-bearing.

---

## Inbound / Outbound Namespace Separation

The policy **never infers inbound exposure from outbound policy** and vice versa.

| Namespace | Scope | Examples |
|-----------|-------|----------|
| `inbound` | Traefik routers, middlewares, priorities | Grafana, Traefik dashboard, 9Router UI/API |
| `outbound` | Docker outbound via iptables/ipset | `restricted`, `internet`, `allow-domain` |

WordPress and Keystone OIDC remain in Compose labels for now — they are
public with path-specific rate limits only.

---

## Minimal Compose Labels

For services managed by generated routing policy, preserve only:

```yaml
- "traefik.enable=true"
- "traefik.http.services.<name>.loadbalancer.server.port=<internal-port>"
```

The future boundary:

| Compose labels | `security-policies.yml` |
|----------------|------------------------|
| Service discovery | Runtime admin allowlists |
| Backend port | Runtime Basic Auth |
| Tightly service-coupled public routes | Central administrative routers |
| | 9Router UI/API split |
| | Cross-service route security policy |

---

## Running-Container-Only Outbound Policy

Outbound policy applies **only to currently running containers**:

| Service state | Behavior |
|---------------|----------|
| Running required | Included in plan |
| Running optional | Included in plan |
| Stopped optional | Skipped, reported |
| Stopped required | Plan failure |
| Missing Compose service | Validation error |
| Unlisted container | Global block still applies |

---

## IPv4-Only Assumption and Docker IPv6

- Outbound policy is **IPv4-only** for this phase
- Validation fails prominently if Docker IPv6 is enabled
- `settings.require_docker_ipv6_disabled: true` in policy
- IPv6 allowed in inbound `TRUSTED_IP` for administrative allowlist

**Required result model for Docker IPv6 validation:**

```text
PASS     IPv6 disabled/no usable policy bypass
FAIL     IPv6 enabled or usable for any policy-managed container
NOT RUN  Docker unavailable or evidence incomplete
```

If `require_docker_ipv6_disabled: true`, `NOT RUN` must block an apply
operation but may remain acceptable for a local preview with an explicit
warning.

Do not report `PASS` merely because `servicehub_subnet.EnableIPv6` is false.

---

## Setup Preview Commands (Experimental, Non-Mutating)

```bash
./scripts/setup.sh --policy-validate                 # Validate candidate policy
./scripts/setup.sh --policy-compile-preview          # Compile to /tmp (never live)
./scripts/setup.sh --policy-plan-outbound-preview    # Generate outbound plan (no mutation)
./scripts/setup.sh --policy-status-preview           # Redacted combined status
./scripts/setup.sh --policy-compare-legacy           # Legacy vs candidate comparison
./scripts/setup.sh --check-keystone                  # Python Keystone parity
./scripts/setup.sh --check-client-ip                 # Client-IP topology routboundion
./scripts/setup.sh --detect-public-ip                # Host public IPv4 discovery
```

### Preview-only activation commands (PREVIEW / NOT ACTIVE)

```bash
./scripts/setup.sh --apply-inbound     # Describes the future inbound cutover. Nothing applied.
./scripts/setup.sh --apply-outbound    # Describes the future outbound cutover. Nothing applied.
```

These two names exist so the future operator interface is stable. Today they
**only print what a cutover would do** — they do not replace
`admin-routers.yml`, do not touch `DOCKER-USER`, and do not restart containers.

### Live commands (unchanged, still the legacy authority)

```bash
./scripts/setup.sh --refresh-security  # gen-admin-rules.py + firewall.sh (LIVE)
./scripts/setup.sh --apply-firewall    # firewall.sh apply (LIVE, requires sudo)
```

- No sudo required for any preview command
- No live Traefik replacement, no firewall mutation
- Help text clearly labels them experimental

**Preview output is redacted** — it never prints hashes, CIDRs, host secrets,
API keys, or passwords. The candidate file is created with mode `0600`,
written under a temporary test directory, and deleted on exit by default.

---

## Grafana Provider Migration Gate

`compose/obsvce.yml` defines a **Docker-label** Grafana router
(`traefik.http.routers.obsvcegrafana`). The candidate policy also declares a
`grafana` router for the same host. Both providers must never be active at once.

The compiler detects the duplication (`discover_grafana_providers`) and
**defers** the candidate `grafana` router: it is not emitted into the
generated config while the Docker-label router is live. The Compose labels
stay authoritative until a separate, approved cutover removes them.

**Gate:** a Grafana provider migration requires (a) removing the Docker-label
router labels in the same change that activates the file-provider router, and
(b) owner approval recorded in governance records.

---

## Parity and Cutover Gates

Before any activation, all of the following must pass:

1. `python3 scripts/security-policy.py validate` → OK
2. `python3 scripts/test-security-policy.py` → all tests pass
3. `python3 scripts/security-policy.py compare-legacy` → "PARITY ACHIEVED"
4. `./scripts/firewall.sh selftest` → OK
5. `./scripts/check-traefik-client-ip.sh` → OK
6. `./scripts/keystone-check.sh` → OK (shell authoritative)
6. `python3 scripts/keystone-check.py` → PASS (parity)
7. Owner manual testing on staging

Only after all gates pass may the owner approve cutover.

---

## Rollback Design

Because `traefik-config-runtime.yml` is generated and the runtime policy
is operator-managed, reverting code alone is insufficient.

**Rollback procedure:**
```bash
# 1. Revert code changes
git checkout <last-known-good-commit> -- scripts/security-policy.py ...

# 2. Regenerate legacy admin-routers
./scripts/setup.sh --refresh-security

# 3. Verify
./scripts/setup.sh --validate-only
./scripts/setup.sh --status
```

The previous known-good Traefik config is preserved at
`${APPS_DATA}/shared/gateway/traefik-config-runtime.yml.previous`.

---

## Files Retained During Transition

These remain in place and continue working during the candidate phase:

| File | Reason |
|------|--------|
| `scripts/gen-admin-rules.py` | Current inbound generator |
| `scripts/test-gen-admin-rules.py` | Current inbound tests |
| `scripts/firewall.sh` | Current outbound executor |
| `scripts/egress-policies.conf` | Current outbound policy |
| `scripts/public-ip.sh` | Public IP detection |
| `scripts/check-traefik-client-ip.sh` | Client-IP routboundion |
| `scripts/keystone-check.sh` | Authoritative Keystone checks |

**Reference copies** (read-only snapshots at commit `38bb031`) are in:

| Reference Copy | Original Path |
|----------------|---------------|
| `scripts/legacy-security/gen-admin-rules.py` | `scripts/gen-admin-rules.py` |
| `scripts/legacy-security/test-gen-admin-rules.py` | `scripts/test-gen-admin-rules.py` |
| `scripts/legacy-security/firewall.sh` | `scripts/firewall.sh` |
| `scripts/legacy-security/egress-policies.conf` | `scripts/egress-policies.conf` |
| `scripts/legacy-security/public-ip.sh` | `scripts/public-ip.sh` |
| `scripts/legacy-security/check-traefik-client-ip.sh` | `scripts/check-traefik-client-ip.sh` |
| `scripts/legacy-security/keystone-check.sh` | `scripts/keystone-check.sh` |

See `scripts/legacy-security/README.md` for the active/candidate authority matrix.

---

## No-Commit / No-Activation Status

This candidate implementation:

- Has **no commits** and **no pushes**
- **No activation** of `security-policies.yml` as live runtime policy
- **No replacement** of `admin-routers.yml`
- **No mutation** of iptables/ipset
- **No container restarts**
- All files are **uncommitted** in the working tree for inspection

---

## Owner Test Commands

```bash
# Validate policy
./scripts/setup.sh --policy-validate

# Compile inbound candidate (writes to /tmp, never live)
./scripts/setup.sh --policy-compile-preview

# Plan outbound (no mutation)
./scripts/setup.sh --policy-plan-outbound-preview

# Combined status
./scripts/setup.sh --policy-status-preview

# Legacy vs candidate comparison
./scripts/setup.sh --policy-compare-legacy

# Keystone parity
./scripts/setup.sh --check-keystone

# Run unified test suite
python3 scripts/test-security-policy.py

# Compare with legacy
python3 scripts/security-policy.py compare-legacy
```

---

## Migration Cutover (Future)

After owner approval:

1. Seed runtime policy: `cp shared/traefik/policy/security-policies.yml ${APPS_DATA}/shared/gateway/`
2. Update Traefik file-provider mount to `${APPS_DATA}/shared/gateway/traefik-config-runtime.yml`
3. Activate via `./scripts/setup.sh --refresh-security` (uses new engine)
4. Verify all services
5. Deprecate `gen-admin-rules.py` and `firewall.sh` (keep for rollback)

---

## Future Traefik Mount Plan (Empirically Verified)

**Current:** `shared/traefik/advanced:/traefik/config/advanced:ro` (contains `admin-routers.yml`)

**Future:** Single provider directory with the gateway as the watched directory:

```
shared/traefik/advanced   → /traefik/config/advanced:ro  (static middlewares)
${APPS_DATA}/shared/gateway → /traefik/config/gateway:ro (generated + symlinks)
```

**Traefik static configuration:**
```
--providers.file.directory=/traefik/config/gateway
--providers.file.watch=true
```

The gateway directory is the **only** watched provider directory. It contains:

| File | Origin | Role |
|------|--------|------|
| `traefik-config-runtime.yml` | Generated by `security-policy.py` | Dynamic routers + basicAuth middleware |
| `middlewares-security.yml` | Symlink to `../advanced/` | Approved static middlewares |
| `middlewares-authentik.yml` | Symlink to `../advanced/` | Authentik forwardAuth middleware |

It does **not** contain:

- `security-policies.yml` (policy input, never Traefik config)
- `egress-policies.conf` (legacy outbound, never Traefik config)
- Backups or temporary files
- `admin-routers.yml` (legacy, would define duplicate routers)

**File permissions:** mode `0640` on the generated file (root:operator), directory `0750` (root:operator). The operator reads; Traefik (root in container) reads.

Intended mode selection (never default to `0644` without owner review —
the generated file embeds a Basic Auth hash and the allowlist CIDRs):

```text
0600 when Traefik reads as the owning UID/root
0640 with deliberate group ownership when needed
never default to 0644 without owner review because the file contains a Basic Auth hash and allowlist CIDRs
```

**Hot reload after atomic replace:** **VERIFIED WORKS** — an atomic `os.replace()` on the host file is picked up by Traefik within seconds without restart. This was tested against `routetraefik:latest` (Traefik 3.7.17/3.8.1) with a disposable container using the API `/api/rawdata` to confirm new routers appear and old ones disappear. Bind-mounting a **single file** fails hot reload (container keeps stale inode); bind-mounting the **directory** and replacing the file works.

**Duplicate router prevention:** The static validation (`security-policy.py validate-provider`) fails if both `admin-routers.yml` and `traefik-config-runtime.yml` are present in the same provider directory. The cutover must remove `admin-routers.yml` from the watched path in the same change.

---

## Semantic Parity Required

The candidate is measured against the legacy implementation using
**semantic equivalence** — canonical router fields (rule, priority,
entryPoints, service, TLS, ordered middleware chain) and canonical
middleware fields (type, source ranges, Basic Auth presence, rate
average/period/burst, chain contents) — not a simple router count.
`compare-legacy` returns non-zero on any unexpected difference.

---

## Secret and Artifact Handling

- `TRAEFIK_BAAUTH` hash never printed in summaries
- `TRUSTED_IP` CIDRs never printed in summaries (count only)
- API keys, client secrets, passwords never logged
- Generated files use **fully resolved runtime values**, not placeholders
- Normal reports show only: trusted CIDR count, Basic Auth configured yes/no,
  router count, middleware count, unresolved placeholder count, validation result
- Test fixtures: RFC 5737 (IPv4) / RFC 3849 (IPv6) documentation ranges only

---

## Public-IP Parity

Add a real comparison command/test for deployment-host use:

```bash
legacy_ip="$(./scripts/public-ip.sh)"
candidate_ip="$(python3 scripts/security-policy.py detect-public-ip)"
test "$legacy_ip" = "$candidate_ip"
```

Do not print the value in reports. Report only match/mismatch.

Use mocks for:

```text
valid EGRESS_SELF_IP
invalid override
OCI metadata v2
OCI metadata timeout/failure
OCI v1 fallback if intentionally retained
external fallback
private/loopback/CGNAT/multicast rejection
```

If actual deployment-host comparison was not run, report `NOT RUN`, not parity.

---

## Keystone Python Status

Keep `keystone-check.sh` authoritative.

The Python checker may remain as a candidate, but two scripts both failing
because Keystone is unavailable is not parity evidence.

Report:

```text
Keystone Python conversion: NOT VALIDATED
Core unified policy cutover: not dependent on Keystone Python conversion
```

Do not remove the shell checker.

---

## Outbound Executor Status

The narrow privileged executor (`scripts/outbound-executor.py`) implements the
full outbound feature set, driven by the validated plan from
`scripts/security-policy.py plan-outbound --output`. The shell front end
`scripts/apply-outbound-rules.sh` dispatches to the engine and provides a
backward-compatible interface.

**Implemented and tested (482 unit tests + 41 isolated real-kernel tests pass):**

| Capability | Status | Notes |
|------------|--------|-------|
| Plan pre-apply validation (`validate-plan`) | ✓ READY | Schema, semantic comparison, TTL, container IP drift, IPv6 guard |
| Candidate chain/ipset construction & atomic activation | ✓ READY | Double-buffered chains (EGRESS_SHUB_A/B), temp ipset + swap |
| Last-known-good snapshot & rollback on any failure | ✓ READY | Captured before prepare, restored on verify/switch failure |
| Duplicate jump prevention | ✓ READY | Exactly one `shub-policy` jump in DOCKER-USER |
| Stale container-IP cleanup | ✓ READY | `remove` strips only managed rules; `remove-all` clears all |
| Global blocklist refresh with temp ipset & atomic swap | ✓ READY | All feeds must succeed; partial failure preserves old set |
| `restricted`, `internet`, `allow-blocked`, `allow-domain`, `block-domain`, public-IP hairpin | ✓ READY | Rule precedence matches legacy `firewall.sh` |
| Time-boxed `allow`/`revoke` with expiry | ✓ READY | Protected runtime state file (mode 0600); expires excluded from plans |
| Strict expiry via systemd timer reconciliation | ✓ READY (code) | See "Strict Exception Expiry" below; timer NOT installed |
| Read-only `status` with counters | ✓ READY | Redacted output; managed chain/ipset counts; packet/byte totals |
| `validate-plan` CLI command | ✓ READY | Read-only pre-apply check |
| `simulate-apply` (mock backend only) | ✓ READY | Full transaction against in-memory firewall |
| Legacy → candidate transition (`EGRESS_RETIRE_LEGACY=1`) | ✓ READY (isolated) | Retires only ServiceHub-owned legacy objects; foreign rules preserved |

**Still NOT RUN on real kernel:**

- Live `apply` against the **active host** `DOCKER-USER` — gated behind `GATED_APPLY=1` + explicit owner approval
- Live `firewall.sh` legacy cutover / retirement on the host
- systemd timer install/enable on the host (units rendered and validated only)
- `watch` daemon — documented as deferred optional capability
- Ubuntu staging validation with healthy disposable test containers

**Non-negotiable invariants preserved:**

- Never flushes `DOCKER-USER` or removes unrelated Docker/host rules
- Never removes the old active policy before a validated candidate is ready
- No duplicate jump rules on repeated apply
- `block-domain` overrides `allow-domain`, temporary exceptions, base allows
- Global block remains active for all containers except explicit `allow-blocked`
- Preserves `restricted` RFC1918 + host-public-IP hairpin behavior
- Prevents source-less `ACCEPT` (any rule depending on source requires a verified IPv4)
- Host-originated outbound traffic stays outside container policy
- Interruption/partial failure has a defined rollback path

The real-host mutating entry point remains disabled even if `GATED_APPLY=1` is
supplied. The legacy `scripts/firewall.sh` and `scripts/egress-policies.conf`
remain authoritative until a separately approved Ubuntu staging cutover.

---

## Outbound Preview Commands

```bash
./scripts/setup.sh --policy-plan-outbound-preview    # redacted summary
./scripts/setup.sh --policy-plan-outbound-preview --output /path  # protected detail
```

The default preview prints a **redacted summary only** (status, counts,
CIDR totals, service names, error reasons with container IDs and IPs
redacted). The `--output` flag writes the full plan YAML to a protected
file (mode 0600) with a sensitivity warning; nothing is printed to stdout.

The executor's `render` mode similarly requires explicit opt-in and never
prints by default. Normal `dry-run` remains counts-only.

---

## Outbound Terminology

Owner-facing wording uses **outbound** for container traffic leaving
ServiceHub. Technical legacy identifiers are **retained** for compatibility
and must not be renamed without an approved cutover:

```text
EGRESS_BLOCK_URL            (environment variable)
EGRESS_POLICIES             (firewall.sh policy-path override)
EGRESS_SELF_IP              (firewall.sh public-IP override)
EGRESS_RESTRICTED           (helper chain name)
scripts/firewall.sh         (live outbound executor)
scripts/egress-policies.conf (seed outbound policy file)
```

User-facing status lines, headings, warnings and help text use "Outbound:" /
"outbound" instead of "Egress:" / "egress". Rule comments (`egress-blocked`,
`egress-restricted`, `egress-allow-domain`, `egress-block-domain`,
`egress-exception`) stay as they are: the live `firewall.sh remove` routine
matches on those exact comment strings, so renaming them would orphan every
installed rule.

Historical ADRs keep their original `egress` wording.

---

## Strict Exception Expiry (Candidate)

The `outbound-exceptions.service` / `outbound-exceptions.timer` pair enforces
strict expiry of time-boxed exceptions without operator intervention:

- **Timer:** fires every 30s (`OnBootSec=30s`, `OnUnitActiveSec=30s`,
  `AccuracySec=1s`). Maximum enforcement delay is the timer interval plus
  service start time; the executor's `reconcile-exceptions` command is
  lock-safe with policy apply (same `flock`).
- **Reconciler scope:** only removes expired exception rules and drops expired
  records from the protected state file (`mode 0600`). It never rebuilds
  policies, refreshes the global blocklist, retires legacy rules, or invokes
  `remove-all`. The live backend refuses any mutation outside the managed
  exception rules when `reconcile-exceptions` mode is used.
- **Expiry semantics:** exceptions carry an explicit UTC `expiry` timestamp.
  At reconciliation, all entries with `expiry <= now` are removed from iptables
  (the `egress-exception` comment rules at the top of `DOCKER-USER`) and the
  state file. The operation is idempotent.
- **Observed isolated-test delay:** in mock and netns tests, a 10s TTL exception
  was removed on the reconciliation immediately after expiry (within the
  30s timer window). The actual production delay may be longer due to
  scheduler/service start latency — this is a timer-based enforcement, not a
  kernel-enforced expiry.
- **Not installed/enabled on host in this task.** Units are rendered by
  `scripts/install-outbound-timer.py --prefix /opt/containerd/serviceHub --state-dir /var/lib/servicehub/outbound --dry-run`
  and validated with `systemd-analyze verify`.

---

## Docker Validation: Production Enforcement vs Test Injection

**Production enforcement.** The live apply path in
`scripts/outbound-executor.py` (`apply_transaction`) always revalidates, in
order, before any netfilter mutation:

1. Full 64-character SHA-256 recomputation from the current authoritative
   policy (always the real controller — never a fixture);
2. Container identity: every planned container ID must still be running under
   its Compose service label in current Docker state;
3. Source IPv4: the planned IP set must exactly equal the container's current
   IPv4 addresses;
4. Docker IPv6 guard: daemon/network/container IPv6 exposure must be PASS.

**No environment bypass exists.** The former `EGRESS_SKIP_DOCKER_VALIDATION`
and `EGRESS_TEST_CONTEXT` flags are removed from the executor entirely. No
environment variable, marker file, namespace name or CLI argument can disable
steps 1–4 on a live backend. `setup.sh` passes a minimal `sudo env -i`
environment that cannot smuggle a bypass.

**Test injection.** The isolated namespace harness
(`scripts/validate-outbound-netns.sh`) supplies fixture Docker state through
`scripts/outbound-test-adapter.py`, which imports the executor as a Python
module and passes a fixture-backed `controller` object directly to
`apply_transaction(plan, backend, controller=fixture)`. The CLI entry point
(`cmd_apply`) always passes `controller=None`, so the injection is reachable
only from Python code that imports the module — never from the installed
production command line. Policy loading and the semantic comparison in
the adapter stay real, so plan equivalence checks are exercised in isolation too.

**Mock vs live backends.** `EGRESS_BACKEND=mock` routes every iptables/ipset
call to `scripts/mock-netfilter.py` (in-memory). `EGRESS_BACKEND=live`
executes real kernel commands. Backend selection is explicit; mutating modes
fail closed without it, and `EGRESS_MOCK_STATE` never implies a backend.

**Remaining owner gates.** Live apply on the host, legacy retirement
(`EGRESS_RETIRE_LEGACY=1` on the host) and systemd timer installation each
require separate owner approval.

---

## Scoped ServiceHub Rollback Procedure (Candidate)

The executor captures a last-known-good snapshot before any mutation and
restores it on any failure (prepare, verify-prepared, switch, verify-active,
cleanup). The snapshot is ServiceHub-scoped:

- **Managed objects captured:** `EGRESS_SHUB_{A,B}`, `EGRESS_SHUB_{A,B}R` chains,
  `egress_shub_blocked` / `egress_shub_blocked_tmp` ipsets, the single
  `shub-policy` jump in `DOCKER-USER`.
- **Legacy objects (optional):** when `EGRESS_RETIRE_LEGACY=1`, also captures
  the `EGRESS_RESTRICTED` chain, `blocked` ipset, and legacy `egress-*` jumps
  in `DOCKER-USER`, so a failed transition restores the previous **effective**
  policy.
- **Restore order:** ipsets first (rules reference them), then chains, then
  the managed jump. Unrelated Docker/host rules are never touched.
- **Verification after restore:** the `verify-active` step (or a manual
  `./scripts/setup.sh --policy-status-preview`) confirms the effective
  allow/block behavior matches the restored state.
- **If scoped recovery fails:** do NOT blindly run `iptables-restore <
  full-host-snapshot` — Docker may have modified unrelated chains. Escalate
  to owner with the protected snapshot directory (`/tmp/egress-rollback-*/`)
  and the live `firewall.sh` reference for manual reconstruction.

**Tested in isolation:** 41/41 real-kernel namespace tests pass, including
forced failures at prepare, ipset swap, candidate verify, jump switch,
active verify, and legacy retirement; all assert rollback restores the
previous effective policy.

---

## Outbound Validation Summary

| Check | Result |
|-------|--------|
| Unit tests (mock + logic) | 507 pass / 0 fail |
| Isolated real-kernel namespace | 41 pass / 0 fail |
| Legacy → candidate transition | 11/11 pass in isolation |
| Strict exception expiry | validated in mock + netns (not on host timer) |
| Host `DOCKER-USER` / ipset unchanged | confirmed |
| `sudo -E` removed from setup.sh | confirmed (`env -i` with explicit vars) |
| Full SHA-256 checksums everywhere | confirmed, revalidated at apply |
| Docker-validation bypass flags | removed from executor; no env/CLI bypass |
| Docker identity / IPv4 / IPv6 checks | enforced on live apply, rejected pre-mutation |
| Mock backend selection | explicit only (`EGRESS_BACKEND=mock`); no leakage |
| Rollback procedure | ServiceHub-scoped, tested, documented |

---

## Conclusion

This candidate provides a unified, versioned, testable security policy
engine that runs in parallel with the current implementation. It is
ready for owner testing but **not activated**.

**Unified cutover: not approved.** The legacy generator and firewall
remain authoritative, and the legacy scripts remain required.

---

**Required final status:**

```text
FOCUSED OUTBOUND CORRECTIONS VALIDATED IN ISOLATION — READY FOR OWNER REVIEW
LIVE APPLY NOT RUN; NO COMMIT
```