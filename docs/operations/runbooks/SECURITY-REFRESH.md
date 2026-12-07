---
project: ServiceHub
project_code: SVCHUB
document_type: OPS
document_id: SECURITY-REFRESH
title: ServiceHub Security Refresh and Egress Operations
version: "1.0"
status: Active
lifecycle_stage: Operations
owner: George Li
maintainer: George Li
created: 2026-12-07
updated: 2026-12-07
tags:
  - servicehub
  - operations
  - security
  - traefik
  - egress
  - firewall
related_documents:
  - DEPLOYMENT
  - EGRESS-CONTROLS
  - TRAEFIK
  - GRAFANA
  - WORDPRESS
  - ADR-009
  - ADR-010
---

# ServiceHub Security Refresh and Egress Operations

Operator runbook for changing inbound access control (Traefik allowlists) and outbound egress policy (host firewall).

> **Runtime validation status: PENDING.** The workflow in this runbook has not yet been exercised on the ServiceHub deployment host. Run the [deployment-host validation checklist](#deployment-host-validation-checklist) before relying on it.

## Two separate responsibilities

ServiceHub has two independent security control planes. Do not conflate them.

| | Inbound web access control | Outbound container egress control |
|---|---|---|
| **What it protects** | Who may reach Traefik and the admin surfaces | Where containers may send traffic |
| **Enforced by** | Traefik routers + middleware | `scripts/firewall.sh` in the Docker `DOCKER-USER` chain |
| **Configuration** | `shared/traefik/advanced/admin-routers.yml` (generated, git-ignored) | `${APPS_DATA}/shared/gateway/egress-policies.conf` (runtime, git-ignored) |
| **Source of truth in git** | `scripts/gen-admin-rules.py` + `.env` | `scripts/egress-policies.conf` (seed only) |
| **Applies to** | The host's inbound connections | Container traffic only — **host outbound traffic is unaffected** |
| **Operator command** | `./scripts/setup.sh --refresh-security` | `./scripts/setup.sh --apply-firewall` |

`firewall.sh` is **not** a replacement for Traefik allowlists, and Traefik allowlists are **not** a replacement for egress policy. WordPress needs `firewall.sh` even though it has no inbound IP allowlist.

## Trusted client CIDRs versus trusted proxy CIDRs

Two distinct variables, deliberately not shared:

| Variable | Purpose | Current value |
|---|---|---|
| `TRUSTED_IP` | Admin **allowlist** — which client IPs may reach Grafana and the Traefik dashboard | Operator-managed CIDR list |
| `TRAEFIK_TRUSTED_PROXY_CIDRS` | `forwardedHeaders.trustedIPs` — which upstreams may set `X-Forwarded-For` | **Empty** (direct Internet → Traefik) |

With `TRAEFIK_TRUSTED_PROXY_CIDRS` empty, Traefik ignores any client-supplied `X-Forwarded-For` and uses the direct remote address as the client IP. This preserves ADR-010 `traffic_origin` classification (`self`/`internal`/`external`) and the Alloy GeoIP enrichment, which both key off Traefik's `ClientHost`.

Set `TRAEFIK_TRUSTED_PROXY_CIDRS` **only** after a real upstream HTTP reverse proxy or load balancer is verified in the request path. Changing it requires a `routetraefik` recreate (it is a static entrypoint flag, not file-provider config).

## The setup command interface

| Command | Effect | Root? |
|---|---|---|
| `./scripts/setup.sh` | Merge `env.example` into `.env`, generate secrets, seed runtime files, regenerate admin rules. **Does not** apply firewall rules and does not recreate the stack. | No |
| `./scripts/setup.sh --refresh-security` | **The approved operator workflow.** Validate `.env` → regenerate admin rules atomically → confirm Traefik activation → firewall selftest → apply egress rules → verify service health → redacted summary. | Yes (`sudo` for the firewall apply) |
| `./scripts/setup.sh --apply-firewall` | Validate the policy file, run the firewall selftest, apply egress rules, print status. No Compose changes. | Yes |
| `./scripts/setup.sh --validate-only` | Dry-run every validation. No runtime mutation. Exits non-zero on any failure. | No |
| `./scripts/setup.sh --status` | Redacted status summary. | No |
| `./scripts/setup.sh --help` | Usage, examples, privilege requirements. | No |

`sudo` is only needed for the egress firewall operations (the `DOCKER-USER` chain). `scripts/firewall.sh` escalates itself via `sudo` when it is not already root; `setup.sh` calls it through `sudo` explicitly so the requirement is visible rather than implicit. **Never store or echo a sudo password.**

## Changing the trusted IP (admin allowlist)

The old and new addresses should **overlap temporarily** during an address change, so you are never locked out mid-change.

```text
1. Determine the new client source IP from the actual access path
   (the address the request arrives from — not a resolver lookup).

2. Add the new CIDR ALONGSIDE the old CIDR in .env:
       TRUSTED_IP="<old-cidr>, <new-cidr>"

3. Validate before changing anything:
       ./scripts/setup.sh --validate-only

4. Apply:
       ./scripts/setup.sh --refresh-security

5. Wait for healthy status — normally seconds, under one minute:
       ./scripts/setup.sh --status

6. Test Grafana and the Traefik dashboard FROM THE NEW ADDRESS.
   Both must reach the login / Basic Auth challenge.

7. Confirm a DENIED network is still blocked (e.g. Grafana returns 403
   for a non-allowlisted source).

8. Only after step 6 and 7 succeed, remove the old CIDR:
       TRUSTED_IP="<new-cidr>"

9. Repeat validate and refresh:
       ./scripts/setup.sh --validate-only
       ./scripts/setup.sh --refresh-security
```

There is **no DNS propagation wait** for an allowlist-only update — the change is applied at the Traefik file provider, not at a resolver.

### What the refresh does under the hood

```text
1. validate .env (required variables, TRUSTED_IP CIDR syntax, no 0.0.0.0/0)
2. generate admin-routers.yml into a temp file
3. validate the temp file is valid YAML
4. compare with the live file; identical -> no replacement, no reload
5. different -> keep a .bak of the last known-good file, install atomically
6. confirm the Traefik file-provider reload
7. reload not confirmed -> recreate ONLY routetraefik, then re-verify
8. activation still failed -> restore the .bak, return non-zero
9. firewall selftest
10. apply egress rules
11. verify routetraefik / obsvcegrafana / webappwpress health
12. print a redacted summary
```

Step 8 is why a bad allowlist cannot leave the stack with a broken Traefik. Firewall changes are **not** applied after an unverified Traefik update (step 9 runs only after step 8 passes).

> **Traefik reload detection.** The Traefik file provider is **silent on success** — it emits no log message at any level when a configuration file loads correctly. There is no "Configuration loaded from file" message to grep for. Confirmation is therefore *negative*: the refresh succeeds when (a) no file-provider ERROR appears in the log window and (b) `traefik healthcheck --ping` passes. The errors that indicate a rejected configuration are:
>
> ```text
> providerName=file.*Error while building configuration
> providerName=file.*Error occurred during watcher callback
> providerName=file.*Watcher event error
> providerName=file.*error reading configuration file
> ```
>
> To inspect them yourself after a refresh:
>
> ```bash
> docker compose logs --since 5m routetraefik | grep -iE "providerName=file.*(error|warn)"
> ```

## Runtime egress policy is preserved

The repository default [`scripts/egress-policies.conf`](../../../scripts/egress-policies.conf) is a **seed**. `setup.sh` copies it to `${APPS_DATA}/shared/gateway/egress-policies.conf` **once**, when the runtime copy is absent. After that:

- `setup.sh` never overwrites the runtime copy — operator `allow-domain` / `block-domain` edits survive every setup and refresh.
- Editing the repository copy has no effect on an already-seeded host.
- When the repository default changes, the runtime copy is left alone and the difference must be reconciled by hand.

Current defaults:

| Service | Policy | Meaning |
|---|---|---|
| `webappwpress` | `internet` | Full outbound internet minus the global blocked ranges. WordPress needs this for core/plugin/theme updates, Wordfence and vulnerability feeds, approved SMTP/email APIs, package and signature downloads, and approved external integrations. |
| `webappconf` | `restricted` | Optional Confluence rollback only — RFC1918 plus the host's own public IP (hairpin). Not the default homepage. |
| `devopsrunner` | `allow-domain data.forgejo.org` | Forgejo Actions runner action downloads. |

WordPress is deliberately **not** given `allow-blocked`. A restrictive domain allowlist for WordPress is deferred until real destinations are measured.

## Egress enforcement and container recreations

Egress rules are keyed to **container IP addresses**. A container that is recreated may get a different address, and its old rules become stale — the exact failure behind the 2026-10-06 incident where a Forgejo runner inherited a stale `restricted` jump and lost access to `data.forgejo.org`.

Two options:

- **Watcher installed** (`systemctl is-active servicehub-egress-watch`): policies re-apply automatically on address changes. `setup.sh --refresh-security` does not create a second watcher.
- **Watcher not installed** (current OCI state): after **every** container recreation (deploy, recreate, reboot), run:

  ```bash
  ./scripts/setup.sh --apply-firewall
  ```

Installing the watch unit is an owner decision — it needs a root-managed systemd unit outside this repository.

## Lockout recovery

If a bad allowlist change locks you out of Grafana or the Traefik dashboard:

```bash
# 1. Restore the previous .env (keep the backup off the repository and out of issue reports)
cp /path/to/your/backup/.env .env

# 2. Validate
./scripts/setup.sh --validate-only

# 3. Re-apply
./scripts/setup.sh --refresh-security

# 4. Verify
./scripts/setup.sh --status
```

Do **not** restart the whole stack. The refresh touches only `routetraefik` (and only when hot reload fails).

If the generated `admin-routers.yml` itself is bad, `setup.sh` keeps `admin-routers.yml.bak` (the last known-good file) and restores it automatically when activation fails. To restore it manually:

```bash
cp shared/traefik/advanced/admin-routers.yml.bak shared/traefik/advanced/admin-routers.yml
docker compose up -d --no-deps --force-recreate routetraefik
```

## Rollback

**Bad trusted-IP change**

```bash
cp <backup>/.env .env
./scripts/setup.sh --validate-only
./scripts/setup.sh --refresh-security
```

**Bad generated admin rules**

```bash
# setup.sh restores the .bak automatically on activation failure.
# Manual restore:
cp shared/traefik/advanced/admin-routers.yml.bak shared/traefik/advanced/admin-routers.yml
docker compose up -d --no-deps --force-recreate routetraefik
docker compose logs --tail 50 routetraefik
```

**Bad egress policy apply**

```bash
# Restore the previous runtime policy
cp <backup>/egress-policies.conf "${APPS_DATA}/shared/gateway/egress-policies.conf"

# Re-apply
./scripts/setup.sh --apply-firewall
```

**Reverting these commits** — revert newest first:

```bash
git revert fa2ea33 <newer-commit> ...
```

Never use `docker compose down -v`.

## Redacted troubleshooting

`./scripts/setup.sh --status` is safe to run and to paste into an issue report. It prints:

```text
.env: loaded
  TRUSTED_IP entries: <count>          # count only, never the values
  TRAEFIK_BAAUTH: configured | NOT SET
Admin rules: present
  current: yes | no (out of sync with .env)
routetraefik: <status>
obsvcegrafana: <status>
webappwpress: <status>
Firewall: selftest OK | FAILED
Egress policy: runtime file present
  webappwpress: internet
  webappconf: restricted
Global blocklist: <count> CIDRs
Watcher: active (servicehub-egress-watch) | not configured
```

**Never paste actual CIDRs, password hashes, tokens, or a full `.env` into an issue report or a commit.**

For deeper diagnosis:

```bash
# Traefik reload errors (configuration rejected?)
docker compose logs --tail 100 routetraefik | grep -iE "error|configuration loaded"

# Which admin routers are live
curl -s http://localhost:8080/api/rawdata | head -c 2000   # local dashboard API, trusted source only

# Egress rules and counters
sudo ./scripts/firewall.sh status
```

## Deployment-host validation checklist

Run on the ServiceHub host. **Do not claim readiness until every item passes.**

```bash
# 0. Back up .env without printing it
cp .env ".env.bak.$(date +%Y%m%d-%H%M%S)"

# 1. Static checks
./scripts/setup.sh --validate-only
./scripts/setup.sh --status

# 2. Add the new real trusted CIDR ALONGSIDE the old one in .env (owner-managed)

# 3. Refresh
./scripts/setup.sh --refresh-security

# 4. Confirm the activation path (hot reload or targeted recreate)
docker compose logs --tail 100 routetraefik | grep -iE "error|configuration loaded"

# 5. From an ALLOWED address:
#    - Grafana reaches its login page (HTTP 200)
curl -sS -o /dev/null -w '%{http_code}\n' "https://${OBSERVABILITY_DOMAIN}/login"
#    - Traefik dashboard returns a Basic Auth challenge (HTTP 401)
curl -sS -o /dev/null -w '%{http_code}\n' "https://${TRAEFIK_DOMAIN}/"

# 6. From a DENIED address:
#    - Grafana is rejected by Traefik (HTTP 403)
#    - Traefik dashboard is rejected (HTTP 403 or the login redirect)

# 7. From an ALLOWED address with valid Basic Auth credentials:
curl -sS -u "user:password" -o /dev/null -w '%{http_code}\n' "https://${TRAEFIK_DOMAIN}/api/overview"

# 8. WordPress and Keystone remain PUBLIC (no allowlist, no Basic Auth):
curl -sS -o /dev/null -w '%{http_code}\n' "https://${WORKSPACE_DOMAIN}/"
curl -sS -o /dev/null -w '%{http_code}\n' "https://${WORKSPACE_DOMAIN}/wenisch-tech/keystone-oidc/.well-known/openid-configuration"
curl -sS -o /dev/null -w '%{http_code}\n' "https://${WORKSPACE_DOMAIN}/wenisch-tech/keystone-oidc/oauth/jwks"
bash scripts/keystone-check.sh

# 9. Client-IP and traffic_origin regression:
docker compose logs --tail 200 routetraefik | grep -o '"ClientHost":"[^"]*"' | sort -u | head
#    Confirm the ClientHost values are the real client addresses (not the
#    container gateway) and that no X-Forwarded-For from an untrusted source
#    is being honoured.

# 10. Egress enforcement after the refresh:
sudo ./scripts/firewall.sh status
#    - webappwpress rules present
#    - global blocklist set populated
#    - counters increment on traffic

# 11. WordPress outbound update/security endpoints still reachable:
docker compose exec webappwpress wget -qO- --timeout=10 https://api.wordpress.org/core/version-check/1.7/ | head -c 120

# 12. Global blocked ranges still blocked from containers:
#    (pick a CIDR from the blocklist and try to reach it from a container)

# 13. Host outbound traffic unaffected:
curl -sS -o /dev/null -w '%{http_code}\n' https://api.wordpress.org/ --max-time 10

# 14. Only after steps 5-13 pass, remove the OLD CIDR from .env and repeat
#    ./scripts/setup.sh --validate-only && ./scripts/setup.sh --refresh-security
```

## See also

- [Traefik](services/traefik.md) — routers, middlewares, client-IP strategy
- [Container egress controls](EGRESS-CONTROLS.md) — firewall policy model
- [Deployment](runbooks/DEPLOYMENT.md) — deploy workflow
- [Grafana](services/grafana.md) — allowlist + built-in auth
- [WordPress](services/wordpress.md) — public access rationale
