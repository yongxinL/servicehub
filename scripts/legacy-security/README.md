# Legacy Security Scripts — Reference Copies

This directory contains read-only reference copies of the legacy security scripts
as they existed at commit `38bb031` (branch `dev/adr-012-wordpress-oidc-mariadb`).

## Files (all marked `REFERENCE ONLY — NOT ACTIVE`)

| File | Original Path | Purpose |
|------|---------------|---------|
| `gen-admin-rules.py` | `scripts/gen-admin-rules.py` | Inbound Traefik admin router generation |
| `test-gen-admin-rules.py` | `scripts/test-gen-admin-rules.py` | Tests for the legacy inbound generator |
| `firewall.sh` | `scripts/firewall.sh` | Outbound egress firewall executor (authoritative) |
| `egress-policies.conf` | `scripts/egress-policies.conf` | Seed outbound policy file |
| `public-ip.sh` | `scripts/public-ip.sh` | Public IPv4 detection (sourced) |
| `check-traefik-client-ip.sh` | `scripts/check-traefik-client-ip.sh` | Client-IP topology regression check |
| `keystone-check.sh` | `scripts/keystone-check.sh` | Authoritative Keystone OIDC readiness check |

## Active Authorities

**These original paths remain the ACTIVE, callable implementations:**

- `scripts/setup.sh --refresh-security` → calls `scripts/gen-admin-rules.py` + `scripts/firewall.sh`
- `scripts/setup.sh --apply-firewall` → calls `scripts/firewall.sh apply`
- `scripts/setup.sh --check-keystone` → calls `scripts/keystone-check.sh` (authoritative)
- Forgejo backup workflow `.forgejo/workflows/71-backup.yml` → copies `${APPS_DATA}/shared/gateway/egress-policies.conf`
- systemd unit `servicehub-egress-watch` (if installed) → runs `scripts/firewall.sh watch`
- Traefik file-provider mount → watches `shared/traefik/advanced/admin-routers.yml`

## Candidate Replacements (not yet active)

| Legacy | Candidate | Status |
|--------|-----------|--------|
| `gen-admin-rules.py` | `security-policy.py compile-inbound` | Parity achieved; Grafana deferred |
| `firewall.sh apply` | `security-policy.py plan-outbound` + `apply-outbound-rules.sh` | Rendering validated; apply gated |
| `firewall.sh watch` | Not yet implemented | Documented gap |
| `firewall.sh blocked-refresh` | Not yet implemented | Documented gap |
| `firewall.sh allow/revoke/remove` | Not yet implemented | Documented gap |
| `keystone-check.sh` | `keystone-check.py` | Candidate only; shell remains authoritative |

## Cutover Gates

Before any legacy script is retired, the owner must approve:

1. All test gates pass (`python3 scripts/test-security-policy.py`)
2. Legacy comparison → `PARITY ACHIEVED` (`python3 scripts/security-policy.py compare-legacy`)
3. Manual staging validation
4. Explicit owner approval recorded in governance records

**Do not remove or alter the active scripts at `scripts/` until then.**
