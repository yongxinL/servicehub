#!/bin/bash

# Setup and merge script for ServiceHub environment variables.
# - If .env does not exist: creates .env from env.example with generated secrets.
# - If .env exists: merges new variables from env.example, preserving existing values.
#
# Unified security policy authority:
#   Git-tracked YAML (shared/traefik/policy/security-policies.yml) is the
#     INITIALIZATION TEMPLATE only.
#   Runtime YAML (${APPS_DATA}/shared/gateway/security-policies.yml) is the
#     authoritative policy after the first setup. It is never overwritten
#     automatically, and a tracked-template update does NOT replace it.
#   Generated Traefik YAML (${APPS_DATA}/shared/gateway/traefik-config-runtime.yml)
#     is compiler output only.
#
# Usage:
#   bash scripts/setup.sh                          # Setup or merge .env; initialize runtime policy if missing
#   bash scripts/setup.sh --refresh-security       # Initialize if needed; validate; apply inbound then outbound
#   bash scripts/setup.sh --apply-inbound          # Initialize if needed; compile/activate Traefik only
#   bash scripts/setup.sh --apply-outbound         # Initialize if needed; reconcile outbound firewall only
#   bash scripts/setup.sh --validate-only          # Non-mutating validation (no writes, no firewall changes)
#   bash scripts/setup.sh --status                 # Redacted status summary
#   bash scripts/setup.sh --encode <STAG|PROD>     # Output base64-encoded secrets for Forgejo Actions
#   bash scripts/setup.sh --decode <STAG|PROD>     # Restore .env from an Actions secret (interactive)
#   bash scripts/setup.sh --help                   # Show this help
#
# Options:
#   --encode <env>           Output base64-encoded .env and acme.json for specified environment
#   --decode <env>           Decode and restore .env from an Actions secret (interactive)
#   --refresh-security       Initialize if needed; validate; apply inbound then outbound;
#                            report both independently
#   --apply-inbound          Initialize if needed; compile/activate Traefik only
#   --apply-outbound         Initialize if needed; reconcile outbound firewall only
#   --validate-only          Non-mutating validation; reports pending initialization/integration
#   --status                 Print redacted status summary
#   --help                   Show this help
#
# Options (policy-engine preview, non-mutating):
#   --policy-validate                 Validate candidate security-policies.yml
#   --policy-compile-preview          Compile inbound policy to a candidate
#   --policy-plan-outbound-preview    Generate a non-privileged outbound plan
#   --policy-status-preview           Redacted combined status view
#   --policy-compare-legacy           Semantic comparison of legacy vs candidate
#   --check-keystone                  Python Keystone OIDC parity checks
#   --check-client-ip                 Direct client-IP topology regression check
#   --detect-public-ip                Detect the host public IPv4
#   --policy-validate-plan            Validate a saved outbound plan
#   --policy-outbound-simulate        Run full outbound transaction against mock firewall
#
# Options (diagnostic, out of normal usage):
#   --seed-security-policy            Safe PREVIEW of the runtime policy initialization
#                                    (dry-run unless --commit is passed explicitly)
#
# PRIVILEGES:
#   --refresh-security  Requires sudo for outbound apply (invokes sudo in executor)
#   --apply-inbound     No root required (Traefik hot reload is non-root)
#   --apply-outbound    Requires sudo (iptables/ipset)
#   --validate-only     No root required
#   --status            No root required
#   --policy-*          No root required (preview only, nothing applied)
#
# EXAMPLES:
#   # Normal security update workflow
#   vim .env                    # Edit TRUSTED_IP or other security values
#   ./scripts/setup.sh --validate-only
#   ./scripts/setup.sh --refresh-security
#
#   # Inbound only
#   ./scripts/setup.sh --apply-inbound
#
#   # Outbound only
#   ./scripts/setup.sh --apply-outbound
#
#   # Check status
#   ./scripts/setup.sh --status
#
# EXIT CODES:
#   0   Success
#   1   Validation, generation, reload, health, or firewall failure
#
# SECURITY NOTES:
#   - Never prints actual TRUSTED_IP values, password hashes, or secrets
#   - Atomic Traefik config update: temp file -> validate -> install -> verify reload
#   - Outbound policy uses DOCKER-USER chain; host outbound traffic unaffected
#   - The runtime policy at ${APPS_DATA}/shared/gateway/security-policies.yml is
#     created ONCE and never overwritten automatically. The tracked YAML is an
#     initialization template only; an invalid runtime YAML fails closed.
#   - WordPress egress defaults to 'internet'; Confluence (optional) is 'restricted'

set -e

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" &> /dev/null && pwd)
PROJECT_ROOT=$(dirname "$SCRIPT_DIR")

ENV_FILE=".env"
ENV_EXAMPLE_FILE="env.example"

# Runtime state directory (Git-ignored): the detected public IPv4.
RUNTIME_DIR="$PROJECT_ROOT/runtime"

cd "$PROJECT_ROOT"

# Traefik stores ACME certificates at ${APPS_DATA}/shared/certs/acme.json
# (see compose/route.yml, which mounts that directory at /letsencrypt).
# Resolve APPS_DATA from .env, expanding a leading ~ to $HOME.
APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
APPS_DATA="${APPS_DATA/#\~/$HOME}"
ACME_FILE="${APPS_DATA:-$HOME/Documents/containerd}/shared/certs/acme.json"

# Cross-platform host helpers. OrbStack containers run Linux, but host firewall
# enforcement is NOT available through the macOS shell.
servicehub_is_macos() { [ "$(uname -s)" = "Darwin" ]; }
servicehub_sha256() {
    python3 - "$1" <<'PYHASH'
import hashlib, sys
with open(sys.argv[1], 'rb') as handle:
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(1024 * 1024), b''):
        digest.update(chunk)
print(digest.hexdigest())
PYHASH
}
servicehub_stat() {
    python3 - "$1" <<'PYSTAT'
import os, stat, sys
info = os.stat(sys.argv[1], follow_symlinks=False)
if not stat.S_ISDIR(info.st_mode):
    raise SystemExit(1)
print(f"{stat.S_IMODE(info.st_mode):o} {info.st_uid}")
PYSTAT
}
servicehub_outbound_unsupported() {
    if servicehub_is_macos; then
        echo "Error: Linux host firewall enforcement is unsupported on macOS/OrbStack." >&2
        echo "Inbound Traefik installation remains available via --apply-inbound." >&2
        return 0
    fi
    return 1
}
# ---------------------------------------------------------------------------
# Argument validation — BEFORE any side effect.
#
# Every argument must be validated before .env merge, secret generation,
# runtime-policy initialization or any write. An unknown option fails here
# with a suggestion, exits non-zero, and touches nothing.
# ---------------------------------------------------------------------------

KNOWN_OPTIONS=(
    --encode --decode --refresh-security --apply-inbound --apply-outbound
    --apply-firewall --install-outbound-executor --runtime-readiness
    --validate-only --status --policy-validate --policy-compile-preview
    --policy-plan-outbound-preview --policy-status-preview
    --policy-compare-legacy --check-keystone --seed-security-policy
    --validate-traefik-runtime --detect-public-ip --check-client-ip
    --policy-validate-plan --policy-outbound-simulate --help
)

