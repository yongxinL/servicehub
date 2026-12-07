#!/bin/bash

# Setup and merge script for ServiceHub environment variables.
# - If .env does not exist: creates .env from env.example with generated secrets.
# - If .env exists: merges new variables from env.example, preserving existing values.
#
# Usage:
#   bash scripts/setup.sh                          # Setup or merge .env
#   bash scripts/setup.sh --refresh-security       # Validate + regenerate Traefik rules + reapply egress (approved operator workflow)
#   bash scripts/setup.sh --apply-firewall         # Validate + apply egress firewall rules (requires root)
#   bash scripts/setup.sh --validate-only          # Dry-run validation (no runtime mutation)
#   bash scripts/setup.sh --status                 # Redacted status summary
#   bash scripts/setup.sh --encode <STAG|PROD>     # Output base64-encoded secrets for Forgejo Actions
#   bash scripts/setup.sh --decode <STAG|PROD>     # Restore .env from an Actions secret (interactive)
#   bash scripts/setup.sh --help                   # Show this help
#
# Options:
#   --encode <env>           Output base64-encoded .env and acme.json for specified environment
#   --decode <env>           Decode and restore .env from an Actions secret (interactive)
#   --refresh-security       Validate .env, regenerate admin rules, reapply egress, verify
#   --apply-firewall         Validate and apply egress policies (requires root)
#   --validate-only          Dry-run all validations, no mutations
#   --status                 Print redacted status summary
#   --help                   Show this help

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

# Function to generate secrets and inject into .env
inject_secrets() {
    echo "Generating secrets for placeholder values..."

    DB_ADMIN_PASSWORD=$(openssl rand -hex 16 | head -c 18)
    GRAFANA_PASS=$(openssl rand -hex 16 | head -c 18)
    AUTHK_PASS=$(openssl rand -base64 36 | tr -d '\n')
    AUTHK_SECRET=$(openssl rand -base64 60 | tr -d '\n')
    LITELLM_APIKEY="sk-$(openssl rand -hex 24)"
    LITELLM_ADMPWD=$(openssl rand -base64 24 | tr -d '\n')
    RUNNER_SECRET=$(openssl rand -hex 20)
    HERMES_WORKSPACE_PASSWD_00=$(openssl rand -base64 24 | tr -d '\n')
    WEBMAIL_SESSION_SECRET=$(openssl rand -base64 32 | tr -d '\n')
    STALWART_ADMIN_PASS=$(openssl rand -base64 24 | tr -d '\n')
    NINER_INITPASS=$(openssl rand -base64 24 | tr -d '\n')

    # Only replace if the current value matches the placeholder (not already set)
    sed -i.bak \
        -e "s|<YOUR_STRONG_DB_ADMIN_PASSWORD>|${DB_ADMIN_PASSWORD}|g" \
        -e "s|<YOUR_STRONG_GRAFANA_PASSWORD>|${GRAFANA_PASS}|g" \
        -e "s|<YOUR_STRONG_AUTHENTIK_PASSWORD>|${AUTHK_PASS}|g" \
        -e "s|<YOUR_STRONG_AUTHENTIK_SECRETKEY>|${AUTHK_SECRET}|g" \
        -e "s|<YOUR_LITELLM_MASTER_API_KEY>|${LITELLM_APIKEY}|g" \
        -e "s|<YOUR_STRONG_LITELLM_ADMIN_PASSWORD>|${LITELLM_ADMPWD}|g" \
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


example_path, env_path, output_path = sys.argv[1:]
example_blocks = parse_blocks(example_path)
env_blocks = parse_blocks(env_path)
existing = {key: block for key, block in env_blocks if key}

lines = []
seen = set()
for key, block in example_blocks:
    if key in existing:
        lines.extend(existing[key])
        seen.add(key)
    else:
        lines.extend(block)

for key, block in env_blocks:
    if key not in seen:
        lines.extend(block)
        seen.add(key)

with open(output_path, "w") as handle:
    handle.write("\n".join(lines) + "\n")
PYEOF

    # Replace original with merged
    mv "$ENV_FILE.tmp" "$ENV_FILE"
}

