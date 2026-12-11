#!/bin/sh
# REFERENCE ONLY — NOT ACTIVE
# Snapshot of scripts/check-traefik-client-ip.sh captured at commit 38bb031 (branch dev/adr-012-wordpress-oidc-mariadb).
# The ACTIVE copy remains at scripts/check-traefik-client-ip.sh and is still called by setup.sh, systemd units,
# Forgejo workflows and runbooks. Do not edit this copy; do not run it.

# Regression check: ServiceHub topology is Internet -> Traefik.
#
# There is no upstream HTTP proxy/LB in front of Traefik, so the active
# configuration must contain:
#   - no TRAEFIK_TRUSTED_PROXY_CIDRS variable
#   - no forwardedHeaders.trustedIPs configuration
#   - no ipStrategy / sourceCriterion in the rate-limit middlewares
#
# TRUSTED_IP stays as the administrative client allowlist (Grafana, Traefik
# dashboard) only — it is never a trusted-proxy list.
#
# Docs may mention these names when explaining the direct topology, so the
# scan covers active configuration only (compose/, shared/, scripts/,
# env.example). Historical records under docs/ are out of scope.

set -u

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT" || exit 1

FAILED=0

report() {
    echo "FAIL: $1" >&2
    FAILED=1
}

# Scan targets: active configuration only (not docs/).
SCAN_DIRS="compose shared scripts docker-compose.yml env.example"

# The checker scripts themselves are excluded: they must name the forbidden
# identifiers in order to detect them. This mirrors the self-exclusion below.
EXCLUDES="--exclude=check-traefik-client-ip.sh --exclude=security-policy.py --exclude=test-security-policy.py"

# 1. No trusted-proxy variable in active configuration.
if grep -Rn --exclude-dir=.git --exclude-dir=__pycache__ \
    $EXCLUDES \
    'TRAEFIK_TRUSTED_PROXY_CIDRS' $SCAN_DIRS 2>/dev/null \
    | grep -q .; then
    report "TRAEFIK_TRUSTED_PROXY_CIDRS is present in active configuration"
    grep -Rn --exclude-dir=.git --exclude-dir=__pycache__ \
        $EXCLUDES \
        'TRAEFIK_TRUSTED_PROXY_CIDRS' $SCAN_DIRS 2>/dev/null >&2
fi

# 2. No forwardedHeaders.trustedIPs configuration in YAML (non-comment lines).
#    Match YAML key form: "forwardedHeaders:" or "forwardedHeaders.trustedIPs:"
if grep -RnE --exclude-dir=.git --exclude-dir=__pycache__ \
    $EXCLUDES \
    '^[[:space:]]*forwardedHeaders[.:]' $SCAN_DIRS 2>/dev/null \
    | grep -q .; then
    report "forwardedHeaders is present in active configuration (YAML)"
    grep -RnE --exclude-dir=.git --exclude-dir=__pycache__ \
        $EXCLUDES \
        '^[[:space:]]*forwardedHeaders[.:]' $SCAN_DIRS 2>/dev/null >&2
fi

# 3. No ipStrategy or sourceCriterion in YAML (non-comment lines).
#    Match YAML key form: "ipStrategy:" or "sourceCriterion:"
if grep -RnE --exclude-dir=.git --exclude-dir=__pycache__ \
    $EXCLUDES \
    '^[[:space:]]*(ipStrategy|sourceCriterion):' $SCAN_DIRS 2>/dev/null \
    | grep -q .; then
    report "ipStrategy/sourceCriterion is present in active configuration (YAML)"
    grep -RnE --exclude-dir=.git --exclude-dir=__pycache__ \
        $EXCLUDES \
        '^[[:space:]]*(ipStrategy|sourceCriterion):' $SCAN_DIRS 2>/dev/null >&2
fi

if [ "$FAILED" -ne 0 ]; then
    echo "ServiceHub topology is Internet -> Traefik: no trusted proxy, no ipStrategy." >&2
    echo "See docs/operations/services/traefik.md#client-ip-strategy" >&2
    exit 1
fi

echo "OK: direct client-IP topology (no trusted proxy, no ipStrategy/sourceCriterion)"
exit 0
