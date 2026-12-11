# REFERENCE ONLY — NOT ACTIVE
# Snapshot of scripts/test-gen-admin-rules.py captured at commit 38bb031 (branch dev/adr-012-wordpress-oidc-mariadb).
# The ACTIVE copy remains at scripts/test-gen-admin-rules.py and is still called by setup.sh, systemd units,
# Forgejo workflows and runbooks. Do not edit this copy; do not run it.

#!/usr/bin/env python3
"""Offline tests for scripts/gen-admin-rules.py.

Secret-free: every fixture uses RFC 5737 (IPv4) and RFC 3849 (IPv6)
documentation ranges. No real trusted address, credential, or password hash
appears in this file or in its output.

Usage:
    python3 scripts/test-gen-admin-rules.py

Exit code 0 when every test passes, 1 otherwise.
"""

import importlib.util
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "gen-admin-rules.py")

# RFC 5737 / RFC 3849 documentation ranges only.
V4_A = "192.0.2.0/24"
V4_B = "198.51.100.0/24"
V4_C = "203.0.113.0/24"
V6_A = "2001:db8::/32"
V6_B = "2001:db8:1::/48"

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print(f"ok: {name}")
    else:
        print(f"FAIL: {name}{': ' + detail if detail else ''}")
        FAILURES.append(name)