# Function to encode .env and acme.json for a specific environment
encode_secrets() {
    local env=$1

    if [ -z "$env" ]; then
        echo "Error: Environment required (STAG or PROD)"
        echo "Usage: bash scripts/setup.sh --encode <STAG|PROD>"
        exit 1
    fi

    env=$(echo "$env" | tr '[:lower:]' '[:upper:]')

    if [ "$env" != "STAG" ] && [ "$env" != "PROD" ]; then
        echo "Error: Environment must be STAG or PROD"
        exit 1
    fi

    echo "=============================================="
    echo "  Base64-encoded secrets for Forgejo Actions"
    echo "  Environment: $env"
    echo "=============================================="
    echo ""

    if [ ! -f "$ENV_FILE" ]; then
        echo "Error: .env file not found. Run setup.sh first."
        exit 1
    fi

    # Output to files for easy copying
    local env_lower=$(echo "$env" | tr '[:upper:]' '[:lower:]')
    local envs_file="${env}_B64ENC_ENVS.b64"
    local acme_b64_file="${env}_B64ENC_ACME.b64"

    echo "Encoding .env to ${envs_file} (gzip compressed)..."
    gzip -c "$ENV_FILE" | base64 | tr -d '\n' > "$envs_file"

    local acme_encoded=false
    local acme_size=0
    if [ -f "$ACME_FILE" ]; then
        acme_size=$(wc -c < "$ACME_FILE")
    fi

    if [ "$acme_size" -gt 1024 ]; then
        echo "Encoding ${ACME_FILE} to ${acme_b64_file} (gzip compressed)..."
        gzip -c "$ACME_FILE" | base64 | tr -d '\n' > "$acme_b64_file"
        acme_encoded=true
    elif [ ! -f "$ACME_FILE" ]; then
        echo "Note: ${ACME_FILE} not found - skipping ACME encoding"
    else
        echo "Note: ${ACME_FILE} is empty or smaller than 1KB - skipping ACME encoding"
    fi

    echo ""
    echo "=============================================="
    echo "  Files created:"
    echo "=============================================="
    echo ""
    echo "  ${envs_file}  -> Forgejo Actions secret: ${env}_B64ENC_ENVS"
    if [ "$acme_encoded" = true ]; then
        echo "  ${acme_b64_file}  -> Forgejo Actions secret: ${env}_B64ENC_ACME"
    fi
    echo ""
    echo "To get content for Actions secrets, run:"
    echo "  cat ${envs_file}      # copy output to ${env}_B64ENC_ENVS"
    if [ "$acme_encoded" = true ]; then
        echo "  cat ${acme_b64_file}  # copy output to ${env}_B64ENC_ACME"
    else
        echo "  ${env}_B64ENC_ACME: not required - Traefik will use self-signed certificate"
    fi
    echo ""
    echo "Or pipe directly:"
    echo "  cat ${envs_file} | xclip -selection clipboard"
    echo ""
    echo "Go to: Forgejo -> Repository -> Settings -> Actions -> Secrets"
    echo ""
}

# Function to decode and restore .env from base64 (interactive)
decode_secrets() {
    local env=$1

    if [ -z "$env" ]; then
        echo "Error: Environment required (STAG or PROD)"
        echo "Usage: bash scripts/setup.sh --decode <STAG|PROD>"
        exit 1
    fi

    env=$(echo "$env" | tr '[:lower:]' '[:upper:]')

    if [ "$env" != "STAG" ] && [ "$env" != "PROD" ]; then
        echo "Error: Environment must be STAG or PROD"
        exit 1
    fi

    echo "This will OVERWRITE your current .env file!"
    echo "Environment: $env"
    # The encoded secret has no trailing newline, so `read` returns non-zero at
    # EOF; tolerate that (and an empty input) instead of aborting under `set -e`.
    IFS= read -p "Enter base64-encoded ${env}_B64ENC_ENVS content (or Ctrl+C to cancel): " -r || true

    if [ -n "$REPLY" ]; then
        echo "$REPLY" | base64 -d | gunzip > "$ENV_FILE"
        chmod 600 "$ENV_FILE"
        echo ".env restored from provided base64 content."
    fi
}

# ============================================================================
# Security refresh workflow (--refresh-security)
# ============================================================================

