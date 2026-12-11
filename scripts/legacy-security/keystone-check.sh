#!/bin/sh
# REFERENCE ONLY — NOT ACTIVE
# Snapshot of scripts/keystone-check.sh captured at commit 38bb031 (branch dev/adr-012-wordpress-oidc-mariadb).
# The ACTIVE copy remains at scripts/keystone-check.sh and is still called by setup.sh, systemd units,
# Forgejo workflows and runbooks. Do not edit this copy; do not run it.

# Keystone OIDC provider readiness validation (ADR-012 Phase 4).
#
# Read-only checks against the running WordPress + Keystone OIDC instance:
#   1. discovery document reachable and valid JSON
#   2. all endpoint URLs are public HTTPS on the expected hostname
#   3. JWKS reachable with an RSA/RS256 key
#   4. authorization flow basics (unauth redirect, invalid client/redirect rejection)
#
# Usage:  bash scripts/keystone-check.sh [BASE_URL] [CLIENT_ID] [REDIRECT_URI]
#   BASE_URL defaults to https://$WORKSPACE_DOMAIN (from .env when present).
#   CLIENT_ID is an existing Keystone client id (public, not a secret). It is
#   required for the unauthenticated-redirect check; without it that one check
#   is skipped and the rest still run.
#   REDIRECT_URI must be one of the redirect URIs registered for CLIENT_ID.
#   If omitted, the unauthenticated-redirect check is skipped.
# Exits 0 when all checks pass; 1 otherwise. No secrets are read or printed.

set -uo pipefail

fail() { echo "keystone-check: FAIL: $*" >&2; exit 1; }

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" &> /dev/null && pwd)