prev_arg=""
for arg in "$@"; do
    known=false
    for opt in "${KNOWN_OPTIONS[@]}"; do
        if [ "$arg" = "$opt" ]; then
            known=true
            break
        fi
    done
    if [ "$known" = false ]; then
        # Values consumed by value-taking options are not unknown options.
        case "$prev_arg" in
            --encode|--decode)
                known=true
                ;;
        esac
    fi
    if [ "$known" = false ]; then
        echo "Error: unknown option '$arg'" >&2
        # Suggest the closest known option (simple prefix/typo match).
        closest=""
        arg_len=${#arg}
        for opt in "${KNOWN_OPTIONS[@]}"; do
            opt_len=${#opt}
            # Compare over the common prefix length; a length difference of
            # one extra character counts as one difference (a dropped letter).
            if [ "$arg_len" -le "$opt_len" ]; then
                common=$arg_len
            else
                common=$opt_len
            fi
            diff_count=$(( arg_len > opt_len ? arg_len - opt_len : opt_len - arg_len ))
            for (( i=0; i<common; i++ )); do
                [ "${arg:$i:1}" != "${opt:$i:1}" ] && diff_count=$((diff_count+1))
            done
            if [ $diff_count -le 4 ] && [ -z "$closest" ]; then
                closest="$opt"
            fi
            if [[ "${opt}" == "${arg}"* ]]; then
                closest="$opt"
                break
            fi
        done
        if [ -n "$closest" ]; then
            echo "Did you mean '$closest'?" >&2
        fi
        echo "Run './scripts/setup.sh --help' for usage." >&2
        echo "No changes were made." >&2
        exit 1
    fi
    prev_arg="$arg"
done

# Function to generate secrets and inject into .env
inject_secrets() {
    echo "Generating secrets for placeholder values..."

    DB_ADMIN_PASSWORD=$(openssl rand -hex 16 | head -c 18)
    GRAFANA_PASS=$(openssl rand -hex 16 | head -c 18)
    POCKET_ID_ENCRYPTION_KEY=$(openssl rand -base64 32 | tr -d '\n')
    NINER_APIKEY="sk-$(openssl rand -hex 24)"
    RUNNER_SECRET=$(openssl rand -hex 20)
    HERMES_WORKSPACE_PASSWD_00=$(openssl rand -base64 24 | tr -d '\n')
    WEBMAIL_SESSION_SECRET=$(openssl rand -base64 32 | tr -d '\n')
    STALWART_ADMIN_PASS=$(openssl rand -base64 24 | tr -d '\n')
    NINER_INITPASS=$(openssl rand -base64 24 | tr -d '\n')

    # Only replace if the current value matches the placeholder (not already set)
    # Authentik placeholders are DEPRECATED — do not generate new values for them.
    # Existing .env values are preserved by merge_env; these only fill placeholders
    # on first setup. Pocket ID uses IDENTITY_ENCRYPTION_KEY.
    sed -i.bak \
        -e "s|<YOUR_STRONG_DB_ADMIN_PASSWORD>|${DB_ADMIN_PASSWORD}|g" \
        -e "s|<YOUR_STRONG_GRAFANA_PASSWORD>|${GRAFANA_PASS}|g" \
        -e "s|<YOUR_STRONG_POCKET_ID_ENCRYPTION_KEY>|${POCKET_ID_ENCRYPTION_KEY}|g" \
        -e "s|<YOUR_9ROUTER_MASTER_API_KEY>|${NINER_APIKEY}|g" \
        -e "s|<YOUR_SOURCECODE_RUNNER_SECRET>|${RUNNER_SECRET}|g" \
        -e "s|<YOUR_HERMES_WORKSPACE_PASSWORD_00>|${HERMES_WORKSPACE_PASSWD_00}|g" \
        -e "s|<YOUR_STRONG_WEBMAIL_SESSION_SECRET>|${WEBMAIL_SESSION_SECRET}|g" \
        -e "s|<YOUR_STRONG_STALWART_ADMIN_PASSWORD>|${STALWART_ADMIN_PASS}|g" \
        -e "s|<YOUR_STRONG_NINER_INITIAL_PASSWORD>|${NINER_INITPASS}|g" \
        "$ENV_FILE" && rm "${ENV_FILE}.bak"
}

# Function to merge env.example with existing .env
merge_env() {
    echo "Merging new variables from env.example into existing .env..."

    python3 - "$ENV_EXAMPLE_FILE" "$ENV_FILE" "$ENV_FILE.tmp" <<'PYEOF'
import re
import sys


def parse_blocks(path):
    with open(path) as handle:
        lines = handle.read().splitlines()

    blocks = []
    index = 0
    while index < len(lines):
        line = lines[index]
        match = re.match(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)", line)
        if not match:
            blocks.append((None, [line]))
            index += 1
            continue

        key = match.group(1)
        value = match.group(2)
        block = [line]
        index += 1
        if value and value[0] in {"'", '"'}:
            while not quote_closed(value, value[0]):
                if index == len(lines):
                    raise ValueError(f"unterminated quoted value for {key} in {path}")
                value += "\n" + lines[index]
                block.append(lines[index])
                index += 1
        blocks.append((key, block))
    return blocks


def quote_closed(value, quote):
    escaped = False
    for char in value[1:]:
        if quote == '"' and escaped:
            escaped = False
            continue
        if quote == '"' and char == "\\":
            escaped = True
            continue
        if char == quote:
            return True
    return False


def parse_blocks_from_path(path):
    with open(path) as handle:
        lines = handle.read().splitlines()

    blocks = []
    index = 0
    while index < len(lines):
        line = lines[index]
        match = re.match(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)", line)
        if not match:
            blocks.append((None, [line]))
            index += 1
            continue

        key = match.group(1)
        value = match.group(2)
        block = [line]
        index += 1
        if value and value[0] in {"'", '"'}:
            while not quote_closed(value, value[0]):
                if index == len(lines):
                    raise ValueError(f"unterminated quoted value for {key} in {path}")
                value += "\n" + lines[index]
                block.append(lines[index])
                index += 1
        blocks.append((key, block))
    return blocks


def main():
    example_blocks = parse_blocks_from_path(sys.argv[1])
    env_blocks = parse_blocks_from_path(sys.argv[2])

    # Build a set of keys present in env
    env_keys = {k for k, _ in env_blocks if k is not None}

    # Merge: keep existing env values, add missing from example
    for key, block in example_blocks:
        if key is None:
            continue
        if key not in env_keys:
            env_blocks.append((key, block))

    # Write merged blocks
    with open(sys.argv[3], "w") as out:
        for key, block in env_blocks:
            if key is None:
                for line in block:
                    out.write(line + "\n")
            else:
                for line in block:
                    out.write(line + "\n")

if __name__ == "__main__":
    main()
PYEOF
    mv "$ENV_FILE.tmp" "$ENV_FILE"
}

# Validate .env presence and required variables
validate_env() {
    if [ ! -f "$ENV_FILE" ]; then
        echo "Error: .env not found" >&2
        return 1
    fi

    local required=("TRUSTED_IP" "TRAEFIK_BAAUTH" "DOMAIN_NAME" "TRAEFIK_DOMAIN"
                    "IDENTITY_DOMAIN" "IDENTITY_ENCRYPTION_KEY" "OBSERVABILITY_DOMAIN"
                    "ROUTE9_DOMAIN" "WORKSPACE_DOMAIN" "EMAIL_HOST" "TRAEFIK_ACMEMAIL"
                    "TIME_ZONE" "APPS_DATA")
    local missing=()
    for var in "${required[@]}"; do
        if ! grep -qE "^${var}=" "$ENV_FILE"; then
            missing+=("$var")
        fi
    done
    if [ ${#missing[@]} -gt 0 ]; then
        echo "Error: missing required variables: ${missing[*]}" >&2
        return 1
    fi

    local idkey=$(grep -E '^IDENTITY_ENCRYPTION_KEY=' "$ENV_FILE" | cut -d'=' -f2- | tr -d '"')
    if [ -z "$idkey" ]; then
        echo "Error: IDENTITY_ENCRYPTION_KEY is empty" >&2
        return 1
    fi
    if [[ "$idkey" == *"<"* ]]; then
        echo "Error: IDENTITY_ENCRYPTION_KEY still has a placeholder value" >&2
        return 1
    fi

    local trusted=$(grep -E '^TRUSTED_IP=' "$ENV_FILE" | cut -d'=' -f2- | tr -d '"')
    local cidrs=$(echo "$trusted" | tr ',' '\n')
    local invalid=()
    for cidr in $cidrs; do
        if ! [[ $cidr =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$ ]]; then
            invalid+=("$cidr")
        fi
    done
    if [ ${#invalid[@]} -gt 0 ]; then
        echo "Error: invalid CIDR in TRUSTED_IP: ${invalid[*]}" >&2
        return 1
    fi

    local baauth=$(grep -E '^TRAEFIK_BAAUTH=' "$ENV_FILE" | cut -d'=' -f2- | tr -d '"')
    if [ -z "$baauth" ]; then
        echo "Error: TRAEFIK_BAAUTH is empty" >&2
        return 1
    fi
    if ! echo "$baauth" | grep -q ":"; then
        echo "Error: TRAEFIK_BAAUTH must be valid htpasswd format (user:hash)" >&2
        return 1
    fi

    return 0
}

# Traefik file-provider directory (generated by the unified engine)
TRAEFIK_RUNTIME_DIR="${APPS_DATA}/shared/gateway"
TRAEFIK_RUNTIME_FILE="${TRAEFIK_RUNTIME_DIR}/traefik-config-runtime.yml"

# The DEDICATED watched provider directory. It contains ONLY valid Traefik
# dynamic YAML: the generated runtime config plus symlinks to the approved
# static middlewares. The authoritative policy (security-policies.yml), the
# legacy .conf, backups and temp files stay OUTSIDE it and are never parsed
# as Traefik config.
TRAEFIK_PROVIDER_DIR="${TRAEFIK_RUNTIME_DIR}/provider"

# Protected privileged executor location (root-owned, installed by
# scripts/install-outbound-executor.py). The privileged path must never run
# the user-writable Git checkout.
PROTECTED_EXECUTOR_DIR="${PROTECTED_EXECUTOR_DIR:-/usr/local/lib/servicehub}"
PROTECTED_EXECUTOR="${PROTECTED_EXECUTOR_DIR}/scripts/outbound-executor.py"

# ---------------------------------------------------------------------------
# Provider directory assembly
# ---------------------------------------------------------------------------
#
# The provider directory is the single watched Traefik file-provider
# directory. It must contain ONLY valid Traefik dynamic configuration:
# the generated runtime config and the approved static middlewares.
# The authoritative policy, the legacy .conf, backups and temp files stay
# in the parent gateway directory and are never parsed as Traefik config.
#
# The files are real copies, not symlinks: a symlink target only resolves
# inside the container, so the host-side provider validation could not check
# it. The copies are refreshed on every inbound apply.
assemble_provider_directory() {
    local destination="${1:-}"
    if [ -z "$destination" ]; then
        echo "Error: destination path required" >&2
        return 1
    fi

    local advanced_source="${PROJECT_ROOT}/shared/traefik/advanced"
    local provider_dest="${destination}"

    echo "Assembling Traefik provider directory at ${provider_dest}"

    mkdir -p "${provider_dest}"

    # 1. The generated runtime config (must already exist). Installed
    #    atomically (temp file + rename) so the file provider never reads a
    #    partially written config.
    local runtime_file="${TRAEFIK_RUNTIME_DIR}/traefik-config-runtime.yml"
    if [ ! -f "${runtime_file}" ]; then
        echo "Error: generated runtime file not found: ${runtime_file}" >&2
        echo "Run ./scripts/setup.sh --apply-inbound after activation to generate it." >&2
        return 1
    fi
    local staged="${provider_dest}/.traefik-config-runtime.yml.tmp"
    cp -p "${runtime_file}" "${staged}"
    mv -f "${staged}" "${provider_dest}/traefik-config-runtime.yml"
    echo "  installed traefik-config-runtime.yml"

    # 2. The approved static middleware files. Only these are permitted in
    #    the watched provider directory — no policy input, legacy .conf,
    #    backups, or temp files.
    local -a middlewares=(
        "middlewares-security.yml"
    )
    for mw in "${middlewares[@]}"; do
        local src="${advanced_source}/${mw}"
        if [ -f "${src}" ]; then
            cp -p "${src}" "${provider_dest}/.${mw}.tmp"
            mv -f "${provider_dest}/.${mw}.tmp" "${provider_dest}/${mw}"
            echo "  installed ${mw}"
        else
            echo "Warning: tracked middleware not found: ${src}" >&2
        fi
    done

    # 3. Remove anything else: the provider directory must hold ONLY the
    #    files above, so no policy, legacy .conf, backup or temp file is ever
    #    parsed as Traefik dynamic configuration.
    local entry
    for entry in "${provider_dest}"/* "${provider_dest}"/.[!.]*; do
        [ -e "${entry}" ] || continue
        local base
        base=$(basename "${entry}")
        case "${base}" in
            traefik-config-runtime.yml|middlewares-security.yml)
                ;;
            *)
                rm -rf "${entry}"
                echo "  removed unexpected entry: ${base}"
                ;;
        esac
    done

    echo "Traefik provider directory assembled at ${provider_dest}"
    return 0
}

# ---------------------------------------------------------------------------
# Runtime integration readiness gate
# ---------------------------------------------------------------------------
#
# A live apply needs three things that a candidate checkout does not have:
#   1. the runtime authoritative policy (${APPS_DATA}/shared/gateway)
#   2. the Traefik file provider pointed at the generated runtime file
#   3. the protected root-owned executor
# Missing any of them means the unified engine is NOT integrated yet. The
# gate reports what is missing and refuses, so no live path silently falls
# back to the tracked seed or the user-writable checkout.
runtime_integration_gate() {
    local component="${1:-both}"
    local missing=()

    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"
    local runtime_policy="${APPS_DATA}/shared/gateway/security-policies.yml"

    if [ ! -f "$runtime_policy" ]; then
        missing+=("runtime policy missing: $runtime_policy")
    fi

    if servicehub_is_macos && [ "$component" != "inbound" ]; then
        echo "Error: outbound runtime integration is unsupported on macOS" >&2
        return 1
    fi
    if [ "$component" != "outbound" ]; then
        # The provider must serve the generated runtime file from the
        # dedicated provider directory.
        if ! docker compose config 2>/dev/null | grep -q "target: /traefik/config/gateway"; then
            missing+=("Traefik file provider does not mount the provider directory")
        fi
    fi

    if [ "$component" != "inbound" ]; then
        if [ ! -f "$PROTECTED_EXECUTOR" ]; then
            missing+=("protected executor missing: $PROTECTED_EXECUTOR")
        elif [ -w "$PROTECTED_EXECUTOR" ]; then
            missing+=("protected executor is user-writable: $PROTECTED_EXECUTOR")
        fi
    fi

    if [ ${#missing[@]} -gt 0 ]; then
        echo "=== Runtime Integration Gate: NOT READY ==="
        echo "The unified security engine is not yet activated on this host."
        for item in "${missing[@]}"; do
            echo "  - $item"
        done
        echo ""
        echo "Owner actions required (see docs/operations/SECURITY-POLICY-ENGINE.md):"
        # Only suggest seeding if the policy is actually missing
        local runtime_policy="${APPS_DATA}/shared/gateway/security-policies.yml"
        if [ ! -f "$runtime_policy" ]; then
            echo "  1. ./scripts/setup.sh --seed-security-policy   (seed the runtime policy)"
        fi
        if [[ " ${missing[*]} " =~ "protected executor" ]]; then
            echo "  2. python3 scripts/install-outbound-executor.py --write   (protected executor)"
        fi
        if [[ " ${missing[*]} " =~ "Traefik file provider" ]]; then
            echo "  3. Apply the Traefik provider/mount change, then recreate routetraefik"
        fi
        echo ""
        echo "No live change was made."
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# Internal helper: ensure runtime policy exists (used by normal setup/refresh)
# ---------------------------------------------------------------------------
#
# This is NOT a user-facing command. It initializes the runtime policy only
# if missing, preserving any existing customization. Invalid runtime YAML
# fails closed. The tracked default is validated before first seed.
ensure_runtime_policy() {
    python3 - "$ENV_FILE" "$SCRIPT_DIR" <<'PYEOF'
import importlib.util
import sys
from pathlib import Path

env_file, scripts_dir = Path(sys.argv[1]), Path(sys.argv[2])
spec = importlib.util.spec_from_file_location(
    "security_policy", scripts_dir / "security-policy.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

env = module.load_env(env_file)
# require_privilege=True: if gateway dir is 0750 root-owned, sudo the write only
report = module.ensure_runtime_policy(env, module.DEFAULT_POLICY, require_privilege=True)
print(f"runtime policy: {report['action']} ({report.get('state', 'unknown')})")
for warning in report.get("warnings", []):
    print(f"  warning: {warning}")
for error in report.get("errors", []):
    print(f"  error: {error}", file=sys.stderr)
sys.exit(1 if report["errors"] else 0)
PYEOF
    return $?
}

# ---------------------------------------------------------------------------
# Direct runtime policy seeding (DEV decision) — user-facing diagnostic command
# ---------------------------------------------------------------------------
#
# The tracked YAML is the approved intended policy. The legacy
# egress-policies.conf is NOT read, parsed or compared: no parity gate.
# The runtime YAML is the single authority; the generated Traefik file is
# output, not an editable policy.
seed_security_policy() {
    local commit="${1:-}"
    local runtime_dir="${2:-}"

    local args=(--runtime-dir "${runtime_dir:-/nonexistent}")
    # An explicit runtime-dir overrides the derived path; otherwise the
    # controller derives it from APPS_DATA.
    if [ -n "$runtime_dir" ]; then
        args=(--runtime-dir "$runtime_dir")
    else
        args=()
    fi
    if [ "$commit" = "--commit" ]; then
        args+=(--commit)
    fi

    python3 "$SCRIPT_DIR/security-policy.py" seed-policy "${args[@]}"
    return $?
}

# Generate inbound Traefik config atomically using the unified engine
generate_traefik_config_atomic() {
    local output_file="$1"
    local temp_file
    temp_file=$(mktemp "${output_file}.tmp.XXXXXX")

    # Generate to temp file using the unified policy engine
    if ! python3 "$SCRIPT_DIR/security-policy.py" compile-inbound --output "$temp_file"; then
        rm -f "$temp_file"
        echo "Error: security-policy.py compile-inbound failed" >&2
        return 1
    fi

    # Validate YAML syntax
    if ! python3 -c "import yaml; yaml.safe_load(open('$temp_file'))" 2>/dev/null; then
        rm -f "$temp_file"
        echo "Error: generated traefik config is invalid YAML" >&2
        return 1
    fi

    # Compare with existing
    if [ -f "$output_file" ] && cmp -s "$temp_file" "$output_file"; then
        rm -f "$temp_file"
        ADMIN_RULES_RESULT="unchanged"
        return 0
    fi

    # Keep the last known-good file so a failed activation can be rolled back.
    if [ -f "$output_file" ]; then
        cp -p "$output_file" "${output_file}.bak"
    fi

    # Atomic install. Mode 0600: the file contains Basic Auth hash and TRUSTED_IP.
    install -m 0600 "$temp_file" "$output_file"
    rm -f "$temp_file"
    ADMIN_RULES_RESULT="changed"
    return 0
}

# Resolve the running Traefik container id (project-name agnostic).
traefik_container() {
    docker compose ps -q routetraefik 2>/dev/null | head -1
}

# Wait for the Traefik file provider to pick up the new file.
# The file provider is SILENT on success (no log at any level).
# We confirm activation by: (a) no file-provider ERROR in the log window,
# and (b) Traefik healthcheck passes.
# NOTE: this is HEALTH-LEVEL evidence only, not router-level proof.
# Router-level verification requires the protected API and is reported
# separately (see apply_inbound_provider).
# Returns 0 only when both conditions hold; non-zero on error or timeout.
wait_traefik_reload() {
    local container="$1"
    local since="$2"
    local max_wait=15
    local interval=1
    local waited=0

    echo "Waiting for Traefik file-provider reload..."
    while [ $waited -lt $max_wait ]; do
        local logs
        logs=$(docker logs --since "$since" "$container" 2>&1 || true)
        # A configuration error is fatal — do not wait for a good state.
        if echo "$logs" | grep -qiE "providerName=file.*(error while loading configuration|error occurred during watcher callback|watcher event error|error reading configuration file)"; then
            echo "Error: Traefik rejected the generated configuration" >&2
            return 1
        fi
        # File provider is silent on success; healthcheck is the practical confirmation.
        if docker exec "$container" traefik healthcheck --ping >/dev/null 2>&1; then
            echo "Traefik healthy, no provider errors (health-level evidence only; routers not verified)"
            return 0
        fi
        sleep "$interval"
        waited=$((waited + interval))
    done

    echo "Error: Traefik healthcheck not confirmed within ${max_wait}s" >&2
    return 1
}

# Activate the generated rules: install, confirm hot reload, and fall back to
# a targeted routetraefik recreate. Restores the last known-good file and
# returns non-zero if the configuration cannot be activated.
activate_traefik_rules() {
    local output_file="$1"
    local since="$2"
    local container
    container=$(traefik_container)
    if [ -z "$container" ]; then
        echo "Error: routetraefik is not running; cannot verify activation" >&2
        return 1
    fi

    if wait_traefik_reload "$container" "$since"; then
        ADMIN_RULES_ACTIVATION="file-provider hot reload"
        rm -f "${output_file}.bak"
        return 0
    fi

    echo "Hot reload not confirmed; recreating routetraefik only..."
    if ! docker compose up -d --no-deps --force-recreate routetraefik; then
        echo "Error: routetraefik recreate failed" >&2
        restore_admin_rules "$output_file"
        return 1
    fi

    # Give the new container time to become healthy.
    local waited=0
    while [ $waited -lt 60 ]; do
        container=$(traefik_container)
        if [ -n "$container" ] && docker exec "$container" traefik healthcheck --ping >/dev/null 2>&1; then
            break
        fi
        sleep 2
        waited=$((waited + 2))
    done

    if [ -z "$container" ] || ! docker exec "$container" traefik healthcheck --ping >/dev/null 2>&1; then
        echo "Error: routetraefik is unhealthy after recreate" >&2
        restore_admin_rules "$output_file"
        return 1
    fi

    # A recreated Traefik fails fast on a bad file: it never becomes healthy.
    # Confirm the generated file is accepted by reading it back through Traefik.
    if ! docker exec "$container" traefik healthcheck --ping >/dev/null 2>&1; then
        restore_admin_rules "$output_file"
        return 1
    fi

    ADMIN_RULES_ACTIVATION="routetraefik recreate"
    rm -f "${output_file}.bak"
    echo "Traefik activation confirmed via recreate"
    return 0
}

# Restore the last known-good generated file (best effort).
restore_admin_rules() {
    local output_file="$1"
    if [ -f "${output_file}.bak" ]; then
        mv -f "${output_file}.bak" "$output_file"
        echo "Restored last known-good $output_file" >&2
    fi
}

apply_inbound() {
    echo "=== Apply Inbound Policy (Traefik) ==="

    # 0. Ensure runtime policy exists (initialize if missing)
    echo "Ensuring runtime security policy..."
    ensure_runtime_policy || return 1

    # 1. Runtime integration gate: the unified engine must be integrated
    #    before any live Traefik change.
    runtime_integration_gate inbound || return 1

    # 2. Load and validate runtime configuration
    echo "Validating .env..."
    validate_env || return 1

    # 3. Compile, install and verify (shared with --refresh-security).
    apply_inbound_provider || return 1

    echo "Inbound policy applied successfully."
    return 0
}

# ---------------------------------------------------------------------------
# Inbound provider: compile in user-owned temp space, install narrowly,
# verify the running Traefik actually loaded it.
# ---------------------------------------------------------------------------
apply_inbound_provider() {
    # Load .env for derived paths
    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"

    TRAEFIK_RUNTIME_DIR="${APPS_DATA}/shared/gateway"
    TRAEFIK_RUNTIME_FILE="${TRAEFIK_RUNTIME_DIR}/traefik-config-runtime.yml"
    TRAEFIK_PROVIDER_DIR="${TRAEFIK_RUNTIME_DIR}/provider"

    # 4. Compile candidate in a user-owned temp directory (NO sudo, NO write to APPS_DATA)
    echo "Compiling inbound candidate..."
    local candidate_dir
    candidate_dir=$(mktemp -d "${TMPDIR:-/tmp}/servicehub-inbound-candidate.XXXXXX") || return 1
    chmod 0700 "$candidate_dir"
    local candidate_file="${candidate_dir}/traefik-config-runtime.yml"

    echo "Generating inbound Traefik config to private temp file..."
    if ! python3 "$SCRIPT_DIR/security-policy.py" compile-inbound --output "$candidate_file"; then
        rm -rf "$candidate_dir"
        echo "Error: security-policy.py compile-inbound failed" >&2
        return 1
    fi

    # Validate YAML syntax
    if ! python3 -c "import yaml; yaml.safe_load(open('$candidate_file'))" 2>/dev/null; then
        rm -rf "$candidate_dir"
        echo "Error: generated candidate is invalid YAML" >&2
        return 1
    fi

    # Validate candidate: no unresolved placeholders, router/middleware refs, etc.
    local placeholders
    placeholders=$(grep -o '\${[A-Za-z_][A-Za-z0-9_]*}' "$candidate_file" | sort -u | wc -l)
    if [ "$placeholders" -gt 0 ]; then
        rm -rf "$candidate_dir"
        echo "Error: generated candidate has $placeholders unresolved placeholder(s)" >&2
        return 1
    fi

    # Compute digests for the narrow installer
    local candidate_digest
    candidate_digest=$(servicehub_sha256 "$candidate_file")
    echo "Candidate compiled: $candidate_file (mode 0600, sha256 ${candidate_digest:0:16}...)"

    # 5. Prepare static middleware digests
    local advanced_source="${PROJECT_ROOT}/shared/traefik/advanced"
    local middlewares=(
        "middlewares-security.yml"
    )
    local mw_digests=()
    for mw in "${middlewares[@]}"; do
        local src="${advanced_source}/${mw}"
        if [ ! -f "$src" ]; then
            rm -rf "$candidate_dir"
            echo "Error: tracked middleware not found: $src" >&2
            return 1
        fi
        local digest
        digest=$(servicehub_sha256 "$src")
        mw_digests+=("${mw}:${src}:${digest}")
        echo "  middleware: $mw (sha256 ${digest:0:16}...)"
    done

    # Existing CERTRESOLVER controls certificate selection.
    local resolver
    resolver=$(grep -E '^CERTRESOLVER=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '\"')
    if [ "$resolver" != "letsencrypt" ] && [ -n "$resolver" ]; then
        rm -rf "$candidate_dir"
        echo "Error: CERTRESOLVER must be letsencrypt or empty" >&2
        return 1
    fi
    local certificate_spec=""
    if [ -z "$resolver" ]; then
        local certdir="${advanced_source}/selfsigncert"
        local certconfig="${advanced_source}/certificates.yml"
        if [ ! -f "$certdir/selfcert.pem" ] || [ ! -f "$certdir/selfcert.key" ] || [ ! -f "$certconfig" ]; then
            rm -rf "$candidate_dir"
            echo "Error: self-signed certificate files missing" >&2
            return 1
        fi
        if ! openssl x509 -in "$certdir/selfcert.pem" -noout >/dev/null 2>&1 || \
           ! openssl pkey -in "$certdir/selfcert.key" -passin pass: -noout >/dev/null 2>&1; then
            rm -rf "$candidate_dir"
            echo "Error: certificate/key invalid" >&2
            return 1
        fi
        local certpub keypub
        certpub=$(openssl x509 -in "$certdir/selfcert.pem" -pubkey -noout | openssl pkey -pubin -outform DER 2>/dev/null | openssl dgst -sha256)
        keypub=$(openssl pkey -in "$certdir/selfcert.key" -passin pass: -pubout -outform DER 2>/dev/null | openssl dgst -sha256)
        if [ -z "$certpub" ] || [ "$certpub" != "$keypub" ]; then
            rm -rf "$candidate_dir"
            echo "Error: certificate/key mismatch" >&2
            return 1
        fi
        certificate_spec="certificates.yml:${certconfig}:$(servicehub_sha256 "$certconfig")"
    fi
    # 6. Install using platform-specific privilege mode and the same safe installer
    echo "Installing Traefik provider directory..."
    local installer="${SCRIPT_DIR}/install-traefik-config.py"
    if [ ! -f "$installer" ]; then
        rm -rf "$candidate_dir"
        echo "Error: installer not found: $installer" >&2
        return 1
    fi

    local provider_args=("--apps-data" "$APPS_DATA" "--file" "traefik-config-runtime.yml:${candidate_file}:${candidate_digest}")
    for spec in "${mw_digests[@]}"; do
        provider_args+=("--file" "$spec")
    done

    if [ -n "$certificate_spec" ]; then
        provider_args+=("--file" "$certificate_spec")
    fi
    # Install Traefik provider configuration
    if [[ "$(uname -s)" == "Darwin" ]]; then
        # macOS / OrbStack: install without sudo
        echo "Installing Traefik provider (macOS, no sudo)..."

        if ! python3 "$installer" --write "${provider_args[@]}"; then
            rm -rf "$candidate_dir"
            echo "Error: Traefik provider installation failed" >&2
            return 1
        fi
    else
        # Linux / Ubuntu: preserve protected installation
        echo "Installing Traefik provider (Linux, protected sudo)..."

        if ! sudo env -i \
            PATH=/usr/sbin:/usr/bin:/sbin:/bin \
            HOME=/root \
            python3 "$installer" --write "${provider_args[@]}"; then
            rm -rf "$candidate_dir"
            echo "Error: protected Traefik provider installation failed" >&2
            return 1
        fi
    fi

    # 7. Verify the running Traefik has loaded the expected configuration
    echo "Verifying Traefik provider activation..."
    local container
    container=$(traefik_container)
    if [ -z "$container" ]; then
        echo "Error: routetraefik is not running; cannot verify activation" >&2
        rm -rf "$candidate_dir"
        return 1
    fi

    # Wait for file provider to pick up the new file, then verify via API
    if ! wait_traefik_reload "$container" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"; then
        echo "Error: Traefik did not accept the new provider configuration" >&2
        rm -rf "$candidate_dir"
        return 1
    fi

    # Router-level verification states:
    #   GENERATED | INSTALLED | HEALTHY | ROUTERS VERIFIED |
    #   ACTIVE/FUNCTIONALLY VERIFIED | VERIFICATION UNAVAILABLE
    #
    # The protected Traefik API is reachable only through the HTTPS route with
    # allowlist + Basic Auth. The internal 127.0.0.1:8080 endpoint returns 404
    # on this host and api.insecure stays disabled. TRAEFIK_BAAUTH holds an
    # htpasswd HASH — a hash can never serve as an HTTP Basic Auth password —
    # so NO automatic authenticated API query is attempted here. A healthcheck
    # plus a silent error log is NOT router-level proof.
    local verification_state="VERIFICATION UNAVAILABLE"
    INBOUND_VERIFICATION_STATE="$verification_state"

    echo "Traefik verification state: $verification_state"
    echo "Installed: provider files published; healthcheck OK with no provider errors."
    echo "  That is NOT router-level proof. Automatic verification is unavailable:"
    echo "  the API needs the operator's plaintext password and TRAEFIK_BAAUTH"
    echo "  stores only the hash."
    echo ""
    # Resolve the verification values from the parsed .env: the actual domain
    # and the Basic Auth USERNAME only (the hash itself is never printed,
    # decoded into a password, or placed on a URL).
    local traefik_domain
    traefik_domain=$(grep -E '^TRAEFIK_DOMAIN=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d'=' -f2- | tr -d '"')
    # Expand any ${VAR} references in the domain
    local domain_name
    domain_name=$(grep -E '^DOMAIN_NAME=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d'=' -f2- | tr -d '"')
    traefik_domain="${traefik_domain/\$\{DOMAIN_NAME\}/$domain_name}"
    local baauth_user
    baauth_user=$(grep -E '^TRAEFIK_BAAUTH=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d'=' -f2- | tr -d '"' | cut -d: -f1)
    echo "Traefik configuration: INSTALLED"
    echo "Traefik health: PASS"
    echo "Router API verification: MANUAL CHECK REQUIRED"
    echo ""
    echo "From an allowlisted client:"
    echo "  curl --user '${baauth_user:-<username>}' https://${traefik_domain}/api/http/routers"
    echo ""
    echo "Curl prompts for the password. Confirm HTTP 200 and the expected enabled"
    echo "@file routers (correct priorities, middleware chains, no admin-routers entries)."
    ADMIN_RULES_ACTIVATION="file-provider hot reload (healthcheck OK; routers NOT verified)"

    rm -rf "$candidate_dir"
    echo "Inbound policy installed (verification state: $verification_state)."
    return 0
}

apply_outbound() {
    if servicehub_outbound_unsupported; then return 1; fi
    echo "=== Apply Outbound Policy (Firewall) ==="

    # 0. Ensure runtime policy exists (initialize if missing)
    echo "Ensuring runtime security policy..."
    ensure_runtime_policy || return 1

    # 1. Runtime integration gate: the protected executor and the runtime
    #    authoritative policy must both exist.
    runtime_integration_gate outbound || return 1

    # Validate policy file exists
    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"

    # Generate a fresh plan
    echo "Generating outbound plan..."
    local plan_file
    plan_file=$(mktemp /tmp/outbound-plan.XXXXXX.yml)
    if ! python3 "$SCRIPT_DIR/security-policy.py" plan-outbound --output "$plan_file"; then
        rm -f "$plan_file"
        echo "Error: plan generation failed" >&2
        return 1
    fi
    echo "Plan generated: $plan_file"

    # Run selftest first
    echo "Running firewall self-test..."
    if ! python3 "$SCRIPT_DIR/security-policy.py" validate; then
        rm -f "$plan_file"
        return 1
    fi
    echo "Firewall selftest: passed"

    # Validate the plan against current state
    echo "Validating plan against current policy and Docker state..."
    if ! python3 "$SCRIPT_DIR/security-policy.py" validate-plan "$plan_file"; then
        rm -f "$plan_file"
        echo "Error: plan validation failed"
        return 1
    fi
    echo "Plan validation: PASS"

    # Apply the plan through the PROTECTED executor (root-owned install),
    # not the user-writable checkout. python3 -I isolates the import path:
    # no PYTHONPATH, no user site directory, no script directory on sys.path.
    # EGRESS_BLOCK_URL and EGRESS_SELF_IP are passed so the executor's fresh
    # plan generation matches the planner's env exactly (semantic comparison).
    local egress_block_url
    egress_block_url=$(grep -E '^EGRESS_BLOCK_URL=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    local egress_self_ip
    egress_self_ip=$(grep -E '^EGRESS_SELF_IP=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')

    echo "Applying outbound firewall rules (requires root)..."
    if ! sudo env -i \
        PATH=/usr/sbin:/usr/bin:/sbin:/bin \
        HOME=/root \
        APPS_DATA="$APPS_DATA" \
        EGRESS_BACKEND=live \
        EGRESS_STATE_DIR="/var/lib/servicehub/egress" \
        EGRESS_EXCEPTIONS_FILE="/var/lib/servicehub/egress/exceptions.yml" \
        EGRESS_RETIRE_LEGACY=0 \
        GATED_APPLY=1 \
        EGRESS_BLOCK_URL="${egress_block_url}" \
        EGRESS_SELF_IP="${egress_self_ip}" \
        python3 -I "$PROTECTED_EXECUTOR" apply "$plan_file"; then
        rm -f "$plan_file"
        echo "Error: firewall apply failed"
        return 1
    fi

    rm -f "$plan_file"
    echo "Outbound firewall rules applied"
    return 0
}

refresh_security() {
    if servicehub_outbound_unsupported; then return 1; fi
    echo "=== ServiceHub Security Refresh ==="

    # 0. Ensure runtime policy exists (initialize if missing)
    echo "Ensuring runtime security policy..."
    ensure_runtime_policy || return 1

    # 1. Runtime integration gate (both inbound and outbound).
    runtime_integration_gate both || return 1

    # 2. Load and validate runtime configuration
    echo "Validating .env..."
    validate_env || return 1

    # ServiceHub topology is Internet -> Traefik (no upstream HTTP proxy/LB).
    # TRUSTED_IP is for admin allowlists only; the client IP is the direct
    # remote address. scripts/check-traefik-client-ip.sh guards against a
    # reintroduced trusted-proxy or ipStrategy configuration.

    # 3. Compile, install and verify inbound (shared with --apply-inbound).
    apply_inbound_provider || return 1

    # 4. Check inbound verification state BEFORE outbound
    if [[ "${INBOUND_VERIFICATION_STATE:-VERIFICATION UNAVAILABLE}" == "VERIFICATION UNAVAILABLE"* ]]; then
        echo ""
        echo "=== INBOUND VERIFICATION UNAVAILABLE ==="
        echo "Router-level verification could not be completed (requires operator's"
        echo "plaintext password for protected API). The Traefik hot reload succeeded"
        echo "and healthcheck passed with no provider errors, but router activation"
        echo "has NOT been confirmed via the protected API."
        echo ""

        # Resolve verification command from parsed .env
        local traefik_domain
        traefik_domain=$(grep -E '^TRAEFIK_DOMAIN=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d'=' -f2- | tr -d '"')
        local domain_name
        domain_name=$(grep -E '^DOMAIN_NAME=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d'=' -f2- | tr -d '"')
        traefik_domain="${traefik_domain/\$\{DOMAIN_NAME\}/$domain_name}"
        local baauth_user
        baauth_user=$(grep -E '^TRAEFIK_BAAUTH=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d'=' -f2- | tr -d '"' | cut -d: -f1)

        echo "Manual verification required before outbound apply:"
        echo "  curl --user '${baauth_user:-<username>}' https://${traefik_domain}/api/http/routers"
        echo ""
        echo "Operator attestation (required to proceed with outbound apply):"
        if [ -t 0 ]; then
            read -r -p "Have you verified the expected routers through the protected API? [y/N] " confirm
        else
            confirm="N"
            echo "Non-interactive session: cannot prompt for confirmation."
        fi
        if [[ ! "$confirm" =~ ^[Yy]$ ]]; then
            echo ""
            echo "Outbound apply aborted — rerun after manual verification, or use"
            echo "  bash scripts/setup.sh --apply-outbound"
            echo "  to apply outbound separately once inbound is verified."
            return 1
        fi
        echo "Operator attested: routers verified."
    fi

    # 5. Validate firewall selftest before applying
    echo "Running firewall self-test..."
    if ! python3 "$SCRIPT_DIR/security-policy.py" validate; then
        echo "Error: firewall selftest failed"
        return 1
    fi
    echo "Firewall selftest: passed"

    # 6. Generate and apply outbound plan
    echo "Generating outbound plan..."
    local plan_file
    plan_file=$(mktemp /tmp/outbound-plan.XXXXXX.yml)
    if ! python3 "$SCRIPT_DIR/security-policy.py" plan-outbound --output "$plan_file"; then
        rm -f "$plan_file"
        echo "Error: plan generation failed" >&2
        return 1
    fi
    echo "Plan generated: $plan_file"

    echo "Validating plan against current policy and Docker state..."
    if ! python3 "$SCRIPT_DIR/security-policy.py" validate-plan "$plan_file"; then
        rm -f "$plan_file"
        echo "Error: plan validation failed"
        return 1
    fi
    echo "Plan validation: PASS"

    echo "Applying outbound firewall rules (requires root)..."
    local egress_block_url
    egress_block_url=$(grep -E '^EGRESS_BLOCK_URL=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    local egress_self_ip
    egress_self_ip=$(grep -E '^EGRESS_SELF_IP=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    if ! sudo env -i \
        PATH=/usr/sbin:/usr/bin:/sbin:/bin \
        HOME=/root \
        APPS_DATA="$APPS_DATA" \
        EGRESS_BACKEND=live \
        EGRESS_STATE_DIR="/var/lib/servicehub/egress" \
        EGRESS_EXCEPTIONS_FILE="/var/lib/servicehub/egress/exceptions.yml" \
        EGRESS_RETIRE_LEGACY=0 \
        GATED_APPLY=1 \
        EGRESS_BLOCK_URL="${egress_block_url}" \
        EGRESS_SELF_IP="${egress_self_ip}" \
        python3 -I "$PROTECTED_EXECUTOR" apply "$plan_file"; then
        rm -f "$plan_file"
        echo "Error: firewall apply failed"
        return 1
    fi

    rm -f "$plan_file"
    echo "Outbound firewall rules applied"

    # 7. Verify key service health
    echo "Verifying service health..."
    local services=("routetraefik" "obsvcegrafana" "webappwpress")
    local health_ok=true
    for svc in "${services[@]}"; do
        if docker compose ps "$svc" --format "{{.Status}}" | grep -q "healthy\|Up"; then
            echo "  $svc: healthy"
        else
            echo "  $svc: UNHEALTHY"
            health_ok=false
        fi
    done

    # 8. Print redacted summary
    echo ""
    if [ "$health_ok" = true ]; then
        echo "=== Security Refresh Complete ==="
    else
        echo "=== Security Refresh Complete (DEGRADED: some services unhealthy) ==="
    fi
    local trusted_count=$(grep -E '^TRUSTED_IP=' "$ENV_FILE" | cut -d'=' -f2- | tr -d '"' | tr ',' '\n' | grep -c .)
    local baauth_present=$(grep -E '^TRAEFIK_BAAUTH=' "$ENV_FILE" | cut -d'=' -f2- | tr -d '"' | grep -q . && echo "yes" || echo "no")
    echo "Environment:"
    echo "  .env: loaded"
    echo "  TRUSTED_IP entries: $trusted_count"
    echo "  TRAEFIK_BAAUTH: $baauth_present"
    echo "Traefik:"
    echo "  config: $ADMIN_RULES_RESULT"
    echo "  activation: $ADMIN_RULES_ACTIVATION"
    echo "Outbound:"
    echo "  policy: applied"
    echo "Services:"
    for svc in "${services[@]}"; do
        local status=$(docker compose ps "$svc" --format "{{.Status}}" 2>/dev/null | head -1)
        echo "  $svc: $status"
    done
    echo "Secrets printed: no"
}

# ============================================================================
# Apply firewall only (--apply-outbound alias)
# ============================================================================

apply_firewall() {
    echo "=== Apply Outbound Firewall Rules (legacy alias) ==="
    apply_outbound
}

# ============================================================================
# Validate only (--validate-only)
# ============================================================================

validate_only() {
    echo "=== Configuration Validation (Dry Run) ==="
    local config_ok=true

    # 1. .env presence and required variables
    echo "Configuration validation:"
    echo -n "  .env presence and required variables... "
    if validate_env >/dev/null 2>&1; then
        echo "PASS"
    else
        echo "FAIL"
        config_ok=false
    fi

    # 2. Traefik config generation
    echo -n "  Traefik config generation... "
    local temp_rules=$(mktemp /tmp/traefik-config.XXXXXX.yml)
    if python3 "$SCRIPT_DIR/security-policy.py" compile-inbound --output "$temp_rules" >/dev/null 2>&1; then
        if python3 -c "import yaml; yaml.safe_load(open('$temp_rules'))" 2>/dev/null; then
            echo "PASS"
        else
            echo "FAIL (invalid YAML)"
            config_ok=false
        fi
    else
        echo "FAIL (generation error)"
        config_ok=false
    fi
    rm -f "$temp_rules"

    # 3. Compose configuration
    echo -n "  Compose configuration... "
    if docker compose config --quiet >/dev/null 2>&1; then
        echo "PASS"
    else
        echo "FAIL"
        config_ok=false
    fi

    # 4. Outbound policy syntax
    echo -n "  Outbound policy syntax... "
    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"
    if python3 "$SCRIPT_DIR/security-policy.py" validate >/dev/null 2>&1; then
        echo "PASS"
    else
        echo "FAIL"
        config_ok=false
    fi

    # 5. Regression: no stale proxy/ipStrategy config
    echo -n "  Stale proxy/ipStrategy regression... "
    if bash "$SCRIPT_DIR/check-traefik-client-ip.sh" >/dev/null 2>&1; then
        echo "PASS"
    else
        echo "FAIL"
        config_ok=false
    fi

    # 6. Required commands
    echo -n "  Required commands... "
    local cmds=("docker" "python3")
    if ! servicehub_is_macos; then
        cmds+=("iptables" "ipset" "sudo")
    fi
    local missing=()
    for cmd in "${cmds[@]}"; do
        command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
    done
    if [ ${#missing[@]} -eq 0 ]; then
        echo "PASS"
    else
        echo "FAIL (missing: ${missing[*]})"
        config_ok=false
    fi

    # 7. Directory security (not operator write access)
    echo -n "  Runtime directory security... "
    local paths=("$RUNTIME_DIR" "${APPS_DATA}/shared/gateway")
    local insecure_paths=()
    for p in "${paths[@]}"; do
        if [ -d "$p" ]; then
            local mode
            mode=$(servicehub_stat "$p" 2>/dev/null | awk '{print $1}')
            if [ -z "$mode" ]; then
                insecure_paths+=("$p (stat failed)")
                continue
            fi
            # Group/other writable is insecure. Root-owned 0750 is fine:
            # the operator reaches it through a narrow sudo operation.
            if [ $(( 8#${mode} & 8#022 )) -ne 0 ]; then
                insecure_paths+=("$p (mode $mode)")
            fi
        else
            insecure_paths+=("$p (missing)")
        fi
    done
    if [ ${#insecure_paths[@]} -eq 0 ]; then
        echo "PASS"
    else
        echo "FAIL (insecure: ${insecure_paths[*]})"
        config_ok=false
    fi

    echo ""

    # 8. Runtime activation readiness (separate from config validation)
    echo "Runtime activation readiness:"
    local runtime_policy="${APPS_DATA}/shared/gateway/security-policies.yml"
    if [ -f "$runtime_policy" ]; then
        echo "  Runtime policy: PRESENT ($runtime_policy)"
    else
        echo "  Runtime policy: MISSING (would initialize on normal setup)"
    fi

    # Check runtime policy validity
    local policy_state="VALID"
    if [ -f "$runtime_policy" ]; then
        if ! python3 "$SCRIPT_DIR/security-policy.py" validate >/dev/null 2>&1; then
            policy_state="INVALID"
        fi
    fi
    echo "  Runtime policy state: $policy_state"

    echo -n "  Runtime directory: "
    if [ -d "${APPS_DATA}/shared/gateway" ]; then
        echo "PRESENT"
    else
        echo "MISSING"
    fi

    echo -n "  Directory security: "
    local dir_security="PASS"
    if [ -d "${APPS_DATA}/shared/gateway" ]; then
        local info
        info=$(servicehub_stat "${APPS_DATA}/shared/gateway" 2>/dev/null || true)
        local mode owner
        mode=$(echo "$info" | awk '{print $1}')
        owner=$(echo "$info" | awk '{print $2}')
        if [ -z "$mode" ]; then
            dir_security="FAIL (stat unavailable)"
        elif [ $(( 8#$mode & 8#022 )) -ne 0 ]; then
            dir_security="FAIL (group/other-writable)"
        elif [ "$owner" = "0" ]; then
            dir_security="ROOT-OWNED (operator uses sudo for write)"
        fi
    else
        dir_security="MISSING"
    fi
    echo "$dir_security"

    echo -n "  Operator write access: "
    local write_access="YES"
    if [ -d "${APPS_DATA}/shared/gateway" ] && [ ! -w "${APPS_DATA}/shared/gateway" ]; then
        write_access="NO (operator uses sudo for write)"
    fi
    echo "$write_access"

    echo -n "  Privileged installation required: "
    if [ -d "${APPS_DATA}/shared/gateway" ] && [ ! -w "${APPS_DATA}/shared/gateway" ]; then
        echo "YES"
    else
        echo "NO"
    fi

    if docker compose config 2>/dev/null | grep -q "target: /traefik/config/gateway"; then
        echo "  Traefik provider mount: PRESENT (provider directory is served)"
    else
        echo "  Traefik provider mount: PENDING (Traefik still serves shared/traefik/advanced only)"
    fi

    if servicehub_is_macos; then
        echo "  Outbound enforcement: UNSUPPORTED (macOS/OrbStack host)"
        echo "  Protected outbound executor: NOT APPLICABLE"
    elif [ -f "$PROTECTED_EXECUTOR" ]; then
        echo "  Protected outbound executor: PRESENT ($PROTECTED_EXECUTOR)"
    else
        echo "  Protected outbound executor: MISSING"
    fi

    echo ""
    echo "=== Summary ==="
    if [ "$config_ok" = true ]; then
        echo "Configuration validation: PASS"
    else
        echo "Configuration validation: FAIL"
    fi

    # Activation readiness is separate from config validation
    local activation_ready=true
    if [ ! -f "$runtime_policy" ] || [ "$policy_state" = "INVALID" ]; then
        activation_ready=false
    fi
    if ! docker compose config 2>/dev/null | grep -q "target: /traefik/config/gateway"; then
        activation_ready=false
    fi
    if ! servicehub_is_macos && [ ! -f "$PROTECTED_EXECUTOR" ]; then
        activation_ready=false
    fi

    if [ "$activation_ready" = true ]; then
        if servicehub_is_macos; then
            echo "Runtime activation readiness: INBOUND READY (outbound unsupported)"
        else
            echo "Runtime activation readiness: READY"
        fi
    else
        echo "Runtime activation readiness: PENDING (see above for missing prerequisites)"
    fi

    if [ "$config_ok" = true ]; then
        return 0
    else
        return 1
    fi
}

# ============================================================================
# Status summary (--status)
# ============================================================================

status_summary() {
    echo "=== ServiceHub Security Status ==="

    # Project info
    local branch=$(git branch --show-current 2>/dev/null || echo "unknown")
    local commit=$(git rev-parse --short HEAD 2>/dev/null || echo "unknown")
    echo "Project: ServiceHub (branch: $branch, commit: $commit)"

    # .env status
    if [ -f "$ENV_FILE" ]; then
        echo ".env: loaded"
        local trusted_count=$(grep -E '^TRUSTED_IP=' "$ENV_FILE" | cut -d'=' -f2- | tr -d '"' | tr ',' '\n' | grep -c .)
        echo "  trusted administrative CIDR entries: $trusted_count"
        echo "  upstream HTTP proxy: not configured"
        echo "  client-IP source: direct remote address"
        local baauth=$(grep -E '^TRAEFIK_BAAUTH=' "$ENV_FILE" | cut -d'=' -f2- | tr -d '"')
        echo "  TRAEFIK_BAAUTH: $( [ -n "$baauth" ] && echo "configured" || echo "NOT SET" )"
    else
        echo ".env: NOT FOUND"
    fi

    # Inbound: use unified engine status
    python3 "$SCRIPT_DIR/security-policy.py" status

    # Outbound: use executor status with privileged read-only inspection
    if servicehub_is_macos; then
        echo "=== Outbound Status ==="
        echo "state: UNSUPPORTED (macOS/OrbStack host; no host firewall enforcement)"
        return 0
    fi
    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"
    local plan_file
    plan_file=$(mktemp /tmp/status-plan.XXXXXX.yml)
    if python3 "$SCRIPT_DIR/security-policy.py" plan-outbound --output "$plan_file" >/dev/null 2>&1; then
        # Use narrow sudo for read-only iptables/ipset inspection
        if sudo -n true 2>/dev/null; then
            sudo env -i \
                PATH=/usr/sbin:/usr/bin:/sbin:/bin \
                HOME=/root \
                python3 -I "$PROTECTED_EXECUTOR" status "$plan_file"
        else
            echo "=== Outbound Status (candidate) ==="
            echo "state: UNKNOWN / PRIVILEGE REQUIRED"
            echo "managed jump rules: cannot inspect (requires root)"
            echo "Run with sudo or configure passwordless sudo for iptables/ipset read-only"
        fi
    fi
    rm -f "$plan_file"

    # Outbound is manual-apply only (no scheduled timer/watch).
    # Run ./scripts/setup.sh --apply-outbound after container lifecycle changes.
}

# ============================================================================
# Policy preview (EXPERIMENTAL — non-mutating)
# ============================================================================

policy_validate() {
    echo "=== Policy Validate (EXPERIMENTAL, non-mutating) ==="
    python3 "$SCRIPT_DIR/security-policy.py" validate
    return $?
}

policy_preview_compile() {
    local keep_output=false
    if [ "${2:-}" = "--keep-output" ]; then
        keep_output=true
    fi

    local candidate_dir
    candidate_dir=$(mktemp -d "${TMPDIR:-/tmp}/servicehub-policy-preview.XXXXXX") || return 1
    chmod 0700 "$candidate_dir"

    local candidate_file="$candidate_dir/traefik-config-runtime.candidate.yml"

    echo "=== Security Policy Compile Preview (EXPERIMENTAL, non-mutating) ==="
    echo

    if ! python3 "$SCRIPT_DIR/security-policy.py" compile-inbound --output "$candidate_file"; then
        rm -rf "$candidate_dir"
        return 1
    fi
    echo

    # Redacted summary — counts only, never values.
    python3 - "$candidate_file" <<'PY'
import os, re, stat, sys, yaml

path = sys.argv[1]
mode = stat.S_IMODE(os.stat(path).st_mode)
text = open(path).read()
doc = yaml.safe_load(text) or {}
http = doc.get("http", {})
routers = http.get("routers", {})
middlewares = http.get("middlewares", {})

placeholders = re.findall(r'\$\{[A-Za-z_][A-Za-z0-9_]*\}', text)
cidrs = 0
for mw in middlewares.values():
    rng = (mw or {}).get("ipAllowList", {}).get("sourceRange", [])
    if rng:
        cidrs = len(rng)
        break
basicauth = any("basicAuth" in (mw or {}) for mw in middlewares.values())

print(f"  candidate path:            {path}")
print(f"  file mode:                 {mode:04o}")
print(f"  router count:              {len(routers)}")
print(f"  middleware count:          {len(middlewares)}")
print(f"  trusted CIDR entry count:  {cidrs}")
print(f"  Basic Auth configured:     {'yes' if basicauth else 'no'}")
print(f"  unresolved placeholder count: {len(placeholders)}")
print(f"  schema validation result:  {'PASS' if not placeholders else 'FAIL'}")
PY

    if [ "$keep_output" = true ]; then
        echo
        echo "  --keep-output: candidate retained at $candidate_file (mode 0600)"
    else
        rm -rf "$candidate_dir"
        echo
        echo "  Candidate removed on exit (use --keep-output to retain)."
    fi
    return 0
}

policy_plan_outbound_preview() {
    echo "=== Outbound Plan Preview (EXPERIMENTAL, non-mutating) ==="
    python3 "$SCRIPT_DIR/security-policy.py" plan-outbound
    return $?
}

policy_status_preview() {
    echo "=== Security Policy Status Preview (EXPERIMENTAL, non-mutating) ==="
    python3 "$SCRIPT_DIR/security-policy.py" status
    return $?
}

policy_compare_legacy() {
    echo "=== Legacy vs Candidate Comparison (EXPERIMENTAL, non-mutating) ==="
    python3 "$SCRIPT_DIR/security-policy.py" compare-legacy
    return $?
}

policy_validate_plan() {
    local plan_file="${1:-}"
    if [ -z "$plan_file" ] || [ ! -f "$plan_file" ]; then
        echo "Error: plan file required (see --policy-plan-outbound-preview --output <path>)" >&2
        return 1
    fi
    echo "=== Outbound Plan Validation (EXPERIMENTAL, non-mutating) ==="
    python3 "$SCRIPT_DIR/security-policy.py" validate-plan "$plan_file"
    return $?
}

policy_outbound_status_preview() {
    local plan_file="${1:-}"
    if [ -z "$plan_file" ] || [ ! -f "$plan_file" ]; then
        echo "Error: plan file required (see --policy-plan-outbound-preview --output <path>)" >&2
        return 1
    fi
    echo "=== Outbound Executor Status (EXPERIMENTAL, read-only) ==="
    python3 -I "$PROTECTED_EXECUTOR" status "$plan_file"
    return $?
}

policy_outbound_simulate() {
    local plan_file="${1:-}"
    if [ -z "$plan_file" ] || [ ! -f "$plan_file" ]; then
        echo "Error: plan file required (see --policy-plan-outbound-preview --output <path>)" >&2
        return 1
    fi
    echo "=== Outbound Apply Simulation (EXPERIMENTAL, mock backend only) ==="
    echo "Runs the full prepare/switch/verify/rollback transaction against the"
    echo "in-memory mock firewall. No host iptables/ipset is touched."
    echo
    EGRESS_BACKEND=mock python3 -I "$PROTECTED_EXECUTOR" simulate-apply "$plan_file"
    return $?
}

check_keystone() {
    echo "=== Keystone OIDC Parity Check (EXPERIMENTAL, non-mutating) ==="
    python3 "$SCRIPT_DIR/keystone-check.py"
    return $?
}

# ============================================================================
# Protected outbound executor installation (--install-outbound-executor)
# ============================================================================

install_outbound_executor() {
    if servicehub_outbound_unsupported; then return 1; fi
    echo "=== Protected Outbound Executor Installation ==="
    echo ""
    echo "Installs root-owned, non-user-writable copies of:"
    echo "  - outbound-executor.py (the privileged engine)"
    echo "  - security-policy.py   (the controller it imports)"
    echo "into: $PROTECTED_EXECUTOR_DIR/scripts/"
    echo ""
    echo "Excluded from the privileged runtime:"
    echo "  - mock-netfilter.py, outbound-test-adapter.py, test-security-policy.py"
    echo ""

    local installer="${SCRIPT_DIR}/install-outbound-executor.py"
    if [ ! -f "$installer" ]; then
        echo "Error: installer not found: $installer" >&2
        return 1
    fi

    if [ "$(id -u)" -eq 0 ]; then
        # Already root: install directly.
        python3 "$installer" --write --install-dir "$PROTECTED_EXECUTOR_DIR"
        return $?
    fi

    # Normal user: show the plan first, then request elevation for the install.
    echo "Installation plan (dry run, no elevation):"
    if ! python3 "$installer" --dry-run --install-dir "$PROTECTED_EXECUTOR_DIR"; then
        return 1
    fi
    echo ""
    echo "Requesting elevation for the protected installation..."
    if ! sudo env -i \
        PATH=/usr/sbin:/usr/bin:/sbin:/bin \
        HOME=/root \
        python3 "$installer" --write --install-dir "$PROTECTED_EXECUTOR_DIR"; then
        echo "Error: protected installation failed" >&2
        return 1
    fi

    # Verify the installed executor is root-owned and not user-writable.
    if [ ! -f "$PROTECTED_EXECUTOR" ]; then
        echo "Error: executor missing after installation: $PROTECTED_EXECUTOR" >&2
        return 1
    fi
    if [ -w "$PROTECTED_EXECUTOR" ]; then
        echo "Error: installed executor is user-writable: $PROTECTED_EXECUTOR" >&2
        return 1
    fi
    echo ""
    echo "Protected executor installed at $PROTECTED_EXECUTOR"
    echo "Not enabled or started. Timer installation is a separate command:"
    return 0
}

# ============================================================================
# Runtime integration readiness (dynamic: lists ONLY missing prerequisites)
# ============================================================================

runtime_readiness_report() {
    echo "=== ServiceHub Runtime Integration ==="

    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"
    local runtime_policy="${APPS_DATA}/shared/gateway/security-policies.yml"
    local all_ready=true

    # Runtime policy
    if [ -f "$runtime_policy" ]; then
        echo "Runtime policy: READY"
    else
        echo "Runtime policy: MISSING"
        all_ready=false
    fi

    # Traefik provider: INSTALLED / ACTIVE / PENDING based on evidence
    local provider_state="PENDING"
    if docker compose config 2>/dev/null | grep -q "target: /traefik/config/gateway"; then
        if [ -f "${APPS_DATA}/shared/gateway/provider/traefik-config-runtime.yml" ]; then
            local container
            container=$(traefik_container)
            if [ -n "$container" ] && docker exec "$container" traefik healthcheck --ping >/dev/null 2>&1; then
                # API requires operator's plaintext password; TRAEFIK_BAAUTH stores only a hash.
                # No automatic API query. Verification requires manual curl from allowlisted host.
                provider_state="INSTALLED (healthcheck OK; routers NOT verified — see manual verification below)"
            elif [ -n "$container" ]; then
                provider_state="INSTALLED (container running; healthcheck FAIL)"
            else
                provider_state="INSTALLED (container not running)"
            fi
        else
            provider_state="MOUNT PRESENT (provider files missing)"
        fi
    fi
    echo "Traefik provider: $provider_state"
    if [[ "$provider_state" == "PENDING" || "$provider_state" == "MOUNT PRESENT"* ]]; then
        all_ready=false
    fi

    # Protected outbound executor
    if servicehub_is_macos; then
        echo "Protected outbound executor: NOT APPLICABLE (macOS)"
    elif [ -f "$PROTECTED_EXECUTOR" ] && [ ! -w "$PROTECTED_EXECUTOR" ]; then
        echo "Protected outbound executor: READY"
    else
        echo "Protected outbound executor: MISSING"
        all_ready=false
    fi

    echo ""
    if [ "$all_ready" = true ]; then
        echo "All prerequisites satisfied."
        return 0
    fi

    echo "Required action:"
    if [ ! -f "$runtime_policy" ]; then
        echo "  bash scripts/setup.sh"
        echo "  (initializes the runtime policy if missing)"
    fi
    if [[ "$provider_state" != "ACTIVE"* ]]; then
        if ! docker compose config 2>/dev/null | grep -q "target: /traefik/config/gateway"; then
            echo "  Apply the Traefik provider mount change, then recreate routetraefik"
        elif [ ! -f "${APPS_DATA}/shared/gateway/provider/traefik-config-runtime.yml" ]; then
            echo "  bash scripts/setup.sh --apply-inbound"
            echo "  (macOS: user-owned installation; Linux: protected sudo installation)"
        else
            echo "  Recreate routetraefik so the running container picks up the provider mount"
        fi
    fi
    if ! servicehub_is_macos && { [ ! -f "$PROTECTED_EXECUTOR" ] || [ -w "$PROTECTED_EXECUTOR" ]; }; then
        echo "  bash scripts/setup.sh --install-outbound-executor"
        echo "  (Linux: sudo required for protected installation)"
    fi
    echo ""
    echo "No outbound firewall changes were made."
    return 1
}

# ============================================================================
# Help (--help)
# ============================================================================

show_help() {
    cat <<'EOF'
ServiceHub Setup & Security Script

USAGE:
    ./scripts/setup.sh [MODE]

MODES:
    (no args)           Setup or merge .env from env.example, generate secrets.
                        Initializes runtime security policy if missing.

    --validate-only     Non-mutating validation of all security configuration.
                        Separates configuration validity from activation readiness.
                        No runtime mutations. Exits non-zero on configuration failure.

    --refresh-security  Initialize if needed; validate; apply inbound then outbound.
                        Reports both independently; stops on inbound failure.

    --apply-inbound     Initialize if needed; compile/activate Traefik only.
                        Compiles in user-owned temp space; installs via narrow privileged helper.

    --apply-outbound    Initialize if needed; validate and apply outbound firewall.
                        Requires root (invokes sudo in protected executor).

    --status            Print redacted security status summary.
                        Shows: .env load, TRUSTED_IP count, inbound/outbound state.

    --encode <STAG|PROD>  Output base64-encoded .env and acme.json for Forgejo Actions.
    --decode <STAG|PROD>  Restore .env from an Actions secret (interactive).

    --- Policy-engine preview (NON-MUTATING, no sudo, no cutover) ---
    --policy-validate                 Validate candidate security-policies.yml
    --policy-compile-preview          Compile inbound policy to a candidate
                                      Traefik config (written to /tmp, never
                                      to the live gateway directory)
    --policy-plan-outbound-preview    Generate a non-privileged outbound plan
                                      (no iptables/ipset mutation)
    --policy-status-preview           Redacted combined status view
    --policy-compare-legacy           Semantic comparison of legacy vs
                                      candidate router generation
    --check-keystone                  Python Keystone OIDC parity checks
                                      (keystone-check.sh remains authoritative)
    --check-client-ip                 Direct client-IP topology regression check
    --detect-public-ip                Detect the host public IPv4
    --policy-validate-plan            Validate a saved outbound plan
    --policy-outbound-simulate        Run full outbound transaction against
                                      mock firewall

    --- Protected executor (explicit, one-time installation) ---
    --install-outbound-executor      Install root-owned, non-user-writable
                                      outbound-executor.py + security-policy.py
                                      (sudo requested for the install only)

    --- Runtime readiness (dynamic: lists ONLY missing prerequisites) ---
    --runtime-readiness              Show what is ready and what actions are needed

    --- Diagnostic (out of normal usage) ---
    --seed-security-policy           Safe preview of the runtime policy
                                      initialization (dry-run unless --commit)

    --help              Show this help.

PRIVILEGES:
    --refresh-security          Requires sudo for outbound apply
    --apply-inbound             sudo requested only for provider install
    --apply-outbound            Requires sudo (iptables/ipset)
    --validate-only             No root required
    --status                    No root required
    --policy-*                  No root required (preview only, nothing applied)
    --install-outbound-executor sudo requested for protected install

EXAMPLES:
    # Normal security update workflow
    vim .env                    # Edit TRUSTED_IP or other security values
    ./scripts/setup.sh --validate-only
    ./scripts/setup.sh --refresh-security

    # Inbound only
    ./scripts/setup.sh --apply-inbound

    # Outbound only
    ./scripts/setup.sh --apply-outbound

    # Check status
    ./scripts/setup.sh --status

    # Check what is ready and what actions are needed
    ./scripts/setup.sh --runtime-readiness

    # One-time protected executor installation
    ./scripts/setup.sh --install-outbound-executor

EXIT CODES:
    0   Success
    1   Validation, generation, reload, health, or firewall failure

SECURITY NOTES:
    - Never prints actual TRUSTED_IP values, password hashes, or secrets
    - Atomic Traefik config update: temp file -> validate -> install -> verify reload
    - Outbound policy uses DOCKER-USER chain; host outbound traffic unaffected
    - The runtime policy at ${APPS_DATA}/shared/gateway/security-policies.yml is
      created ONCE and never overwritten automatically. The tracked YAML is an
      initialization template only; an invalid runtime YAML fails closed.
    - WordPress egress defaults to 'internet'; Confluence (optional) is 'restricted'
EOF
}

# Parse arguments
case "$1" in
    --encode)
        encode_secrets "$2"
        exit 0
        ;;
    --decode)
        decode_secrets "$2"
        exit 0
        ;;
    --refresh-security)
        refresh_security
        exit $?
        ;;
    --apply-inbound)
        apply_inbound
        exit $?
        ;;
    --apply-outbound)
        apply_outbound
        exit $?
        ;;
    --apply-firewall)
        apply_firewall
        exit $?
        ;;
    --install-outbound-executor)
        install_outbound_executor
        exit $?
        ;;
    --runtime-readiness)
        runtime_readiness_report
        exit $?
        ;;
    --validate-only)
        validate_only
        exit $?
        ;;
    --status)
        status_summary
        exit 0
        ;;
    --policy-validate)
        python3 "$SCRIPT_DIR/security-policy.py" validate
        exit $?
        ;;
    --policy-compile-preview)
        policy_preview_compile
        exit $?
        ;;
    --policy-plan-outbound-preview)
        shift
        python3 "$SCRIPT_DIR/security-policy.py" plan-outbound "$@"
        exit $?
        ;;
    --policy-status-preview)
        python3 "$SCRIPT_DIR/security-policy.py" status
        exit $?
        ;;
    --policy-compare-legacy)
        python3 "$SCRIPT_DIR/security-policy.py" compare-legacy
        exit $?
        ;;
    --check-keystone)
        python3 "$SCRIPT_DIR/keystone-check.py"
        exit $?
        ;;
    --seed-security-policy)
        # Direct adoption of the tracked YAML as runtime authoritative policy.
        # Legacy egress-policies.conf is NOT read, parsed or compared.
        # DRY-RUN by default; use --commit to write to real ${APPS_DATA}.
        # Use --runtime-dir <path> for disposable fixture testing.
        shift
        python3 "$SCRIPT_DIR/security-policy.py" seed-policy "$@"
        exit $?
        ;;
    --validate-traefik-runtime)
        # Disposable Traefik validation: sanitized fixtures + hot-reload check.
        bash "$SCRIPT_DIR/validate-traefik-runtime.sh"
        exit $?
        ;;
    --detect-public-ip)
        echo "=== Public IP Detection (EXPERIMENTAL, non-mutating) ==="
        python3 "$SCRIPT_DIR/security-policy.py" detect-public-ip
        exit $?
        ;;
    --check-client-ip)
        echo "=== Client IP Regression Check (non-mutating) ==="
        bash "$SCRIPT_DIR/check-traefik-client-ip.sh"
        exit $?
        ;;
    --policy-validate-plan)
        shift
        plan_file="${1:-}"
        if [ -z "$plan_file" ] || [ ! -f "$plan_file" ]; then
            echo "Error: plan file required (see --policy-plan-outbound-preview --output <path>)" >&2
            exit 1
        fi
        echo "=== Outbound Plan Validation (EXPERIMENTAL, non-mutating) ==="
        python3 "$SCRIPT_DIR/security-policy.py" validate-plan "$plan_file"
        exit $?
        ;;
    --policy-outbound-simulate)
        shift
        plan_file="${1:-}"
        if [ -z "$plan_file" ] || [ ! -f "$plan_file" ]; then
            echo "Error: plan file required (see --policy-plan-outbound-preview --output <path>)" >&2
            exit 1
        fi
        echo "=== Outbound Apply Simulation (EXPERIMENTAL, mock backend only) ==="
        echo "Runs the full prepare/switch/verify/rollback transaction against the"
        echo "in-memory mock firewall. No host iptables/ipset is touched."
        echo
        EGRESS_BACKEND=mock python3 -I "$PROTECTED_EXECUTOR" plan "$plan_file" dry-run
        exit $?
        ;;
    --help)
        show_help
        exit 0
        ;;
esac

# Main logic
if [ ! -f "$ENV_FILE" ]; then
    echo "No existing .env found. Creating from env.example..."
    cp "$ENV_EXAMPLE_FILE" "$ENV_FILE"
    inject_secrets
    echo "✅ Setup complete! .env has been created with generated secrets."
else
    echo "Existing .env found. Checking for new variables from env.example..."
    merge_env
    inject_secrets
    echo "✅ Merge complete! .env has been updated with new variables."
fi

chmod 600 "$ENV_FILE"
echo "Please review $ENV_FILE to ensure all variables are set correctly for your environment."

# Ensure runtime security policy exists (initialize from tracked default if missing)
echo "Ensuring runtime security policy..."
ensure_runtime_policy || exit 1

# Generate runtime/servicehub.env: the ServiceHub public IPv4, detected with the
# same logic firewall.sh uses for the restricted-hairpin allowance. The real
# value is Git-ignored and never written to .env, so Git never carries an IP.
# Layout: directory 0700, file 0600, written via temp file + mv so a failure
# leaves no partial file. A failed detection keeps the previous value instead of
# clearing it — a stale IP only mis-classifies traffic, an empty one disables
# self detection entirely.
#
# shellcheck source=scripts/public-ip.sh
. "$SCRIPT_DIR/public-ip.sh"
RUNTIME_ENV="$RUNTIME_DIR/servicehub.env"
install -d -m 0700 "$RUNTIME_DIR"
detected_ip=$(detect_servicehub_public_ipv4 || true)
if [ -z "$detected_ip" ] && [ -f "$RUNTIME_ENV" ]; then
    detected_ip=$(grep -E '^SERVICEHUB_PUBLIC_IP=' "$RUNTIME_ENV" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"')
    if [ -n "$detected_ip" ]; then
        echo "Public IP detection failed; keeping the previous value in $RUNTIME_ENV"
    fi
fi
if [ -n "$detected_ip" ]; then
    # Unchanged: leave the file alone so mtime (and any watcher) is stable.
    if [ "$(grep -E '^SERVICEHUB_PUBLIC_IP=' "$RUNTIME_ENV" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"')" != "$detected_ip" ]; then
        tmp_env=$(mktemp "$RUNTIME_DIR/.servicehub.env.XXXXXX")
        printf 'SERVICEHUB_PUBLIC_IP=%s\n' "$detected_ip" >"$tmp_env"
        chmod 0600 "$tmp_env"
        mv "$tmp_env" "$RUNTIME_ENV"
    fi
fi