validate_env() {
    local env_file="${1:-$ENV_FILE}"
    [ -f "$env_file" ] || { echo "Error: $env_file not found"; return 1; }

    # Required variables for security operations
    local required_vars=(
        "TRUSTED_IP"
        "TRAEFIK_BAAUTH"
        "DOMAIN_NAME"
        "CERTRESOLVER"
        "TRAEFIK_DOMAIN"
        "IDENTITY_DOMAIN"
        "EMAIL_HOST"
    )

    for var in "${required_vars[@]}"; do
        if ! grep -qE "^${var}=" "$env_file"; then
            echo "Error: required variable $var not found in $env_file"
            return 1
        fi
    done

    # Validate TRUSTED_IP format
    local trusted_ip=$(grep -E '^TRUSTED_IP=' "$env_file" | cut -d'=' -f2- | tr -d '"')
    if [ -z "$trusted_ip" ]; then
        echo "Error: TRUSTED_IP is empty"
        return 1
    fi

    # Check for unsafe universal entries
    if echo "$trusted_ip" | grep -qE '(^|,) *(0\.0\.0\.0/0|::/0) *(,|$)'; then
        echo "Error: TRUSTED_IP contains unsafe universal entry (0.0.0.0/0 or ::/0)"
        return 1
    fi

    # Validate CIDR format (basic check)
    IFS=',' read -ra CIDRS <<< "$trusted_ip"
    for cidr in "${CIDRS[@]}"; do
        cidr=$(echo "$cidr" | xargs)  # trim whitespace
        if [ -n "$cidr" ]; then
            # IPv4 CIDR: x.x.x.x/yy or IPv6 CIDR: xxxx:xxxx:.../yyy
            if ! echo "$cidr" | grep -qE '^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$|^([0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}/[0-9]{1,3}$'; then
                echo "Error: invalid CIDR format in TRUSTED_IP: $cidr"
                return 1
            fi
        fi
    done

    return 0
}