# Resolve the public base URL: argument, else WORKSPACE_DOMAIN from .env.
# WORKSPACE_DOMAIN may itself reference DOMAIN_NAME, so resolve that too.
BASE_URL=${1:-}
CLIENT_ID=${2:-}
REDIRECT_URI=${3:-}
if [ -z "$BASE_URL" ]; then
    ENV_FILE="$SCRIPT_DIR/../.env"
    DOMAIN=$(sed -n 's/^WORKSPACE_DOMAIN=//p' "$ENV_FILE" 2>/dev/null | tail -1 | tr -d '"')
    [ -n "$DOMAIN" ] || fail "no BASE_URL argument and WORKSPACE_DOMAIN not found in .env"
    APEX=$(sed -n 's/^DOMAIN_NAME=//p' "$ENV_FILE" 2>/dev/null | tail -1 | tr -d '"')
    case "$DOMAIN" in
        *'${DOMAIN_NAME}'*)
            [ -n "$APEX" ] || fail "WORKSPACE_DOMAIN references DOMAIN_NAME, which is not set in .env"
            DOMAIN=${DOMAIN//'${DOMAIN_NAME}'/$APEX}
            ;;
    esac
    BASE_URL="https://$DOMAIN"
fi
# Strip trailing slash.
BASE_URL=${BASE_URL%/}

DISCOVERY_PATH="/wenisch-tech/keystone-oidc/.well-known/openid-configuration"
JWKS_PATH="/wenisch-tech/keystone-oidc/oauth/jwks"
AUTHORIZE_PATH="/wenisch-tech/keystone-oidc/oauth/authorize"

command -v curl >/dev/null 2>&1 || fail "curl not found"
command -v python3 >/dev/null 2>&1 || fail "python3 not found"

echo "keystone-check: validating $BASE_URL"

# --- 1. Discovery reachable and valid JSON -------------------------------------
DISCOVERY=$(curl -sk --max-time 15 "$BASE_URL$DISCOVERY_PATH")
[ -n "$DISCOVERY" ] || fail "discovery document empty"
echo "$DISCOVERY" | python3 -c 'import json,sys; json.load(sys.stdin)' \
    || fail "discovery document is not valid JSON"

# --- 2. Endpoint URLs are public HTTPS on the expected host --------------------
# The document is passed via an environment variable, not stdin: the heredoc
# below already occupies stdin.
EXPECTED_HOST=$(printf '%s' "$BASE_URL" | sed -E 's|^https?://||')
KEYSTONE_DOC="$DISCOVERY" python3 - "$EXPECTED_HOST" <<'PY' || fail "endpoint URL validation failed"
import json, os, sys
doc = json.loads(os.environ["KEYSTONE_DOC"])
expected = sys.argv[1]
errors = []
for field in ("issuer", "authorization_endpoint", "token_endpoint",
              "userinfo_endpoint", "jwks_uri"):
    value = doc.get(field, "")
    if not value.startswith("https://" + expected + "/"):
        errors.append(f"{field}={value!r} not on https://{expected}/")
    for bad in ("localhost", "127.0.0.1", "192.168.", "http://"):
        if bad in value:
            errors.append(f"{field}={value!r} contains {bad!r}")
if "openid" not in doc.get("scopes_supported", []):
    errors.append("openid scope missing")
if "RS256" not in doc.get("id_token_signing_alg_values_supported", []):
    errors.append("RS256 signing not advertised")
if "code" not in doc.get("response_types_supported", []):
    errors.append("authorization code flow not advertised")
if errors:
    print("\n".join(errors), file=sys.stderr)
    sys.exit(1)
PY
echo "ok: discovery endpoints all public HTTPS, RS256 + code flow advertised"

# --- 3. JWKS reachable with an RSA/RS256 key -----------------------------------
JWKS=$(curl -sk --max-time 15 "$BASE_URL$JWKS_PATH")
KEYSTONE_JWKS="$JWKS" python3 - <<'PY' || fail "JWKS validation failed"
import json, os, sys
doc = json.loads(os.environ["KEYSTONE_JWKS"])
keys = doc.get("keys", [])
rsa = [k for k in keys if k.get("kty") == "RSA" and k.get("alg") == "RS256"
       and k.get("use") == "sig" and k.get("kid") and k.get("n") and k.get("e")]
if not rsa:
    print("no usable RSA/RS256 signing key in JWKS", file=sys.stderr)
    sys.exit(1)
PY
echo "ok: JWKS reachable with usable RSA/RS256 key"

# --- 4. Authorization flow basics ----------------------------------------------
# Unauthenticated request must redirect to the WordPress login. This check
# requires a valid CLIENT_ID and its registered REDIRECT_URI (both public,
# not secrets) to trigger the redirect rather than a 400. If either is not
# provided, skip this one check.
if [ -n "$CLIENT_ID" ] && [ -n "$REDIRECT_URI" ]; then
    ENCODED_REDIRECT=$(python3 -c 'import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1], safe=""))' "$REDIRECT_URI")
    REDIRECT=$(curl -sk -o /dev/null -w '%{redirect_url}' --max-time 15 \
        "$BASE_URL$AUTHORIZE_PATH?response_type=code&client_id=$CLIENT_ID&redirect_uri=$ENCODED_REDIRECT&scope=openid&state=probe")
    case "$REDIRECT" in
        */wp-login.php*) echo "ok: unauthenticated authorization redirects to wp-login" ;;
        *) fail "unauthenticated authorization did not redirect to wp-login (got: $REDIRECT)" ;;
    esac
else
    echo "skip: unauthenticated-redirect check (provide CLIENT_ID and REDIRECT_URI to run it)"
fi

# Invalid client must be rejected without redirect.
CODE=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 15 \
    "$BASE_URL$AUTHORIZE_PATH?response_type=code&client_id=definitely_not_a_client&redirect_uri=https%3A%2F%2Fexample.invalid%2Fcb&scope=openid&state=probe")
[ "$CODE" = "400" ] || fail "invalid client_id returned HTTP $CODE (expected 400)"
echo "ok: invalid client_id rejected with 400"

echo "keystone-check: ALL CHECKS PASSED for $BASE_URL"