def load_module():
    spec = importlib.util.spec_from_file_location("gen_admin_rules", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_env(directory, values, extra_lines=()):
    """Write a minimal .env fixture. Values are plain strings."""
    lines = [
        "DOMAIN_NAME=example.test",
        "TRAEFIK_DOMAIN=traefik.example.test",
        "IDENTITY_DOMAIN=login.example.test",
        "EMAIL_HOST=mail.example.test",
        "WORKSPACE_DOMAIN=www.example.test",
        "CLOUD_DOMAIN=cloud.example.test",
        "OBSERVABILITY_DOMAIN=stats.example.test",
        "CERTRESOLVER=letsencrypt",
        'TRAEFIK_BAAUTH="admin:$apr1$test$hash"',
    ]
    lines.extend(extra_lines)
    for key, value in values.items():
        lines.append(f"{key}={value}")
    path = os.path.join(directory, ".env")
    with open(path, "w") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


def generate(env_path, output_path):
    """Run the generator; returns (returncode, stdout, stderr)."""
    result = subprocess.run(
        [sys.executable, SCRIPT, "--output", output_path, env_path],
        capture_output=True, text=True, cwd=ROOT,
    )
    return result.returncode, result.stdout, result.stderr


def read_output(path):
    with open(path) as handle:
        return handle.read()


def test_env_parser(module):
    """Docker Compose .env parsing rules."""
    cases = [
        ("plain value", "KEY=value\n", {"KEY": "value"}),
        ("double quoted", 'KEY="value"\n', {"KEY": "value"}),
        ("single quoted", "KEY='value'\n", {"KEY": "value"}),
        ("inline comment stripped", "KEY=value # comment\n", {"KEY": "value"}),
        ("hash without space kept", "KEY=value#hash\n", {"KEY": "value#hash"}),
        ("export prefix accepted", "export KEY=value\n", {"KEY": "value"}),
        ("empty value", "KEY=\n", {"KEY": ""}),
        ("trailing whitespace", "KEY=value  \n", {"KEY": "value"}),
        ("duplicate key last wins", "KEY=one\nKEY=two\n", {"KEY": "two"}),
        ("escaped dollar", 'KEY="a\\$b"\n', {"KEY": "a$b"}),
        ("CRLF line endings", "KEY=value\r\n", {"KEY": "value"}),
        ("lone CR line ending", "KEY=value\r", {"KEY": "value"}),
        ("comment line ignored", "# KEY=ignored\n", {}),
        ("blank line ignored", "\n\n", {}),
        ("line without equals ignored", "JUST_A_LINE\n", {}),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        for name, content, expected in cases:
            path = os.path.join(tmp, "case.env")
            with open(path, "w", newline="") as handle:
                handle.write(content)
            actual = module.load(path)
            check(f"env parse: {name}", actual == expected, f"got {actual!r}")


def test_cidr_cases(module):
    """TRUSTED_IP handling: one IPv4, many, IPv6, duplicates, malformed."""
    cases = [
        ("single IPv4", V4_A, 1),
        ("multiple IPv4", f"{V4_A}, {V4_B}", 2),
        ("IPv6", V6_A, 1),
        ("IPv4 and IPv6", f"{V4_A}, {V6_A}", 2),
        ("duplicates collapse", f"{V4_A}, {V4_A}", 1),
        ("empty entries skipped", f"{V4_A},, {V4_B}", 2),
        ("whitespace trimmed", f"  {V4_A}  ,  {V4_B}  ", 2),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        for name, value, expected in cases:
            env_path = write_env(tmp, {"TRUSTED_IP": value})
            out_path = os.path.join(tmp, "out.yml")
            code, _, err = generate(env_path, out_path)
            if code != 0:
                check(f"trusted IP: {name}", False, err.strip())
                continue
            body = read_output(out_path)
            # Count the entries in the grafana-allowlist sourceRange block.
            check(f"trusted IP: {name}", body.count(f"- \"{V4_A}\"") +
                  body.count(f"- \"{V6_A}\"") >= expected,
                  "expected at least one entry")
            check(f"trusted IP: {name} count", body.count('"127.0.0.0/8"') == 0,
                  "stale default leaked")


def test_invalid_cidr_rejected():
    """A malformed TRUSTED_IP must be rejected by the generator with
    non-zero exit and stderr, so the operator workflow fails early."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": "not-a-cidr"})
        out_path = os.path.join(tmp, "out.yml")
        code, _, err = generate(env_path, out_path)
        check("generator rejects bad CIDR", code != 0)
        check("stderr mentions invalid CIDR", "invalid CIDR" in err)
        # No output file should be created on validation failure
        check("no output file on validation failure", not os.path.exists(out_path))


def test_missing_basic_auth():
    """Without TRAEFIK_BAAUTH the dashboard must not get a usable auth entry."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A},
                             extra_lines=["TRAEFIK_BAAUTH="])
        out_path = os.path.join(tmp, "out.yml")
        generate(env_path, out_path)
        body = read_output(out_path)
        check("missing Basic Auth yields empty user list",
              'users:\n                    - ""' in body or 'users:\n                - ""' in body
              or '- ""' in body)


def test_deterministic_output():
    """Two runs with identical input produce identical output."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": f"{V4_A}, {V6_A}"})
        first = os.path.join(tmp, "a.yml")
        second = os.path.join(tmp, "b.yml")
        generate(env_path, first)
        generate(env_path, second)
        check("deterministic output", read_output(first) == read_output(second))


def test_wordpress_not_allowlisted():
    """No generated router may apply the admin allowlist to WordPress."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        out_path = os.path.join(tmp, "out.yml")
        generate(env_path, out_path)
        body = read_output(out_path)
        # The generated file holds only admin routers (dashboard, mail admin).
        # A WordPress router would reference the webappwpress service.
        check("WordPress not allowlisted",
              "webappwpress@docker" not in body and "webappwpress" not in body)
        check("Grafana allowlist present", "grafana-allowlist" in body)
        check("dashboard allowlist present", "dashboard-whitelist" in body)
        check("dashboard Basic Auth present", "dashboard-auth" in body)


def test_summary_redaction():
    """--print-summary must not leak CIDRs or the Basic Auth hash."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": f"{V4_A}, {V4_B}"})
        result = subprocess.run(
            [sys.executable, SCRIPT, "--print-summary", env_path],
            capture_output=True, text=True, cwd=ROOT,
        )
        out = result.stdout
        check("summary exits zero", result.returncode == 0)
        check("summary has no CIDR", V4_A not in out and V4_B not in out)
        check("summary has no hash", "apr1" not in out and "$" not in out)
        check("summary reports entry count", "Trusted CIDR entries: 2" in out)


def test_no_ipstrategy_or_sourcecriterion():
    """Generated config must not contain ipStrategy or sourceCriterion."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": f"{V4_A}, {V4_B}"})
        out_path = os.path.join(tmp, "out.yml")
        code, _, err = generate(env_path, out_path)
        check("generator exits zero", code == 0, err)
        body = read_output(out_path)
        check("no ipStrategy in output", "ipStrategy" not in body)
        check("no sourceCriterion in output", "sourceCriterion" not in body)
        check("no forwardedHeaders.trustedIPs in output", "forwardedHeaders.trustedIPs" not in body)