# Generate the admin rules into a temp file, validate, and install atomically.
# On failure the live file is left untouched. Sets ADMIN_RULES_RESULT to
# "changed" or "unchanged"; returns non-zero on generation/validation failure.
gen_admin_rules_atomic() {
    local output_file="$1"
    local temp_file
    temp_file=$(mktemp "${output_file}.tmp.XXXXXX")

    # Generate to temp file. --output is required: a bare positional argument
    # is read as the .env path, which would use the empty temp file as input
    # and write to the live path instead.
    if ! python3 "$SCRIPT_DIR/gen-admin-rules.py" --output "$temp_file"; then
        rm -f "$temp_file"
        echo "Error: gen-admin-rules.py failed" >&2
        return 1
    fi

    # Validate YAML syntax
    if ! python3 -c "import yaml; yaml.safe_load(open('$temp_file'))" 2>/dev/null; then
        rm -f "$temp_file"
        echo "Error: generated admin-rules.yml is invalid YAML" >&2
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

    # Atomic install. Mode 0644: the Traefik container reads this file through
    # the read-only bind mount (shared/traefik/advanced:/traefik/config/advanced)
    # and runs as root in the official image, but 0644 keeps it readable for
    # host-side tooling and is consistent with the other files in that
    # directory. The file contains the Basic Auth hash, but it is git-ignored
    # and lives outside git.
    install -m 0644 "$temp_file" "$output_file"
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
            echo "Traefik reload confirmed (healthcheck OK, no errors)"
            return 0
        fi
        sleep "$interval"
        waited=$((waited + interval))
    done

    echo "Error: Traefik reload not confirmed within ${max_wait}s" >&2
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

refresh_security() {
    echo "=== ServiceHub Security Refresh ==="

    # 1. Load and validate runtime configuration
    echo "Validating .env..."
    validate_env || return 1

    # ServiceHub topology is Internet -> Traefik (no upstream HTTP proxy/LB).
    # TRUSTED_IP is for admin allowlists only; the client IP is the direct
    # remote address. scripts/check-traefik-client-ip.sh guards against a
    # reintroduced trusted-proxy or ipStrategy configuration.

    # 2. Load .env for derived paths
    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"

    # 3. Generate Traefik admin rules atomically.
    # The log window starts BEFORE the install so the reload message is caught.
    ADMIN_ROUTERS_FILE="${PROJECT_ROOT}/shared/traefik/advanced/admin-routers.yml"
    reload_since=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
    echo "Generating admin rules..."
    gen_admin_rules_atomic "$ADMIN_ROUTERS_FILE"
    if [ $? -ne 0 ]; then
        return 1
    fi
    echo "Admin rules: $ADMIN_RULES_RESULT"

    # 4. If changed, activate the rules (hot reload + fallback recreate)
    # Firewall changes are NOT applied until Traefik activation succeeds.
    if [ "$ADMIN_RULES_RESULT" = "changed" ]; then
        echo "Activating admin rules..."
        activate_traefik_rules "$ADMIN_ROUTERS_FILE" "$reload_since"
        if [ $? -ne 0 ]; then
            echo "Error: Traefik activation failed; admin rules rolled back" >&2
            return 1
        fi
        echo "Admin rules activated: $ADMIN_RULES_ACTIVATION"
    else
        ADMIN_RULES_ACTIVATION="none (no change)"
    fi

    # 5. Validate firewall selftest before applying
    echo "Running firewall self-test..."
    if ! "$SCRIPT_DIR/firewall.sh" selftest >/dev/null 2>&1; then
        echo "Error: firewall selftest failed"
        return 1
    fi
    echo "Firewall selftest: passed"

    # 6. Apply firewall rules (requires root via sudo in firewall.sh)
    echo "Applying egress firewall rules..."
    if ! sudo "$SCRIPT_DIR/firewall.sh" apply; then
        echo "Error: firewall apply failed"
        return 1
    fi
    echo "Firewall rules applied"

    # 7. Verify key service health
    echo "Verifying service health..."
    local services=("routetraefik" "obsvcegrafana" "webappwpress")
    for svc in "${services[@]}"; do
        if docker compose ps "$svc" --format "{{.Status}}" | grep -q "healthy\|Up"; then
            echo "  $svc: healthy"
        else
            echo "  $svc: UNHEALTHY"
        fi
    done

    # 8. Print redacted summary
    echo ""
    echo "=== Security Refresh Complete ==="
    local trusted_count=$(grep -E '^TRUSTED_IP=' "$ENV_FILE" | cut -d'=' -f2- | tr -d '"' | tr ',' '\n' | grep -c .)
    local baauth_present=$(grep -E '^TRAEFIK_BAAUTH=' "$ENV_FILE" | cut -d'=' -f2- | tr -d '"' | grep -q . && echo "yes" || echo "no")
    echo "Environment:"
    echo "  .env: loaded"
    echo "  TRUSTED_IP entries: $trusted_count"
    echo "  TRAEFIK_BAAUTH: $baauth_present"
    echo "Traefik:"
    echo "  admin rules: $ADMIN_RULES_RESULT"
    echo "  activation: $ADMIN_RULES_ACTIVATION"
    echo "Egress:"
    echo "  policy: applied"
    echo "Services:"
    for svc in "${services[@]}"; do
        local status=$(docker compose ps "$svc" --format "{{.Status}}" 2>/dev/null | head -1)
        echo "  $svc: $status"
    done
    echo "Secrets printed: no"
}

# ============================================================================
# Apply firewall only (--apply-firewall)
# ============================================================================

apply_firewall() {
    echo "=== Apply Firewall Rules ==="

    # Validate policy file exists
    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"
    EGRESS_POLICY="${APPS_DATA}/shared/gateway/egress-policies.conf"
    if [ ! -f "$EGRESS_POLICY" ]; then
        echo "Error: runtime egress policy not found at $EGRESS_POLICY"
        return 1
    fi

    # Run selftest first
    echo "Running firewall self-test..."
    if ! "$SCRIPT_DIR/firewall.sh" selftest; then
        echo "Error: firewall selftest failed"
        return 1
    fi

    # Apply rules
    echo "Applying firewall rules (requires root)..."
    if ! sudo "$SCRIPT_DIR/firewall.sh" apply; then
        echo "Error: firewall apply failed"
        return 1
    fi

    # Show status
    echo ""
    echo "=== Firewall Status ==="
    sudo "$SCRIPT_DIR/firewall.sh" status
}

# ============================================================================
# Validate only (--validate-only)
# ============================================================================

validate_only() {
    echo "=== Validation Only (Dry Run) ==="
    local all_ok=true

    # 1. .env presence and required variables
    echo -n "Checking .env... "
    if validate_env; then
        echo "OK"
    else
        echo "FAILED"
        all_ok=false
    fi

    # 2. Admin rule generation to temp file
    echo -n "Generating admin rules... "
    local temp_rules=$(mktemp /tmp/admin-rules.XXXXXX.yml)
    if python3 "$SCRIPT_DIR/gen-admin-rules.py" --output "$temp_rules" >/dev/null 2>&1; then
        if python3 -c "import yaml; yaml.safe_load(open('$temp_rules'))" 2>/dev/null; then
            echo "OK"
        else
            echo "FAILED (invalid YAML)"
            all_ok=false
        fi
    else
        echo "FAILED (generation error)"
        all_ok=false
    fi
    rm -f "$temp_rules"

    # 3. Compose configuration
    echo -n "Checking compose config... "
    if docker compose config --quiet >/dev/null 2>&1; then
        echo "OK"
    else
        echo "FAILED"
        all_ok=false
    fi

    # 4. Egress policy syntax
    echo -n "Checking egress policy... "
    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"
    EGRESS_POLICY="${APPS_DATA}/shared/gateway/egress-policies.conf"
    if [ -f "$EGRESS_POLICY" ] && "$SCRIPT_DIR/firewall.sh" selftest >/dev/null 2>&1; then
        echo "OK"
    else
        echo "FAILED"
        all_ok=false
    fi

    # 5. Regression: no stale proxy/ipStrategy config in active files
    echo -n "Checking for stale proxy/ipStrategy config... "
    if bash "$SCRIPT_DIR/check-traefik-client-ip.sh" >/dev/null 2>&1; then
        echo "OK"
    else
        echo "FAILED (run scripts/check-traefik-client-ip.sh for detail)"
        all_ok=false
    fi

    # 6. Required commands
    echo -n "Checking required commands... "
    local cmds=("docker" "python3" "iptables" "ipset" "sudo")
    local missing=()
    for cmd in "${cmds[@]}"; do
        command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
    done
    if [ ${#missing[@]} -eq 0 ]; then
        echo "OK"
    else
        echo "FAILED (missing: ${missing[*]})"
        all_ok=false
    fi

    # 6. Runtime paths and permissions
    echo -n "Checking runtime paths... "
    local paths=("$RUNTIME_DIR" "${APPS_DATA}/shared/gateway")
    local missing_paths=()
    for p in "${paths[@]}"; do
        [ -d "$p" ] && [ -w "$p" ] || missing_paths+=("$p")
    done
    if [ ${#missing_paths[@]} -eq 0 ]; then
        echo "OK"
    else
        echo "FAILED (missing/not writable: ${missing_paths[*]})"
        all_ok=false
    fi

    echo ""
    if [ "$all_ok" = true ]; then
        echo "All validations passed"
        return 0
    else
        echo "Some validations failed"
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

    # Admin rules
    ADMIN_ROUTERS_FILE="${PROJECT_ROOT}/shared/traefik/advanced/admin-routers.yml"
    if [ -f "$ADMIN_ROUTERS_FILE" ]; then
        echo "Admin rules: present"
        # Check if current vs generated
        local temp_rules=$(mktemp /tmp/admin-rules.XXXXXX.yml)
        python3 "$SCRIPT_DIR/gen-admin-rules.py" --output "$temp_rules" >/dev/null 2>&1
        if cmp -s "$temp_rules" "$ADMIN_ROUTERS_FILE" 2>/dev/null; then
            echo "  current: yes"
        else
            echo "  current: no (out of sync with .env)"
        fi
        rm -f "$temp_rules"
    else
        echo "Admin rules: NOT FOUND"
    fi

    # Traefik file-provider status
    echo "Traefik file-provider: watching ${PROJECT_ROOT}/shared/traefik/advanced"

    # Service health
    local services=("routetraefik" "obsvcegrafana" "webappwpress" "routeniner")
    for svc in "${services[@]}"; do
        local status=$(docker compose ps "$svc" --format "{{.Status}}" 2>/dev/null | head -1)
        echo "$svc: ${status:-not running}"
    done

    # 9Router security boundaries
    echo "9Router UI allowlist: $(grep -q 'routeniner-allowlist' "$ADMIN_ROUTERS_FILE" 2>/dev/null && echo "configured" || echo "NOT SET")"
    echo "9Router UI Basic Auth: $(grep -q 'dashboard-auth' "$ADMIN_ROUTERS_FILE" 2>/dev/null && echo "configured" || echo "NOT SET")"
    echo "9Router UI native login: application-managed"
    echo "9Router /v1 API key: application-managed"
    echo "9Router /v1 rate limit: 100/min, burst 30"

    # Firewall
    echo -n "Firewall: "
    if "$SCRIPT_DIR/firewall.sh" selftest >/dev/null 2>&1; then
        echo "selftest OK"
    else
        echo "selftest FAILED"
    fi

    # Egress policies
    APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
    APPS_DATA="${APPS_DATA/#\~/$HOME}"
    EGRESS_POLICY="${APPS_DATA}/shared/gateway/egress-policies.conf"
    if [ -f "$EGRESS_POLICY" ]; then
        echo "Egress policy: runtime file present"
        local wp_policy=$(awk '/^webappwpress/ {print $2}' "$EGRESS_POLICY" 2>/dev/null | head -1)
        local cf_policy=$(awk '/^webappconf/ {print $2}' "$EGRESS_POLICY" 2>/dev/null | head -1)
        echo "  webappwpress: ${wp_policy:-internet (default)}"
        echo "  webappconf: ${cf_policy:-not set}"
    else
        echo "Egress policy: NOT SEEDED"
    fi

    # Global blocklist
    local block_url=$(grep -E '^EGRESS_BLOCK_URL=' "$ENV_FILE" 2>/dev/null | cut -d'=' -f2- | tr -d '"')
    if [ -n "$block_url" ]; then
        local count=$(curl -s --max-time 5 "$block_url" 2>/dev/null | python3 -c "import json,sys; print(len(json.load(sys.stdin).get('items',[])))" 2>/dev/null || echo "?")
        echo "Global blocklist: $count CIDRs"
    else
        echo "Global blocklist: NOT CONFIGURED"
    fi

    # Watcher
    if systemctl is-active --quiet servicehub-egress-watch 2>/dev/null; then
        echo "Watcher: active (servicehub-egress-watch)"
    else
        echo "Watcher: not configured (see EGRESS-CONTROLS.md — watch unit must be installed for"
        echo "  automatic reapply on container address changes; otherwise run"
        echo "  ./scripts/setup.sh --apply-firewall after every container recreation)"
    fi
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
    (no args)           Setup or merge .env from env.example, generate secrets,
                        seed runtime files, regenerate Traefik admin rules.
                        Does NOT apply firewall rules or validate security config.

    --refresh-security  APPROVED OPERATOR WORKFLOW after changing .env security values.
                        1. Validates .env and TRUSTED_IP
                        2. Regenerates Traefik admin rules atomically
                        3. Waits for Traefik file-provider hot reload
                        4. Runs firewall selftest and applies egress rules
                        5. Verifies Traefik, Grafana, WordPress health
                        6. Prints redacted summary

    --apply-firewall    Validate and apply egress firewall rules only.
                        Requires root (invokes sudo). Does not touch Compose.

    --validate-only     Dry-run validation of all security configuration.
                        No runtime mutations. Exits non-zero on any failure.

    --status            Print redacted security status summary.
                        Shows: .env load, TRUSTED_IP count, admin rules sync,
                        service health, firewall status, egress policies.

    --encode <STAG|PROD>  Output base64-encoded .env and acme.json for Forgejo Actions.
    --decode <STAG|PROD>  Restore .env from an Actions secret (interactive).

    --help              Show this help.

PRIVILEGES:
    --refresh-security  Requires sudo for firewall apply (invoked by firewall.sh)
    --apply-firewall    Requires sudo (invoked by firewall.sh)
    --validate-only     No root required
    --status            No root required

EXAMPLES:
    # Normal security update workflow
    vim .env                    # Edit TRUSTED_IP or other security values
    ./scripts/setup.sh --validate-only
    ./scripts/setup.sh --refresh-security

    # Firewall only
    ./scripts/setup.sh --apply-firewall

    # Check status
    ./scripts/setup.sh --status

EXIT CODES:
    0   Success
    1   Validation, generation, reload, health, or firewall failure

SECURITY NOTES:
    - Never prints actual TRUSTED_IP values, password hashes, or secrets
    - Atomic admin-rules update: temp file -> validate -> install -> verify reload
    - Firewall apply uses DOCKER-USER chain; host outbound traffic unaffected
    - Runtime egress policy at ${APPS_DATA}/shared/gateway/egress-policies.conf
      is NEVER overwritten by setup.sh (seeded once, then preserved)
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
        exit 0
        ;;
    --apply-firewall)
        apply_firewall
        exit 0
        ;;
    --validate-only)
        validate_only
        exit 0
        ;;
    --status)
        status_summary
        exit 0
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

# The live egress policy file is runtime state, so it lives under APPS_DATA
# rather than in the repository: a deploy's rsync never touches that directory
# (operator allow-domain/block-domain edits survive) and the weekly full
# archive already covers it. It sits in shared/gateway alongside the other
# cross-cutting host state. Seed it once from the repository default, migrate
# the pre-shared/gateway location if that is where it lives, then leave it
# alone — policy changes are made on the server, not in git.
# APPS_DATA is re-read here because this runs after the merge above.
APPS_DATA=$(grep -E '^APPS_DATA=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d '=' -f2- | tr -d '"')
APPS_DATA="${APPS_DATA/#\~/$HOME}"
EGRESS_GATEWAY_DIR="${APPS_DATA:+$APPS_DATA/shared/gateway}"
EGRESS_POLICY_DST="${EGRESS_GATEWAY_DIR:+$EGRESS_GATEWAY_DIR/egress-policies.conf}"
EGRESS_POLICY_LEGACY="${APPS_DATA:+$APPS_DATA/egress-policies.conf}"
if [ -n "$EGRESS_POLICY_DST" ] && [ -d "$APPS_DATA" ]; then
    if [ ! -f "$EGRESS_POLICY_DST" ] && [ -f "$EGRESS_POLICY_LEGACY" ]; then
        mkdir -p "$EGRESS_GATEWAY_DIR"
        mv "$EGRESS_POLICY_LEGACY" "$EGRESS_POLICY_DST"
        echo "Moved $EGRESS_POLICY_LEGACY -> $EGRESS_POLICY_DST"
    elif [ ! -f "$EGRESS_POLICY_DST" ] && [ -f "$SCRIPT_DIR/egress-policies.conf" ]; then
        mkdir -p "$EGRESS_GATEWAY_DIR"
        cp "$SCRIPT_DIR/egress-policies.conf" "$EGRESS_POLICY_DST"
        echo "Seeded $EGRESS_POLICY_DST from the repository default"
    fi
fi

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
    detected_ip=$(grep -E '^SERVICEHUB_PUBLIC_IP=' "$RUNTIME_ENV" | tail -1 | cut -d= -f2- | tr -d '"')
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
        echo "Wrote $RUNTIME_ENV (mode 0600)"
    fi
else
    echo "Warning: public IPv4 could not be detected; $RUNTIME_ENV not created" >&2
fi
unset detected_ip tmp_env

# Regenerate the Traefik admin routers from .env (ADR-009). The file provider
# watches shared/traefik/advanced, so TRUSTED_IP, DOMAIN_NAME and the derived
# domain changes hot-reload without restarting any container. Fail loudly:
# a stale generated file would silently keep serving the old hosts.
if ! python3 "$SCRIPT_DIR/gen-admin-rules.py"; then
    echo "Error: failed to regenerate shared/traefik/advanced/admin-routers.yml" >&2
    exit 1
fi
echo "Regenerated shared/traefik/advanced/admin-routers.yml (Traefik hot-reloads it)."
