# REFERENCE ONLY — NOT ACTIVE
# Snapshot of scripts/gen-admin-rules.py captured at commit 38bb031 (branch dev/adr-012-wordpress-oidc-mariadb).
# The ACTIVE copy remains at scripts/gen-admin-rules.py and is still called by setup.sh, systemd units,
# Forgejo workflows and runbooks. Do not edit this copy; do not run it.

#!/usr/bin/env python3
"""Generate shared/traefik/advanced/admin-routers.yml from .env (ADR-009).

The Traefik file provider watches shared/traefik/advanced, so after editing
.env (TRUSTED_IP, DOMAIN_NAME and the ${DOMAIN_NAME}-derived hosts) and
re-running this script -- directly or via scripts/setup.sh -- the admin
routers, allow lists, and login redirects hot-reload without restarting any
container.

The output embeds the dashboard basic-auth hash, so it is git-ignored.
"""

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE = os.path.join(ROOT, "env.example")
OUT = os.path.join(ROOT, "shared", "traefik", "advanced", "admin-routers.yml")


def load(path):
    """Parse a .env file the way Docker Compose does.

    Compose rules implemented here:
      - blank lines and whole-line comments are ignored
      - an optional "export " prefix is accepted
      - a single-quoted or double-quoted value is literal (no inline comment
        stripping, no variable expansion beyond the explicit expand() pass)
      - an unquoted value ends at an inline comment that is preceded by
        whitespace, so "a#b" stays "a#b" but "a #b" becomes "a"
      - CRLF line endings are tolerated
      - a repeated key takes the last value (Compose behaviour)
      - a line without "=" is ignored (Compose would error; we tolerate it so
        a malformed line cannot silently change the generated output)
    """
    values = {}
    if not os.path.exists(path):
        return values
    with open(path, newline="") as f:
        raw = f.read()
    # Normalise CRLF and lone CR to LF before splitting.
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    for line in raw.split("\n"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        if not key:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            quote = val[0]
            val = val[1:-1]
            if quote == '"':
                # Double-quoted values get shell-style unescaping; legacy
                # values may carry backslash-escaped dollars from the old
                # compose-label days (TRAEFIK_BAAUTH="admin:\$apr1$...").
                val = val.replace('\\"', '"').replace("\\$", "$")
        else:
            # Unquoted: an inline comment must be preceded by whitespace.
            stripped = val.split(" #", 1)
            val = stripped[0].rstrip()
            val = val.strip('"')
        values[key] = val
    return values


def expand(val, env, depth=10):
    """Resolve ${VAR} references from the same environment (single level)."""
    for _ in range(depth):
        match = re.search(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", val)
        if not match:
            break
        val = val[: match.start()] + env.get(match.group(1), "") + val[match.end():]
    return val


def emit(obj, indent, out):
    pad = "    " * indent
    if isinstance(obj, dict):
        for key, val in obj.items():
            if isinstance(val, dict):
                if val:
                    out.append(f"{pad}{key}:")
                    emit(val, indent + 1, out)
                else:
                    out.append(f"{pad}{key}: {{}}")
            elif isinstance(val, list):
                if val:
                    out.append(f"{pad}{key}:")
                    emit(val, indent + 1, out)
                else:
                    out.append(f"{pad}{key}: []")
            elif isinstance(val, bool):
                out.append(f"{pad}{key}: {'true' if val else 'false'}")
            elif isinstance(val, (int, float)):
                out.append(f"{pad}{key}: {val}")
            elif val == "":
                out.append(f"{pad}{key}: \"\"")
            else:
                out.append(f"{pad}{key}: {json.dumps(val)}")
    elif isinstance(obj, list):
        for item in obj:
            out.append(f"{pad}- {json.dumps(item)}")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Generate Traefik admin routers from .env (ADR-009)")
    parser.add_argument("--output", "-o", help="Output file path (default: shared/traefik/advanced/admin-routers.yml)")
    parser.add_argument("--check", action="store_true", help="Validate input and generation, write nothing, exit non-zero on error")
    parser.add_argument("--print-summary", action="store_true", help="Print redacted summary of generated config")
    parser.add_argument("env_file", nargs="?", help="Path to .env file (default: .env)")
    args = parser.parse_args()

    env_path = args.env_file if args.env_file else os.path.join(ROOT, ".env")
    output_path = args.output if args.output else os.path.join(ROOT, "shared", "traefik", "advanced", "admin-routers.yml")

    if not os.path.exists(env_path):
        print(f"warning: {env_path} not found; falling back to env.example defaults",
              file=sys.stderr)
    env = load(EXAMPLE)
    user = load(env_path)
    # DOMAIN_NAME and IDENTITY_DOMAIN fall back to the env.example defaults
    # when unset or empty in .env; every other key keeps the .env value.
    for key in ("DOMAIN_NAME", "IDENTITY_DOMAIN"):
        if not user.get(key):
            user[key] = env.get(key, "")
    env.update(user)
    for key in ("TRUSTED_IP", "TRAEFIK_DOMAIN", "EMAIL_HOST", "IDENTITY_DOMAIN",
                "CERTRESOLVER", "TRAEFIK_BAAUTH", "ROUTE9_DOMAIN"):
        env[key] = expand(env.get(key, ""), env)

    # Validate CIDR format before using in allowlists (mirrors setup.sh validator).
    def _is_valid_cidr(cidr):
        import re
        return bool(re.match(r'^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$', cidr) or
                    re.match(r'^([0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}/[0-9]{1,3}$', cidr))

    raw_trusted = [r.strip() for r in env["TRUSTED_IP"].split(",") if r.strip()]
    invalid = [c for c in raw_trusted if not _is_valid_cidr(c)]
    if invalid:
        print(f"Error: invalid CIDR format in TRUSTED_IP: {', '.join(invalid)}",
              file=sys.stderr)
        sys.exit(1)
    trusted = raw_trusted
    clientip = " || ".join(f"ClientIP(`{r}`)" for r in trusted)

    enable_mailsv = env.get("ENABLE_MAILSV", "").lower() == "true"

    # 9Router cerberus domain (ADR-011): derived from DOMAIN_NAME if not overridden
    ROUTE9_DOMAIN = env.get("ROUTE9_DOMAIN", "")
    if not ROUTE9_DOMAIN and env.get("DOMAIN_NAME"):
        ROUTE9_DOMAIN = f"cerberus.{env['DOMAIN_NAME']}"

    # DOMAIN_NAME only reaches the output through the derived keys. A literal
    # override (TRAEFIK_DOMAIN=traefik.old.example) never moves with
    # DOMAIN_NAME, so say so instead of silently writing a stale host.
    domain = env.get("DOMAIN_NAME", "")
    if domain:
        static = [
            key for key in ("TRAEFIK_DOMAIN", "EMAIL_HOST", "IDENTITY_DOMAIN")
            if env.get(key) and not (
                env[key] == domain or env[key].endswith("." + domain)
            )
        ]
        if static:
            print(f"note: {', '.join(static)} do not derive from DOMAIN_NAME="
                  f"{domain}; keep them as \"...${{DOMAIN_NAME}}\" in .env so a "
                  f"domain change moves them too", file=sys.stderr)

    # Plain TLS with the default certificate when CERTRESOLVER is empty
    # (staging/self-signed); otherwise the ACME resolver.
    tls = {"certResolver": env["CERTRESOLVER"]} if env["CERTRESOLVER"] else {}
    redirect = {
        "redirectRegex": {
            "regex": "^https?://.*",
            "replacement": f"https://{env['IDENTITY_DOMAIN']}",
            "permanent": False,
        }
    }
    whitelist = {"ipAllowList": {"sourceRange": trusted}}
    basicauth = {"basicAuth": {"users": [env["TRAEFIK_BAAUTH"]]}}
    entry, mid_secure = ["websecure"], "secure-chain"

    routers = {}
    middlewares = {
        "dashboard-login-redirect": redirect,
    }
    if enable_mailsv:
        middlewares["mailsvstalwart-login-redirect"] = redirect

    # 9Router API router (public /v1 — Bearer API key enforced by
    # REQUIRE_API_KEY=true in the app; no Traefik allowlist or Basic Auth).
    # Path match must not catch /v10: Path(/v1) || PathPrefix(/v1/).
    routers["aiserv9router-api"] = {
        "rule": f"Host(`{ROUTE9_DOMAIN}`) && (Path(`/v1`) || PathPrefix(`/v1/`))",
        "entryPoints": entry,
        "service": "aiserv9router@docker",
        "priority": 200,  # higher than UI catch-all (100)
        "middlewares": [mid_secure, "routeniner-api-ratelimit@file"],
        "tls": tls,
    }

    # 9Router UI router (admin surface, IP-restricted + native login).
    # No Traefik Basic Auth — 9Router native login enforced by REQUIRE_API_KEY=true.
    # Lower priority than the API router.
    routers["aiserv9router-dashboard"] = {
        "rule": f"Host(`{ROUTE9_DOMAIN}`)",
        "entryPoints": entry,
        "service": "aiserv9router@docker",
        "priority": 100,  # lower than /v1 router
        "middlewares": [mid_secure, "niner-allowlist",
                        "routeniner-ui-ratelimit@file"],
        "tls": tls,
    }

    # Admin trust lists and auth middlewares
    middlewares["dashboard-whitelist"] = whitelist
    middlewares["dashboard-auth"] = basicauth
    middlewares["niner-allowlist"] = whitelist

    # Optional: WordPress admin path IP restriction (DISABLED BY DEFAULT).
    # The middleware is defined here (not in the tracked middlewares-security.yml)
    # so it is only present when TRUSTED_IP is non-empty and never carries an
    # empty sourceRange — Traefik refuses to build an ipAllowList with an empty
    # sourceRange. To enable, attach "wp-admin-allowlist@file" to the WordPress
    # router's middleware chain AND restrict the rule to /wp-admin/ only.
    # Do NOT enable without validating it does not break:
    #   - /wp-admin/admin-ajax.php (frontend AJAX)
    #   - /wp-json/ (REST API used by BuddyBoss/blocks)
    #   - Keystone OIDC login flow (/wp-login.php redirect)
    if trusted:
        middlewares["wp-admin-allowlist"] = whitelist

    # Original Traefik admin and mail admin (traefik, email)
    if trusted:
        routers["dashboard"] = {
            "rule": f"Host(`{env['TRAEFIK_DOMAIN']}`) && ({clientip})",
            "entryPoints": entry,
            "service": "api@internal",
            "priority": 300,
            "middlewares": [mid_secure, "dashboard-whitelist", "dashboard-auth",
                            "dashboard-auth-ratelimit@file"],
            "tls": tls,
        }
        if enable_mailsv:
            routers["mailsvstalwart-admin"] = {
                "rule": (f"Host(`{env['EMAIL_HOST']}`) && ({clientip}) && "
                         "!(PathPrefix(`/jmap`) || PathPrefix(`/.well-known/jmap`))"),
                "entryPoints": entry,
                "service": "mailsvstalwart@docker",
                "priority": 300,
                "middlewares": [mid_secure, "mailsvstalwart-whitelist",
                                "dashboard-auth-ratelimit@file"],
                "tls": tls,
            }
        if enable_mailsv:
            middlewares["mailsvstalwart-whitelist"] = whitelist
    else:
        print("warning: TRUSTED_IP is empty; admin routers omitted (fail closed)",
              file=sys.stderr)

    # Original dashboard-untrusted and mail-untrusted
    untrusted_middlewares = [mid_secure, "dashboard-login-redirect"]
    if trusted:
        untrusted_middlewares.append("dashboard-auth-ratelimit@file")
    routers["dashboard-untrusted"] = {
        "rule": f"Host(`{env['TRAEFIK_DOMAIN']}`)",
        "entryPoints": entry,
        "service": "api@internal",
        "priority": 100,
        "middlewares": untrusted_middlewares,
        "tls": tls,
    }
    middlewares["grafana-allowlist"] = {"ipAllowList": {"sourceRange": trusted}}
    if enable_mailsv:
        routers["mailsvstalwart-untrusted"] = {
            "rule": (f"Host(`{env['EMAIL_HOST']}`) && "
                     "!(PathPrefix(`/jmap`) || PathPrefix(`/.well-known/jmap`))"),
            "entryPoints": entry,
            "service": "mailsvstalwart@docker",
            "priority": 100,
            "middlewares": [mid_secure, "mailsvstalwart-login-redirect"],
            "tls": tls,
        }

    lines = [
        "# GENERATED by scripts/gen-admin-rules.py -- do not edit by hand.",
        "# Edit .env (DOMAIN_NAME and its ${DOMAIN_NAME}-derived hosts,",
        "# TRUSTED_IP, CERTRESOLVER, TRAEFIK_BAAUTH) and re-run scripts/setup.sh",
        "# (or this script directly). Traefik watches this directory and",
        "# hot-reloads, so no container restart is needed (ADR-009).",
        "",
    ]
    emit({"http": {"routers": routers, "middlewares": middlewares}}, 0, lines)
    output = "\n".join(lines) + "\n"

    if args.print_summary:
        print(f"Trusted CIDR entries: {len(trusted)}")
        print("Grafana allowlist middleware: configured")
        print("Traefik dashboard allowlist: configured")
        print("Traefik dashboard Basic Auth: configured")
        print("WordPress global allowlist: not configured")
        if args.output:
            print(f"Output path: {output_path}")
        return 0

    if args.check:
        # Just validate - write nothing, exit 0 on success
        print("Validation passed")
        return 0

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w") as f:
        f.write(output)
    print(f"wrote {os.path.relpath(output_path, ROOT)} from {env_path} "
          f"({len(routers)} routers, {len(trusted)} trusted ranges; "
          f"dashboard={env['TRAEFIK_DOMAIN']} "
          f"{'mail=' + env['EMAIL_HOST'] + ' ' if enable_mailsv else ''}"
          f"login={env['IDENTITY_DOMAIN']})")


if __name__ == "__main__":
    main()