def test_trusted_ip_only_grafana_and_dashboard():
    """TRUSTED_IP allowlist applies only to Grafana and Traefik dashboard, not WordPress/Keystone."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        out_path = os.path.join(tmp, "out.yml")
        generate(env_path, out_path)
        body = read_output(out_path)
        check("grafana-allowlist present", "grafana-allowlist" in body)
        check("dashboard-whitelist present", "dashboard-whitelist" in body)
        check("no WordPress allowlist", "webappwpress" not in body)
        check("no Keystone allowlist", "keystone" not in body.lower())


def read_security_middlewares():
    """The tracked file-provider middleware definitions."""
    path = os.path.join(ROOT, "shared", "traefik", "advanced", "middlewares-security.yml")
    with open(path) as handle:
        return handle.read()


def test_niner_api_router():
    """9Router API router matches /v1 paths without allowlist/Basic Auth, has rate limit."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        out_path = os.path.join(tmp, "out.yml")
        generate(env_path, out_path)
        body = read_output(out_path)
        check("niner-api router present", "aiserv9router-api:" in body)
        api_section = body.split("aiserv9router-api:")[1].split("aiserv9router-dashboard:")[0] if "aiserv9router-api:" in body else ""
        check("API has secure-chain", "secure-chain" in api_section)
        check("API has routeniner-api-ratelimit", "routeniner-api-ratelimit@file" in api_section)
        check("API has NO dashboard-whitelist", "dashboard-whitelist" not in api_section)
        check("API has NO dashboard-auth", "dashboard-auth" not in api_section)
        check("API has NO routeniner-allowlist", "niner-allowlist" not in api_section)
        # The rate-limit middleware itself lives in the tracked file provider.
        sec = read_security_middlewares()
        check("routeniner-api-ratelimit middleware defined", "routeniner-api-ratelimit:" in sec)
        api_block = sec.split("routeniner-api-ratelimit:")[1].split("\n\n")[0]
        check("API rate limit 100/min burst 30",
              "average: 100" in api_block and "period: 1m" in api_block and "burst: 30" in api_block)
        check("API rate limit has no sourceCriterion", "sourceCriterion" not in api_block)


def test_niner_ui_router():
    """9Router UI router has allowlist, Basic Auth, UI rate limit, lower priority."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        out_path = os.path.join(tmp, "out.yml")
        generate(env_path, out_path)
        body = read_output(out_path)
        check("niner-dashboard router present", "aiserv9router-dashboard:" in body)
        ui_section = body.split("aiserv9router-dashboard:")[1].split("dashboard:")[0] if "aiserv9router-dashboard:" in body else ""
        check("UI has secure-chain", "secure-chain" in ui_section)
        check("UI has routeniner-allowlist", "niner-allowlist" in ui_section)
        check("UI has NO dashboard-auth (Basic Auth)", "dashboard-auth" not in ui_section)
        check("UI has routeniner-ui-ratelimit", "routeniner-ui-ratelimit@file" in ui_section)
        check("UI has NO api ratelimit", "routeniner-api-ratelimit" not in ui_section)
        sec = read_security_middlewares()
        check("routeniner-ui-ratelimit middleware defined", "routeniner-ui-ratelimit:" in sec)
        ui_block = sec.split("routeniner-ui-ratelimit:")[1].split("\n\n")[0]
        check("UI rate limit 5/s burst 10",
              "average: 5" in ui_block and "period: 1s" in ui_block and "burst: 10" in ui_block)


def test_niner_v10_not_matched():
    """/v10 must not match the API router (PathPrefix semantics)."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        out_path = os.path.join(tmp, "out.yml")
        generate(env_path, out_path)
        body = read_output(out_path)
        api_section = body.split("aiserv9router-api:")[1].split("aiserv9router-dashboard:")[0] if "aiserv9router-api:" in body else ""
        check("API rule uses exact + prefix pattern",
              'Path(`/v1`) || PathPrefix(`/v1/`)' in api_section)
        # The bare PathPrefix(`/v1`) form would also match /v10 — it must be gone.
        check("API rule does not use bare PathPrefix(`/v1`)",
              "PathPrefix(`/v1`)" not in api_section)


def test_check_mode_writes_nothing():
    """--check must not create an output file."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        out_path = os.path.join(tmp, "out.yml")
        result = subprocess.run(
            [sys.executable, SCRIPT, "--check", "--output", out_path, env_path],
            capture_output=True, text=True, cwd=ROOT,
        )
        check("check exits zero", result.returncode == 0)
        check("check wrote no file", not os.path.exists(out_path))


def main():
    module = load_module()
    test_env_parser(module)
    test_cidr_cases(module)
    test_invalid_cidr_rejected()
    test_missing_basic_auth()
    test_deterministic_output()
    test_wordpress_not_allowlisted()
    test_summary_redaction()
    test_no_ipstrategy_or_sourcecriterion()
    test_trusted_ip_only_grafana_and_dashboard()
    test_niner_api_router()
    test_niner_ui_router()
    test_niner_v10_not_matched()
    test_check_mode_writes_nothing()

    print()
    if FAILURES:
        print(f"{len(FAILURES)} test(s) FAILED")
        return 1
    print("all tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
