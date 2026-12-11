#!/usr/bin/env python3
"""
Keystone OIDC readiness checks — Python parity candidate (dry-run).

Mirrors scripts/keystone-check.sh as a Python implementation. The shell
script remains the authoritative implementation until parity is confirmed.

Read-only checks against the running WordPress + Keystone OIDC instance:
  1. discovery document reachable and valid JSON
  2. all endpoint URLs are public HTTPS on the expected hostname
  3. JWKS reachable with an RSA/RS256 key
  4. authorization flow basics (invalid client rejection, optional
     unauthenticated redirect)

Reports PASS / FAIL / NOT RUN per check. Never prints secrets, tokens,
client secrets, or authorization headers.

Usage:
    python3 scripts/keystone-check.py [BASE_URL] [CLIENT_ID] [REDIRECT_URI]
"""

import json
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent.parent
DISCOVERY_PATH = "/wenisch-tech/keystone-oidc/.well-known/openid-configuration"
JWKS_PATH = "/wenisch-tech/keystone-oidc/oauth/jwks"
AUTHORIZE_PATH = "/wenisch-tech/keystone-oidc/oauth/authorize"

# Unverified TLS context: the staging host uses a self-signed certificate.
# This mirrors the shell script's `curl -k`. No secret is transmitted.
TLS_CTX = ssl.create_default_context()
TLS_CTX.check_hostname = False
TLS_CTX.verify_mode = ssl.CERT_NONE

RESULTS = []


def record(status: str, name: str, detail: str = ""):
    RESULTS.append((status, name, detail))
    marker = {"PASS": "ok", "FAIL": "FAIL", "NOT RUN": "skip"}[status]
    suffix = f": {detail}" if detail else ""
    print(f"{marker}: {name}{suffix}")


def fetch(url: str, timeout: int = 15) -> tuple:
    """Fetch a URL. Returns (status_code, body_text, final_url)."""
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=TLS_CTX) as response:
            return response.status, response.read().decode(errors="replace"), response.url
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace"), url
    except Exception as exc:  # network, DNS, TLS
        return 0, str(exc), url


def resolve_base_url(argv: list) -> str:
    """Resolve the public base URL from argv or .env."""
    if len(argv) > 0 and argv[0]:
        return argv[0].rstrip("/")
    env_path = ROOT / ".env"
    env = {}
    if env_path.exists():
        for line in env_path.read_text().split("\n"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            env[key.strip()] = val.strip().strip('"')
    domain = env.get("WORKSPACE_DOMAIN", "")
    if not domain:
        print("keystone-check: FAIL: no BASE_URL argument and WORKSPACE_DOMAIN not found in .env")
        sys.exit(1)
    apex = env.get("DOMAIN_NAME", "")
    if "${DOMAIN_NAME}" in domain:
        if not apex:
            print("keystone-check: FAIL: WORKSPACE_DOMAIN references DOMAIN_NAME, which is not set")
            sys.exit(1)
        domain = domain.replace("${DOMAIN_NAME}", apex)
    return f"https://{domain}"


def check_discovery(base_url: str) -> dict:
    status, body, _ = fetch(base_url + DISCOVERY_PATH)
    if status != 200 or not body.strip():
        record("FAIL", "discovery document reachable", f"HTTP {status}")
        return {}
    try:
        doc = json.loads(body)
    except json.JSONDecodeError:
        record("FAIL", "discovery document is valid JSON")
        return {}
    record("PASS", "discovery document reachable and valid JSON")
    return doc


def check_endpoints(doc: dict, base_url: str):
    if not doc:
        record("NOT RUN", "endpoint URL validation", "no discovery document")
        return
    expected = base_url.split("://", 1)[-1]
    errors = []
    for field in ("issuer", "authorization_endpoint", "token_endpoint",
                  "userinfo_endpoint", "jwks_uri"):
        value = doc.get(field, "")
        if not value.startswith(f"https://{expected}/"):
            errors.append(f"{field} is not on https://{expected}/")
        for bad in ("localhost", "127.0.0.1", "192.168.", "http://"):
            if bad in value:
                errors.append(f"{field} contains {bad}")
    if "openid" not in doc.get("scopes_supported", []):
        errors.append("openid scope missing")
    if "RS256" not in doc.get("id_token_signing_alg_values_supported", []):
        errors.append("RS256 signing not advertised")
    if "code" not in doc.get("response_types_supported", []):
        errors.append("authorization code flow not advertised")
    if errors:
        record("FAIL", "endpoint URL validation", "; ".join(errors))
    else:
        record("PASS", "discovery endpoints all public HTTPS, RS256 + code flow advertised")


def check_jwks(base_url: str):
    status, body, _ = fetch(base_url + JWKS_PATH)
    if status != 200 or not body.strip():
        record("FAIL", "JWKS reachable with usable RSA/RS256 key", f"HTTP {status}")
        return
    try:
        doc = json.loads(body)
    except json.JSONDecodeError:
        record("FAIL", "JWKS reachable with usable RSA/RS256 key", "not valid JSON")
        return
    keys = doc.get("keys", [])
    rsa = [k for k in keys
           if k.get("kty") == "RSA" and k.get("alg") == "RS256"
           and k.get("use") == "sig" and k.get("kid") and k.get("n") and k.get("e")]
    if not rsa:
        record("FAIL", "JWKS reachable with usable RSA/RS256 key", "no usable signing key")
    else:
        record("PASS", "JWKS reachable with usable RSA/RS256 key")


def check_invalid_client(base_url: str):
    query = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": "definitely_not_a_client",
        "redirect_uri": "https://example.invalid/cb",
        "scope": "openid",
        "state": "probe",
    })
    status, _, _ = fetch(f"{base_url}{AUTHORIZE_PATH}?{query}")
    if status == 400:
        record("PASS", "invalid client_id rejected with 400")
    else:
        record("FAIL", "invalid client_id rejected with 400", f"HTTP {status}")


def check_unauthenticated_redirect(base_url: str, client_id: str, redirect_uri: str):
    if not client_id or not redirect_uri:
        record("NOT RUN", "unauthenticated authorization redirects to wp-login",
               "provide CLIENT_ID and REDIRECT_URI to run it")
        return
    query = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": "openid",
        "state": "probe",
    })
    request = urllib.request.Request(f"{base_url}{AUTHORIZE_PATH}?{query}", method="GET")

    # Do not follow redirects: the Location header is the evidence.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=TLS_CTX))
    try:
        with opener.open(request, timeout=15) as response:
            status, location = response.status, response.headers.get("Location", "")
    except urllib.error.HTTPError as exc:
        status, location = exc.code, exc.headers.get("Location", "") if exc.headers else ""
    except Exception as exc:
        record("FAIL", "unauthenticated authorization redirects to wp-login", str(exc))
        return
    if status in (301, 302, 303, 307, 308) and "/wp-login.php" in location:
        record("PASS", "unauthenticated authorization redirects to wp-login")
    else:
        record("FAIL", "unauthenticated authorization redirects to wp-login",
               f"HTTP {status}")


def main() -> int:
    argv = sys.argv[1:]
    base_url = resolve_base_url(argv)
    client_id = argv[1] if len(argv) > 1 else ""
    redirect_uri = argv[2] if len(argv) > 2 else ""

    print(f"keystone-check: validating {base_url}")

    doc = check_discovery(base_url)
    check_endpoints(doc, base_url)
    check_jwks(base_url)
    check_invalid_client(base_url)
    check_unauthenticated_redirect(base_url, client_id, redirect_uri)

    failed = [r for r in RESULTS if r[0] == "FAIL"]
    print()
    if failed:
        print(f"keystone-check: {len(failed)} check(s) FAILED")
        return 1
    skipped = [r for r in RESULTS if r[0] == "NOT RUN"]
    print(f"keystone-check: all executable checks PASSED for {base_url}"
          + (f" ({len(skipped)} skipped)" if skipped else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
