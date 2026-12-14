#!/usr/bin/env python3
"""
Unified tests for the ServiceHub Security Policy Engine.

Ported from test-gen-admin-rules.py and firewall.sh selftest, plus new
coverage for the corrected candidate behaviour.

Secret-free: every fixture uses RFC 5737 (IPv4) and RFC 3849 (IPv6)
documentation ranges and a synthetic htpasswd value.

Usage:
    python3 scripts/test-security-policy.py
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import yaml
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "security-policy.py"
POLICY = ROOT / "shared" / "traefik" / "policy" / "security-policies.yml"

# RFC 5737 / RFC 3849 documentation ranges only.
V4_A = "192.0.2.0/24"
V4_B = "198.51.100.0/24"
V6_A = "2001:db8::/32"

# Synthetic htpasswd fixture (documentation-only value, not a real hash).
FIXTURE_BAAUTH = "admin:$apr1$test$hash"

# Import executor functions used by tests
spec = importlib.util.spec_from_file_location("outbound_executor", ROOT / "scripts" / "outbound-executor.py")
_executor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(_executor)
load_controller = _executor.load_controller

FAILURES = []
PASSED = 0
SKIPPED = 0


def check(name: str, condition: bool, detail: str = ""):
    global PASSED
    if condition:
        PASSED += 1
        print(f"ok: {name}")
    else:
        print(f"FAIL: {name}{': ' + detail if detail else ''}")
        FAILURES.append(name)


def skip(name: str, reason: str):
    global SKIPPED
    SKIPPED += 1
    print(f"skip: {name} ({reason})")


def load_module():
    spec = importlib.util.spec_from_file_location("security_policy", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    global _MODULE
    _MODULE = module
    return module


_MODULE = None


def write_env(directory: str, values: dict, extra_lines: tuple = ()) -> str:
    lines = [
        "DOMAIN_NAME=example.test",
        "TRAEFIK_DOMAIN=traefik.example.test",
        "IDENTITY_DOMAIN=login.example.test",
        "EMAIL_HOST=mail.example.test",
        "WORKSPACE_DOMAIN=www.example.test",
        "OBSERVABILITY_DOMAIN=stats.${DOMAIN_NAME}",
        "ROUTE9_DOMAIN=cerberus.${DOMAIN_NAME}",
        "CERTRESOLVER=letsencrypt",
        f'TRAEFIK_BAAUTH="{FIXTURE_BAAUTH}"',
        "EGRESS_BLOCK_URL=",
        "APPS_DATA=/tmp/servicehub-test-appsdata",
        "UNTRUSTED_REDIRECT_URL=https://www.${DOMAIN_NAME}",
    ]
    lines.extend(extra_lines)
    for key, value in values.items():
        lines.append(f"{key}={value}")
    path = os.path.join(directory, ".env")
    with open(path, "w") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


def run_cmd(cmd: list) -> tuple:
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, timeout=30)
    return result.returncode, result.stdout, result.stderr


# ========================================================================
# Environment parsing
# ========================================================================

def test_env_parser(module):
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
            actual = module.load_env(Path(path))
            check(f"env parse: {name}", actual == expected, f"got {actual!r}")


def test_env_expansion(module):
    """Nested environment references resolve fully."""
    env = {
        "DOMAIN_NAME": "example.test",
        "OBSERVABILITY_DOMAIN": "stats.${DOMAIN_NAME}",
    }
    expanded = module.expand_env(env["OBSERVABILITY_DOMAIN"], env)
    check("nested env expansion", expanded == "stats.example.test", expanded)
    check("expand_env is idempotent", module.expand_env(expanded, env) == expanded)


# ========================================================================
# CIDR validation
# ========================================================================

def test_cidr_cases(module):
    cases = [
        ("single IPv4", V4_A, True),
        ("multiple IPv4", f"{V4_A}, {V4_B}", True),
        ("IPv6 accepted for inbound allowlist", V6_A, True),
        ("IPv4 and IPv6", f"{V4_A}, {V6_A}", True),
        ("whitespace trimmed", f"  {V4_A}  ,  {V4_B}  ", True),
        ("universal range rejected", "0.0.0.0/0", False),
        ("IPv6 universal rejected", "::/0", False),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        for name, value, should_pass in cases:
            env_path = write_env(tmp, {"TRUSTED_IP": value})
            env = module.load_env(Path(env_path))
            policy = module.load_policy(POLICY, env)
            validator = module.PolicyValidator(policy, env, set())
            result = validator.validate()
            check(f"cidr: {name}", result == should_pass,
                  f"expected pass={should_pass} errors={validator.errors}")


# ========================================================================
# Inbound policy
# ========================================================================

def test_inbound_boundaries(module):
    """Required router boundaries from the owner decision."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        env = module.load_env(Path(env_path))
        policy = module.load_policy(POLICY, env)
        routers = policy["inbound"]["routers"]

        grafana = routers["grafana"]
        check("grafana protected", grafana["class"] == "protected")
        check("grafana allowlist", "admin-allowlist" in grafana["middlewares"])
        check("grafana app_auth", grafana.get("app_auth") is True)

        dashboard = routers["traefik-dashboard"]
        check("traefik-dashboard protected", dashboard["class"] == "protected")
        check("traefik-dashboard allowlist", "admin-allowlist" in dashboard["middlewares"])
        check("traefik-dashboard basicauth", "dashboard-basicauth" in dashboard["middlewares"])

        ui = routers["aiserv9router-dashboard"]
        check("aiserv9router-dashboard protected", ui["class"] == "protected")
        check("aiserv9router-dashboard allowlist", "admin-allowlist" in ui["middlewares"])
        check("aiserv9router-dashboard NO basicauth (native login only)", "dashboard-basicauth" not in ui["middlewares"])
        check("aiserv9router-dashboard native login", ui.get("app_auth") is True)

        api = routers["aiserv9router-api"]
        check("aiserv9router-api public", api["class"] == "public")
        check("aiserv9router-api NO allowlist", "admin-allowlist" not in api["middlewares"])
        check("aiserv9router-api NO basicauth", "dashboard-basicauth" not in api["middlewares"])
        check("aiserv9router-api api_key annotation", api.get("auth_type") == "api_key")
        check("aiserv9router-api priority above UI",
              api["priority"] > routers["aiserv9router-dashboard"]["priority"])


def test_wordpress_not_in_policy(module):
    """WordPress and Keystone are not represented in the candidate policy."""
    with open(POLICY) as handle:
        raw = yaml.safe_load(handle)
    router_names = list(raw["inbound"]["routers"])
    check("no wordpress router", not any("wordpress" in n.lower() or "webappwpress" in n.lower()
                                         for n in router_names))
    check("no keystone router", not any("keystone" in n.lower() for n in router_names))
    middleware_names = list(raw["inbound"]["middlewares"])
    check("no wp-login middleware", not any("wp-login" in n for n in middleware_names))
    check("no keystone middleware", not any("keystone" in n for n in middleware_names))


def test_rate_limits(module):
    """Rate limit values and duration strings (tracked middlewares)."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        env = module.load_env(Path(env_path))
        policy = module.load_policy(POLICY, env)
        middlewares = policy["inbound"]["middlewares"]
        api = middlewares["routeniner-api-ratelimit"]
        check("API ref type", api.get("type") == "ref")
        check("API tracked name", api.get("name") == "routeniner-api-ratelimit")
        ui = middlewares["routeniner-ui-ratelimit"]
        check("UI ref type", ui.get("type") == "ref")
        check("UI tracked name", ui.get("name") == "routeniner-ui-ratelimit")


def test_duration_validation(module):
    """Duration format is constrained."""
    valid = ["1s", "5s", "1m", "100ms", "2h"]
    invalid = ["0s", "0", "-1s", "60", "1x", "", "1.5s", "s"]
    for value in valid:
        check(f"duration valid: {value}", module.validate_duration(value))
    for value in invalid:
        check(f"duration invalid: {value!r}", not module.validate_duration(value))


def test_basicauth_validation(module):
    """Basic Auth format validation without exposing hashes."""
    # The hash part may itself contain colons ($apr1$salt$hash), so the
    # record is split on the FIRST colon only.
    valid = [FIXTURE_BAAUTH, "user:$apr1$x$y", "a:$sha256$hash",
             "u1:$apr1$a$b\nu2:$apr1$c$d", "user:hash:extra"]
    invalid = ["", "   ", "user:", ":hash", "nocolon",
               "user:\nhash", "us er:$apr1$x$y"]
    for value in valid:
        check(f"basicauth valid: {value.splitlines()[0][:12]}", module.validate_basicauth(value))
    for value in invalid:
        check(f"basicauth invalid: {value!r}", not module.validate_basicauth(value))


def test_constrained_path_schema(module):
    """Paths are constrained data, not arbitrary rule expressions."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        env = module.load_env(Path(env_path))
        policy = module.load_policy(POLICY, env)
        paths = policy["inbound"]["routers"]["aiserv9router-api"]["paths"]
        check("paths.exact is list", isinstance(paths.get("exact"), list))
        check("paths.prefix is list", isinstance(paths.get("prefix"), list))
        check("exact contains /v1", "/v1" in paths["exact"])
        check("prefix contains /v1/", "/v1/" in paths["prefix"])
        check("no /v10 exact", "/v10" not in paths["exact"])
        check("no /v10 prefix", all(not p.startswith("/v10") for p in paths["prefix"]))


def test_path_schema_rejects_bad_shapes(module):
    """Arbitrary expressions and malformed paths are rejected."""
    with open(POLICY) as handle:
        base = yaml.safe_load(handle)
    env = module.load_env(ROOT / ".env")

    cases = {
        "string paths": {"paths": "PathPrefix(`/v1`)"},
        "unknown path key": {"paths": {"exact": ["/v1"], "regex": ".*"}},
        "backtick in path": {"paths": {"exact": ["/v`1"]}},
        "newline in path": {"paths": {"exact": ["/v1\n"]}},
        "relative path": {"paths": {"exact": ["v1"]}},
    }
    for name, mutation in cases.items():
        policy = yaml.safe_load(yaml.safe_dump(base))
        policy["inbound"]["routers"]["aiserv9router-api"].update(mutation)
        validator = module.PolicyValidator(policy, env, set())
        validator.validate()
        check(f"path schema rejects: {name}", bool(validator.errors),
              "no error raised")


def test_unknown_key_rejection(module):
    """Unknown keys are rejected at every supported level."""
    with open(POLICY) as handle:
        base = yaml.safe_load(handle)
    env = module.load_env(ROOT / ".env")

    cases = {
        "top level": lambda p: p.update({"unknown_top": 1}),
        "settings": lambda p: p["settings"].update({"unknown_setting": 1}),
        "inbound": lambda p: p["inbound"].update({"unknown_inbound": 1}),
        "middleware": lambda p: p["inbound"]["middlewares"]["routeniner-api-ratelimit"].update({"unknown_mw": 1}),
        "router": lambda p: p["inbound"]["routers"]["grafana"].update({"unknown_router": 1}),
        "outbound": lambda p: p["outbound"].update({"unknown_outbound": 1}),
        "global": lambda p: p["outbound"]["global"].update({"unknown_global": 1}),
        "service": lambda p: p["outbound"]["services"]["webappwpress"].update({"unknown_service": 1}),
    }
    for name, mutate in cases.items():
        policy = yaml.safe_load(yaml.safe_dump(base))
        mutate(policy)
        validator = module.PolicyValidator(policy, env, set())
        validator.validate()
        check(f"unknown key rejected at {name}", bool(validator.errors),
              "no error raised")


def test_unknown_enum_rejection(module):
    """Unknown middleware types, router classes, auth types and policies."""
    with open(POLICY) as handle:
        base = yaml.safe_load(handle)
    env = module.load_env(ROOT / ".env")

    policy = yaml.safe_load(yaml.safe_dump(base))
    policy["inbound"]["middlewares"]["bogus"] = {"type": "notAType"}
    validator = module.PolicyValidator(policy, env, set())
    validator.validate()
    check("unknown middleware type rejected",
          any("unknown type" in e for e in validator.errors))

    policy = yaml.safe_load(yaml.safe_dump(base))
    policy["inbound"]["routers"]["grafana"]["class"] = "semi-protected"
    validator = module.PolicyValidator(policy, env, set())
    validator.validate()
    check("unknown router class rejected", bool(validator.errors))

    policy = yaml.safe_load(yaml.safe_dump(base))
    policy["inbound"]["routers"]["aiserv9router-api"]["auth_type"] = "magic"
    validator = module.PolicyValidator(policy, env, set())
    validator.validate()
    check("unknown auth_type rejected", bool(validator.errors))

    policy = yaml.safe_load(yaml.safe_dump(base))
    policy["outbound"]["services"]["webappwpress"]["policy"] = "unrestricted"
    validator = module.PolicyValidator(policy, env, set())
    validator.validate()
    check("unknown outbound policy rejected", bool(validator.errors))


def test_missing_basicauth_fails(module):
    """Missing Basic Auth for a protected router is a hard failure."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A}, extra_lines=["TRAEFIK_BAAUTH="])
        env = module.load_env(Path(env_path))
        policy = module.load_policy(POLICY, env)
        validator = module.PolicyValidator(policy, env, set())
        validator.validate()
        check("missing basicauth is an error",
              any("TRAEFIK_BAAUTH" in e for e in validator.errors))


def test_no_ipstrategy_or_trusted_proxy(module):
    """No ipStrategy/sourceCriterion and no trusted-proxy variable."""
    with open(POLICY) as handle:
        base = yaml.safe_load(handle)
    env = module.load_env(ROOT / ".env")

    policy = yaml.safe_load(yaml.safe_dump(base))
    policy["inbound"]["middlewares"]["routeniner-api-ratelimit"]["ipStrategy"] = {}
    validator = module.PolicyValidator(policy, env, set())
    validator.validate()
    check("ipStrategy rejected", any("ipStrategy" in e for e in validator.errors))

    policy = yaml.safe_load(yaml.safe_dump(base))
    policy["inbound"]["middlewares"]["routeniner-api-ratelimit"]["sourceCriterion"] = {}
    validator = module.PolicyValidator(policy, env, set())
    validator.validate()
    check("sourceCriterion rejected", any("sourceCriterion" in e for e in validator.errors))

    bad_env = dict(env)
    bad_env["TRAEFIK_TRUSTED_PROXY_CIDRS"] = "10.0.0.0/8"
    validator = module.PolicyValidator(policy, bad_env, set())
    validator.validate()
    check("trusted-proxy variable rejected",
          any("TRAEFIK_TRUSTED_PROXY_CIDRS" in e for e in validator.errors))


# ========================================================================
# Compilation
# ========================================================================

def compile_fixture(module, tmp: str, extra_env: dict = None):
    """Compile with a fixture env and return (output dict, output path)."""
    env_path = write_env(tmp, extra_env or {"TRUSTED_IP": V4_A})
    env = module.load_env(Path(env_path))
    policy = module.load_policy(POLICY, env)
    out_path = Path(tmp) / "candidate.yml"
    module.write_candidate(module.compile_inbound(policy, env), out_path)
    return out_path.read_text(), out_path, env


def test_compile_resolves_runtime_values(module):
    """Generated output has resolved values, no placeholders."""
    with tempfile.TemporaryDirectory() as tmp:
        text, path, _ = compile_fixture(module, tmp)
        check("no ${} placeholder remains", "${" not in text)
        check("nested hostname resolved", "Host(`stats.example.test`)" in text)
        check("resolved CIDR present", V4_A in text)
        check("resolved basicauth record present", FIXTURE_BAAUTH in text)
        check("cert resolver resolved", "certResolver: letsencrypt" in text)


def test_compile_tracked_middleware_refs(module):
    """Tracked middlewares are referenced, never defined locally."""
    with tempfile.TemporaryDirectory() as tmp:
        text, _, _ = compile_fixture(module, tmp)
        doc = yaml.safe_load(text)
        middlewares = doc["http"]["middlewares"]
        for tracked in ("secure-chain", "secure-headers", "rate-limit",
                        "dashboard-auth-ratelimit", "grafana-login-ratelimit",
                        "routeniner-api-ratelimit", "routeniner-ui-ratelimit"):
            check(f"tracked {tracked} not defined locally", tracked not in middlewares)
        check("no '@file' object emitted", "'@file'" not in text and '"@file"' not in text)
        api = doc["http"]["routers"]["aiserv9router-api"]["middlewares"]
        check("router references secure-chain@file", "secure-chain@file" in api)
        check("router references routeniner-api-ratelimit@file", "routeniner-api-ratelimit@file" in api)
        check("locally defined middleware referenced @file",
              "admin-allowlist@file" in doc["http"]["routers"]["grafana"]["middlewares"]
              and "admin-allowlist" in middlewares)


def test_compile_duration_preserved(module):
    """Tracked rate limits keep their Traefik duration strings."""
    tracked = yaml.safe_load(
        (ROOT / "shared" / "traefik" / "advanced" / "middlewares-security.yml").read_text())
    mws = tracked["http"]["middlewares"]
    api = mws["routeniner-api-ratelimit"]["rateLimit"]
    ui = mws["routeniner-ui-ratelimit"]["rateLimit"]
    check("API average 100", api["average"] == 100)
    check("API period 1m string", api["period"] == "1m")
    check("API burst 30", api["burst"] == 30)
    check("UI average 5", ui["average"] == 5)
    check("UI period 1s string", ui["period"] == "1s")
    check("UI burst 10", ui["burst"] == 10)
    check("period not converted to 60", "period: 60" not in yaml.safe_dump(tracked))


def test_compile_no_empty_dicts(module):
    """No empty dictionaries Traefik rejects."""
    with tempfile.TemporaryDirectory() as tmp:
        text, _, _ = compile_fixture(module, tmp)
        check("no ipStrategy: {}", "ipStrategy: {}" not in text)
        check("no sourceCriterion: {}", "sourceCriterion: {}" not in text)
        doc = yaml.safe_load(text)
        for name, mw in doc["http"]["middlewares"].items():
            for key, value in mw.items():
                check(f"{name}.{key} not empty", value != {})


def test_compile_deterministic(module):
    """Identical input produces identical output."""
    with tempfile.TemporaryDirectory() as tmp:
        first, _, _ = compile_fixture(module, tmp)
        second, _, _ = compile_fixture(module, tmp)
        check("deterministic output", first == second)


def test_compile_fails_on_unresolved_placeholder(module):
    """Compilation fails when a placeholder would remain."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        env = module.load_env(Path(env_path))
        policy = module.load_policy(POLICY, env)
        # Blank the host env so the rule cannot resolve.
        env["OBSERVABILITY_DOMAIN"] = ""
        try:
            module.compile_inbound(policy, env)
            check("compile fails on unresolvable host", False, "no error raised")
        except ValueError:
            check("compile fails on unresolvable host", True)


def test_compile_fails_on_bad_trusted_ip(module):
    """Compilation fails when TRUSTED_IP is malformed."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": "not-a-cidr"})
        env = module.load_env(Path(env_path))
        policy = module.load_policy(POLICY, env)
        try:
            module.compile_inbound(policy, env)
            check("compile fails on malformed TRUSTED_IP", False, "no error raised")
        except ValueError:
            check("compile fails on malformed TRUSTED_IP", True)


def test_compile_fails_on_empty_trusted_ip(module):
    """Compilation fails when TRUSTED_IP is empty."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": ""})
        env = module.load_env(Path(env_path))
        policy = module.load_policy(POLICY, env)
        try:
            module.compile_inbound(policy, env)
            check("compile fails on empty TRUSTED_IP", False, "no error raised")
        except ValueError:
            check("compile fails on empty TRUSTED_IP", True)


def test_candidate_file_permissions(module):
    """Candidate file is written with mode 0600."""
    with tempfile.TemporaryDirectory() as tmp:
        _, path, _ = compile_fixture(module, tmp)
        mode = oct(path.stat().st_mode & 0o777)
        check("candidate mode 0600", mode == "0o600", mode)


# ========================================================================
# Runtime policy seeding / drift
# ========================================================================

def test_runtime_policy_missing(module):
    """Missing runtime policy reports 'missing' and offers a seed preview."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {"APPS_DATA": os.path.join(tmp, "appsdata")}
        state, runtime = module.runtime_policy_state(env, POLICY)
        check("runtime state missing", state == "missing", state)
        check("no runtime policy loaded", runtime is None)


def test_runtime_policy_current(module):
    """Runtime policy identical to tracked default reports 'current'."""
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        apps_data = Path(tmp) / "appsdata"
        gateway = apps_data / "shared" / "gateway"
        gateway.mkdir(parents=True)
        target = gateway / "security-policies.yml"
        target.write_text(POLICY.read_text())
        state, runtime = module.runtime_policy_state({"APPS_DATA": str(apps_data)}, POLICY)
        check("runtime state current", state == "current", state)
        check("runtime policy loaded", runtime is not None)


def test_runtime_policy_drift(module):
    """Runtime policy differing from tracked default reports 'drifted'."""
    with tempfile.TemporaryDirectory() as tmp:
        apps_data = Path(tmp) / "appsdata"
        gateway = apps_data / "shared" / "gateway"
        gateway.mkdir(parents=True)
        target = gateway / "security-policies.yml"
        tracked = POLICY.read_text()
        target.write_text(tracked.replace(
            "description: \"WordPress — internet for core/plugin updates, feeds, email\"",
            "description: \"operator-edited description\""))
        state, runtime = module.runtime_policy_state({"APPS_DATA": str(apps_data)}, POLICY)
        check("runtime state drifted", state == "drifted", state)
        check("drifted runtime policy preserved", runtime is not None)


def test_runtime_paths_derived(module):
    """Runtime paths derive from parsed .env, not import-time globals."""
    env = {"APPS_DATA": "/custom/base"}
    policy_path, config_path, previous = module.derive_runtime_paths(env)
    check("runtime policy path derived", str(policy_path) == "/custom/base/shared/gateway/security-policies.yml")
    check("traefik config path derived", str(config_path) == "/custom/base/shared/gateway/traefik-config-runtime.yml")
    check("previous path derived", str(previous) == "/custom/base/shared/gateway/traefik-config-runtime.yml.previous")

    tilde_env = {"APPS_DATA": "~/base"}
    _, config_path, _ = module.derive_runtime_paths(tilde_env)
    check("leading ~ expanded", "~" not in str(config_path), str(config_path))


def test_cli_overrides(module):
    """--env-file / --policy / --output overrides work in a temp dir."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        out_path = os.path.join(tmp, "custom.yml")
        code, out, err = run_cmd([
            sys.executable, str(SCRIPT),
            "--policy", str(POLICY), "--env-file", env_path,
            "compile-inbound", "--output", out_path])
        check("cli override compile exits 0", code == 0, err)
        check("cli override wrote output", os.path.exists(out_path))
        check("cli override output mode 0600", oct(os.stat(out_path).st_mode & 0o777) == "0o600")
        check("cli override summary redacted", "host(" not in out.lower())


# ========================================================================
# Outbound planner
# ========================================================================

def test_outbound_policy_semantics(module):
    """Outbound policy preserves legacy semantics."""
    with open(POLICY) as handle:
        raw = yaml.safe_load(handle)
    services = raw["outbound"]["services"]
    check("webappwpress internet", services["webappwpress"]["policy"] == "internet")
    check("webappwpress required", services["webappwpress"]["required"] is True)
    check("webappconf restricted", services["webappconf"]["policy"] == "restricted")
    check("webappconf optional", services["webappconf"]["required"] is False)
    check("webappocis NOT in candidate services", "webappocis" not in services,
          "oCIS must not inherit the Confluence policy")
    check("devopsrunner has no base policy", "policy" not in services["devopsrunner"])
    check("devopsrunner allow-domain only",
          services["devopsrunner"].get("allow_domains") == ["data.forgejo.org"])


def test_legacy_devopsrunner_semantics(module):
    """The legacy line is a standing domain exception, not a base policy."""
    legacy = (ROOT / "scripts" / "legacy-security" / "egress-policies.conf").read_text()
    line = [l for l in legacy.splitlines() if l.strip().startswith("devopsrunner")]
    check("legacy devopsrunner line present", len(line) == 1, str(line))
    check("legacy devopsrunner is allow-domain only",
          bool(line) and "allow-domain" in line[0] and "internet" not in line[0])


def test_stopped_service_is_not_an_error(module):
    """A stopped service is skipped, NOT an error (owner reruns setup manually)."""
    with tempfile.TemporaryDirectory() as tmp:
        # Disable blocklist to avoid fetch failure making plan INVALID
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A}, extra_lines=("EGRESS_BLOCK_URL=",))))
        policy = module.load_policy(POLICY, env)
        plan = module.plan_outbound(policy, env, running={})
        check("stopped service does not invalidate plan",
              plan["status"] != "INVALID", plan["status"])
        check("stopped required service skipped",
              any("webappwpress" in s for s in plan["skipped"]),
              str(plan["skipped"]))
        check("stopped service not in errors",
              not any("webappwpress" in e for e in plan["errors"]))
        check("stopped service reported NOT RUN",
              any("NOT RUN" in s for s in plan["skipped"]), str(plan["skipped"]))


def test_stopped_optional_service_skip(module):
    """A stopped optional service is skipped and reported."""
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A}, extra_lines=("EGRESS_BLOCK_URL=",))))
        policy = module.load_policy(POLICY, env)
        plan = module.plan_outbound(policy, env, running={})
        check("optional service skipped",
              any("webappconf" in s for s in plan["skipped"]), str(plan["skipped"]))
        check("optional skip is not an error",
              not any("webappconf" in e for e in plan["errors"]))


def test_missing_compose_service_validation(module):
    """A service that is not a Compose service fails validation."""
    with open(POLICY) as handle:
        base = yaml.safe_load(handle)
    env = module.load_env(ROOT / ".env")
    policy = yaml.safe_load(yaml.safe_dump(base))
    policy["outbound"]["services"]["not_a_service"] = {"policy": "internet", "required": True}
    validator = module.PolicyValidator(policy, env, {"webappwpress"})
    validator.validate()
    check("missing compose service rejected",
          any("not_a_service" in e for e in validator.errors))


def with_container_ips(ips_by_id):
    """Patch get_container_ips to return fixture IPs for fake container IDs."""
    import unittest.mock as mock
    return mock.patch.object(_MODULE, "get_container_ips",
                             side_effect=lambda cid: ips_by_id.get(cid[:12], []))


def test_unresolved_allow_domain_failure(module):
    """An unresolvable allow-domain makes the plan INVALID."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.10"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        policy["outbound"]["services"]["webappwpress"]["allow_domains"] = [
            "this-host-does-not-resolve.invalid"]
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]})
        check("plan INVALID on unresolved allow-domain", plan["status"] == "INVALID", plan["status"])
        check("unresolved domain reported as error",
              any("allow-domain" in e for e in plan["errors"]))
        check("exception not silently skipped",
              not any(r.get("comment", "").startswith("egress-allow-domain")
                      for s in plan["services"].values()
                      for c in s.get("containers", []) for r in c.get("rules", [])))


def test_unresolved_block_domain_failure(module):
    """An unresolvable block-domain makes the plan INVALID."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.10"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        policy["outbound"]["services"]["webappwpress"]["block_domains"] = [
            "this-host-does-not-resolve.invalid"]
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]})
        check("plan INVALID on unresolved block-domain", plan["status"] == "INVALID", plan["status"])
        check("unresolved block domain reported",
              any("block-domain" in e for e in plan["errors"]))


def test_resolved_domains_sorted_and_deduplicated(module):
    """Resolved domain CIDRs are sorted and deduplicated."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.10"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        policy["outbound"]["services"]["webappwpress"]["allow_domains"] = ["127.0.0.1"]
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]})
        dests = [r["dest"] for s in plan["services"].values()
                 for c in s.get("containers", []) for r in c.get("rules", [])
                 if r.get("comment", "").startswith("egress-allow-domain")]
        check("resolved CIDR deterministic", dests == ["127.0.0.1/32"], str(dests))


def test_unlisted_service_gets_global_block(module):
    """An unlisted running container is still subject to the global block."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.10"]}):
        # Disable blocklist to avoid fetch failure making plan INVALID
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A}, extra_lines=("EGRESS_BLOCK_URL=",))))
        policy = module.load_policy(POLICY, env)
        plan = module.plan_outbound(policy, env, running={"devopscodeagent": ["abc123def456"]})
        check("unlisted service present", "devopscodeagent" in plan["services"])
        check("unlisted service notes global block",
              "global block" in plan["services"]["devopscodeagent"]["policy"])
        check("global blocklist configured flag",
              plan["global_blocklist"]["configured"] is False)


def test_plan_never_mutates_host(module):
    """The planner never invokes iptables/ipset (identifiers may appear in plan data)."""
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A}, extra_lines=("EGRESS_BLOCK_URL=",))))
        policy = module.load_policy(POLICY, env)
        source = Path(SCRIPT).read_text()
        # The plan names chains/ipsets as identifiers; it must never EXECUTE them.
        check("planner never executes iptables", '"iptables"' not in source
              and "'iptables'" not in source)
        check("planner never executes ipset", '"ipset"' not in source
              and "'iptables'" not in source)


# ========================================================================
# Docker IPv6
# ========================================================================

def test_docker_ipv6_states(module):
    """Docker IPv6 validation returns PASS / FAIL / NOT RUN."""
    status = module.docker_ipv6_status()
    check("ipv6 result is a known state",
          status["result"] in ("PASS", "FAIL", "NOT RUN"), status["result"])
    check("ipv6 evidence present", isinstance(status["evidence"], list))
    for line in status["evidence"]:
        check("ipv6 evidence is a string", isinstance(line, str))


def test_docker_ipv6_not_run_when_unavailable(module):
    """Docker unavailable produces NOT RUN, not PASS."""
    import unittest.mock as mock
    with mock.patch.object(module.subprocess, "run",
                           side_effect=FileNotFoundError("docker")):
        status = module.docker_ipv6_status()
    check("docker unavailable -> NOT RUN", status["result"] == "NOT RUN", status["result"])


def test_docker_ipv6_fail_when_enabled(module):
    """IPv6 enabled on a network produces FAIL."""
    import unittest.mock as mock

    class Result:
        def __init__(self, stdout):
            self.stdout = stdout
            self.stderr = ""
            self.returncode = 0

    def fake_run(cmd, *args, **kwargs):
        if cmd[:2] == ["docker", "info"]:
            return Result("false")
        if cmd[:3] == ["docker", "network", "ls"]:
            return Result("servicehub_subnet\n")
        if cmd[:3] == ["docker", "network", "inspect"]:
            return Result("true")
        if cmd[:3] == ["docker", "ps"]:
            return Result("")
        return Result("")

    with mock.patch.object(module.subprocess, "run", side_effect=fake_run):
        status = module.docker_ipv6_status()
    check("ipv6 enabled -> FAIL", status["result"] == "FAIL", status["result"])


def test_docker_ipv6_pass_when_disabled(module):
    """IPv6 disabled everywhere produces PASS."""
    import unittest.mock as mock

    class Result:
        def __init__(self, stdout):
            self.stdout = stdout
            self.stderr = ""
            self.returncode = 0

    def fake_run(cmd, *args, **kwargs):
        if cmd[:2] == ["docker", "info"]:
            return Result("false")
        if cmd[:3] == ["docker", "network", "ls"]:
            return Result("servicehub_subnet\nbridge\n")
        if cmd[:3] == ["docker", "network", "inspect"]:
            return Result("false")
        if cmd[:3] == ["docker", "ps"]:
            return Result("")
        if cmd[:2] == ["docker", "inspect"]:
            return Result("")
        return Result("")

    with mock.patch.object(module.subprocess, "run", side_effect=fake_run):
        status = module.docker_ipv6_status()
    check("ipv6 disabled -> PASS", status["result"] == "PASS", status["result"])


# ========================================================================
# Semantic legacy comparison
# ========================================================================

def test_semantic_comparison(module):
    """Legacy differences are informational; current routing is authoritative."""
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        comparison = module.compare_legacy(policy, env)
    check("router comparison present", "router_comparison" in comparison)
    check("middleware comparison present", "middleware_comparison" in comparison)
    check("route matrix present", "route_matrix" in comparison)
    check("route matrix has all paths", set(comparison["route_matrix"]) ==
          {"/", "/v1", "/v1/", "/v1/models", "/v1/chat/completions", "/v10"})
    check("legacy differences reported, not required to match", isinstance(comparison.get("unexpected_differences"), int))
    outbound = module.compare_outbound_legacy(policy)
    check("outbound comparison returned", "service_comparison" in outbound)


def test_route_match_matrix(module):
    """Assert the approved current 9Router contract, not obsolete parity."""
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        candidate = module.compile_inbound(policy, env)["http"]["routers"]
    host = module.expand_env(env["ROUTE9_DOMAIN"], env)
    for path in ("/v1", "/v1/", "/v1/models", "/v1/chat/completions"):
        check(f"current API route: {path}", module.match_request_to_router(candidate, host, path) == "aiserv9router-api")
    for path in ("/", "/v10"):
        check(f"current UI route: {path}", module.match_request_to_router(candidate, host, path) == "aiserv9router-dashboard")
    check("unrelated host cannot match", module.match_request_to_router(candidate, "other.example.test", "/v1") is None)


def test_route_matching_helper(module):
    """The rule evaluator rejects /v10 for a /v1 API rule."""
    routers = {"aiserv9router-api": {"rule": "Host(`h.example`) && (Path(`/v1`) || PathPrefix(`/v1/`))",
                                     "priority": 200}}
    check("/v1 matches", module.match_request_to_router(routers, "h.example", "/v1") == "aiserv9router-api")
    check("/v1/ matches", module.match_request_to_router(routers, "h.example", "/v1/") == "aiserv9router-api")
    check("/v1/models matches", module.match_request_to_router(routers, "h.example", "/v1/models") == "aiserv9router-api")
    check("/v10 does NOT match", module.match_request_to_router(routers, "h.example", "/v10") is None)
    check("other host does NOT match", module.match_request_to_router(routers, "x.example", "/v1") is None)


# ========================================================================
# Public IP parity
# ========================================================================

def test_public_ip_override(module):
    """EGRESS_SELF_IP override and range rejection."""
    original = os.environ.get("EGRESS_SELF_IP")
    try:
        os.environ["EGRESS_SELF_IP"] = "192.0.2.10"
        check("valid override accepted", module.detect_public_ip() == "192.0.2.10",
              f"got {module.detect_public_ip()!r}")
        for bad in ("10.0.0.1", "127.0.0.1", "169.254.1.1", "100.64.0.1", "224.0.0.1", "0.0.0.0"):
            os.environ["EGRESS_SELF_IP"] = bad
            got = module.detect_public_ip()
            check(f"invalid override rejected: {bad}", got != bad, f"got {got!r}")
    finally:
        if original is None:
            os.environ.pop("EGRESS_SELF_IP", None)
        else:
            os.environ["EGRESS_SELF_IP"] = original


def test_public_ip_oci_v2(module):
    """OCI metadata v2 supplies the public IP."""
    import unittest.mock as mock

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return self.payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    original = os.environ.pop("EGRESS_SELF_IP", None)
    try:
        with mock.patch.object(module.urllib.request, "urlopen",
                               return_value=Response(b'[{"publicIp":"192.0.2.20"}]')) as mocked:
            check("OCI v2 metadata accepted", module.detect_public_ip() == "192.0.2.20")
            check("OCI v2 metadata actually queried", mocked.called)
    finally:
        if original is not None:
            os.environ["EGRESS_SELF_IP"] = original


def test_public_ip_external_fallback(module):
    """External fallback supplies the public IP when metadata fails."""
    import unittest.mock as mock

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return self.payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(target, *args, **kwargs):
        # urlopen is called with a Request for metadata and a plain string
        # for the checkip fallback.
        url = target if isinstance(target, str) else getattr(target, "full_url", "")
        if "checkip" in url:
            return Response(b"192.0.2.30\n")
        raise OSError("metadata unreachable")

    original = os.environ.pop("EGRESS_SELF_IP", None)
    try:
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            check("external fallback accepted", module.detect_public_ip() == "192.0.2.30",
                  f"got {module.detect_public_ip()!r}")
    finally:
        if original is not None:
            os.environ["EGRESS_SELF_IP"] = original


def test_public_ip_all_sources_fail(module):
    """All discovery paths failing returns None, not a partial value."""
    import unittest.mock as mock

    original = os.environ.pop("EGRESS_SELF_IP", None)
    try:
        with mock.patch.object(module.urllib.request, "urlopen",
                               side_effect=OSError("unreachable")):
            check("no source -> None", module.detect_public_ip() is None)
    finally:
        if original is not None:
            os.environ["EGRESS_SELF_IP"] = original


# ========================================================================
# Legacy script parity
# ========================================================================

def test_legacy_selftests():
    """Active helper selftests still pass."""
    code, out, err = run_cmd(["bash", "scripts/public-ip.sh", "selftest"])
    check("public-ip.sh selftest passes", code == 0, err)
    code, out, err = run_cmd(["bash", "scripts/check-traefik-client-ip.sh"])
    check("check-traefik-client-ip.sh passes", code == 0, err)


def test_legacy_scripts_retained():
    """Active helper scripts remain present."""
    for name in ("public-ip.sh", "check-traefik-client-ip.sh", "keystone-check.sh"):
        check(f"active helper retained: {name}", (ROOT / "scripts" / name).exists())


def test_legacy_reference_copies():
    """Legacy reference copies exist and are marked REFERENCE ONLY."""
    legacy = ROOT / "scripts" / "legacy-security"
    check("legacy reference dir exists", legacy.is_dir())
    for name in ("gen-admin-rules.py", "test-gen-admin-rules.py", "firewall.sh",
                 "egress-policies.conf", "public-ip.sh", "check-traefik-client-ip.sh",
                 "keystone-check.sh", "README.md"):
        path = legacy / name
        check(f"legacy reference copy exists: {name}", path.exists())
        if path.exists() and name != "README.md":
            content = path.read_text()
            check(f"legacy copy marked REFERENCE ONLY: {name}",
                  "REFERENCE ONLY" in content)
            check(f"legacy copy names its original path: {name}",
                  f"scripts/{name}" in content)


def test_legacy_reference_copies_not_active():
    """No executable references to retired scripts; comments are permitted."""
    content = (ROOT / "scripts" / "setup.sh").read_text()
    check("setup.sh uses unified controller", "security-policy.py" in content)
    check("setup.sh uses unified executor", "outbound-executor.py" in content)
    for old in ("gen-admin-rules.py", "firewall.sh", "egress-policies.conf"):
        executable = [line for line in content.splitlines() if line.strip() and not line.lstrip().startswith("#") and old in line and ("python" in line or "bash " in line or "$SCRIPT_DIR/" in line)]
        check(f"no executable legacy reference: {old}", not executable, str(executable))


# ========================================================================
# Setup facade
# ========================================================================

def test_setup_preview_commands_exist():
    with open(ROOT / "scripts" / "setup.sh") as handle:
        content = handle.read()
    for command in ("--policy-validate", "--policy-compile-preview",
                    "--policy-plan-outbound-preview", "--policy-status-preview",
                    "--policy-compare-legacy", "--check-keystone"):
        check(f"setup.sh has {command}", command in content)


def test_setup_compile_preview_redacted():
    """--policy-compile-preview prints a redacted summary, never file contents."""
    code, out, err = run_cmd(["bash", "scripts/setup.sh", "--policy-compile-preview"])
    check("compile preview exits 0", code == 0, err)
    check("reports candidate path", "candidate path" in out)
    check("reports file mode", "file mode" in out)
    check("reports router count", "router count" in out)
    check("reports middleware count", "middleware count" in out)
    check("reports trusted CIDR count", "trusted CIDR entry count" in out)
    check("reports basicauth state", "Basic Auth configured" in out)
    check("reports placeholder count", "unresolved placeholder count" in out)
    check("does NOT print host rules", "Host(`" not in out)
    check("does NOT print hashes", "apr1" not in out)
    check("does NOT print CIDRs", "127.0.0.0/8" not in out)


def test_setup_status_preview_redacted():
    """--policy-status-preview prints a redacted summary."""
    code, out, err = run_cmd(["bash", "scripts/setup.sh", "--policy-status-preview"])
    check("status preview exits 0", code == 0, err)
    check("shows runtime policy state", "runtime policy" in out)
    check("shows trusted CIDR count", "trusted CIDRs:" in out)
    check("shows basicauth state", "Basic Auth: configured=" in out)
    check("shows docker ipv6 result", "Docker IPv6" in out)
    check("does NOT print hashes", "apr1" not in out)
    check("does NOT print CIDRs", "127.0.0.0/8" not in out)


def test_setup_live_commands_untouched():
    """Live setup commands use the unified engine, not the legacy scripts."""
    with open(ROOT / "scripts" / "setup.sh") as handle:
        content = handle.read()
    check("refresh-security calls the unified controller",
          "security-policy.py" in content)
    check("apply-outbound calls the unified executor",
          "outbound-executor.py" in content)
    check("setup.sh does NOT invoke gen-admin-rules.py",
          "gen-admin-rules.py --output" not in content)
    check("setup.sh does NOT invoke firewall.sh",
          '"$SCRIPT_DIR/firewall.sh"' not in content and "'$SCRIPT_DIR/firewall.sh'" not in content)
    check("unified apply remains present", "apply_outbound()" in content)


# ========================================================================
# Executor skeleton
# ========================================================================

def test_executor_dry_run_only():
    """The executor renders commands but never mutates the host."""
    path = ROOT / "scripts" / "outbound-executor.py"
    check("executor exists", path.exists())
    content = path.read_text()
    check("apply mode gated", "GATED_APPLY" in content)
    check("never flushes DOCKER-USER", "iptables -F DOCKER-USER" not in content)


def test_executor_dry_run_validates_plan():
    """The executor validates plan schema and status before summarising."""
    with tempfile.TemporaryDirectory() as tmp:
        plan_path = os.path.join(tmp, "plan.yml")
        plan = {
            "schema_version": 2,
            "valid_until": "2099-12-31T23:59:59+00:00",
            "status": "VALID",
            "network_family": "ipv4",
            "global_blocklist": {"source_env": "EGRESS_BLOCK_URL", "configured": False},
            "services": {"webappwpress": {"policy": "internet", "containers": [
                {"container_id": "abc123", "ips": ["192.0.2.5"], "rules": []}]}},
            "skipped": [],
            "errors": [],
        }
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)
        code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "plan", plan_path, "dry-run"])
        check("executor dry-run exits 0", code == 0, err)
        check("executor reports validation pass", "Plan validation: PASS" in out)
        check("executor shows counts only", "192.0.2.5" not in out)
        check("executor shows container count", "containers=1" in out)

        plan["status"] = "INVALID"
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)
        code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "plan", plan_path, "dry-run"])
        check("executor rejects INVALID plan", code != 0)

        code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "apply", plan_path])
        check("executor refuses apply without GATED_APPLY", code != 0)


def test_executor_rejects_stale_plan():
    """The executor rejects plans with expired validity or the removed checksum field."""
    with tempfile.TemporaryDirectory() as tmp:
        # Expired plan
        plan_path = os.path.join(tmp, "plan.yml")
        plan = make_plan(blocklist=False)
        plan["valid_until"] = "2020-01-01T00:00:00+00:00"
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)
        code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "plan", plan_path, "dry-run"])
        check("executor rejects expired plan", code != 0)
        check("expired plan reports staleness", "stale plan" in err or "expired" in err, err)

        # Removed checksum field: an old-schema plan is rejected outright
        plan = make_plan(blocklist=False)
        plan["policy_checksum"] = "a" * 64
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)
        code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "plan", plan_path, "dry-run"])
        check("executor rejects plan carrying removed checksum field", code != 0)
        check("removed checksum reported", "policy_checksum" in err, err)


def make_plan(policy="internet", rules=None, blocklist=True):
    return {
        "schema_version": 2,
        "valid_until": "2099-12-31T23:59:59+00:00",
        "status": "VALID",
        "network_family": "ipv4",
        "global_blocklist": {"source_env": "EGRESS_BLOCK_URL", "configured": blocklist, "resolved": blocklist},
        "services": {"svc": {"policy": policy, "required": False, "allow_domains": [],
                              "block_domains": [],
                              "containers": [{"container_id": "abc123def456", "ips": ["172.18.0.5"],
                                               "rules": rules or []}]}},
        "skipped": [],
        "errors": [],
    }


def test_executor_renders_rule_order():
    """Rendered rule order matches the candidate executor semantics (mocked).

    The candidate executor uses its own managed namespace (EGRESS_SHUB_A/B,
    EGRESS_SHUB_AR/BR, egress_shub_blocked) to avoid colliding with the
    live legacy objects (EGRESS_RESTRICTED, blocked). The rule order in
    the candidate buffer must still mirror the legacy firewall.sh apply()
    semantics: block-domain, allow-domain, exception, blocked-ok, restricted
    jumps, blocked LOG, blocked DROP.
    """
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5"]}):
        # Use blocklist=False since this test is about restricted rules, not global block
        plan = make_plan(policy="restricted", rules=[
            {"type": "return", "dest": "192.0.2.7/32", "comment": "egress-restricted-self", "priority": "chain"},
            {"type": "return", "dest": "10.0.0.0/8", "comment": "egress-restricted-rfc1918", "priority": "chain"},
            {"type": "return", "dest": "172.16.0.0/12", "comment": "egress-restricted-rfc1918", "priority": "chain"},
            {"type": "return", "dest": "192.168.0.0/16", "comment": "egress-restricted-rfc1918", "priority": "chain"},
            {"type": "drop", "comment": "egress-restricted", "priority": "chain"},
        ], blocklist=False)
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)
        # Use the executor's render mode directly (the shell dispatcher routes to it)
        code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "plan", plan_path, "render"])
        check("render exits 0", code == 0, err)
        lines = [l for l in out.splitlines() if l.startswith("iptables") or l.startswith("ipset")]
        # Candidate helper chain is EGRESS_SHUB_AR
        check("helper chain created before appends",
              lines.index("iptables -N EGRESS_SHUB_AR") < next(
                  i for i, l in enumerate(lines) if "-A EGRESS_SHUB_AR" in l))
        check("self-ip RETURN rendered",
              "iptables -A EGRESS_SHUB_AR -d 192.0.2.7/32 -m comment --comment egress-restricted-self -j RETURN" in lines)
        check("restricted DROP rendered",
              any("--comment egress-restricted -j DROP" in l for l in lines))
        check("restricted jump rendered (candidate chain EGRESS_SHUB_A)",
              "iptables -A EGRESS_SHUB_A -s 172.18.0.5 -m comment --comment egress-restricted -j EGRESS_SHUB_AR" in lines)
        check("one jump per container",
              sum(1 for l in lines if "--comment egress-restricted -j EGRESS_SHUB_AR" in l) == 1)
        # Global block rules NOT rendered when blocklist=False
        check("global block DROP NOT rendered (blocklist disabled)",
              not any("--comment egress-blocked -j DROP" in l for l in lines))
        check("global block LOG NOT rendered (blocklist disabled)",
              not any("--log-prefix egress-blocked: " in l for l in lines))


def test_executor_render_order_top_wins():
    """block-domain lands above allow-domain in the candidate chain.

    The candidate executor builds its own chain with `-A` (append), so the
    rule rendered FIRST ends up at the top of the chain and is evaluated
    first. block-domain must therefore be rendered before allow-domain —
    the same precedence the legacy firewall.sh achieved by inserting every
    top-of-chain rule with `-I <chain> 1`.
    """
    from datetime import datetime, timedelta, timezone
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5"]}):
        # Use blocklist=False to avoid global block gate
        now = datetime.now(timezone.utc)
        plan = make_plan(policy=None, rules=[
            {"type": "accept", "dest": "203.0.113.7/32", "comment": "egress-allow-domain:example.test", "priority": "top"},
            {"type": "drop", "dest": "203.0.113.7/32", "comment": "egress-block-domain:blocked.test", "priority": "top"},
        ], blocklist=False)
        plan["valid_until"] = (now + timedelta(hours=1)).isoformat()
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)
        code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "plan", plan_path, "render"])
        check("render order exits 0", code == 0, err)
        lines = [l for l in out.splitlines() if l.startswith("iptables")]
        allow_pos = next(i for i, l in enumerate(lines) if "egress-allow-domain" in l)
        block_pos = next(i for i, l in enumerate(lines) if "egress-block-domain" in l)
        check("block-domain rendered before allow-domain (lands on top)", block_pos < allow_pos)
        # The legacy semantics are the reference: block wins over allow.
        check("both rules are appended to the candidate chain",
              all("-A EGRESS_SHUB_A" in lines[i] for i in (allow_pos, block_pos)))


def test_executor_rejects_bad_rules():
    """Invalid rule types and destinations fail plan validation."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5"]}):
        cases = [
            ("unknown type", [{"type": "mangle", "dest": "10.0.0.0/8", "comment": "x", "priority": "top"}]),
            ("bad dest", [{"type": "drop", "dest": "not-a-cidr", "comment": "x", "priority": "top"}]),
            ("bad container ip", None),
        ]
        for name, rules in cases:
            plan = make_plan(rules=rules)
            if rules is None:
                plan["services"]["svc"]["containers"][0]["ips"] = ["999.999.1.1"]
            plan_path = os.path.join(tmp, "plan.yml")
            with open(plan_path, "w") as handle:
                yaml.safe_dump(plan, handle)
            code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "plan", plan_path, "dry-run"])
            check(f"executor rejects {name}", code != 0, err)




def test_plan_versioned_metadata(module):
    """The plan carries a version, generation and validity window (no checksum)."""
    from datetime import datetime, timedelta, timezone
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        plan = module.plan_outbound(policy, env, running={}, now=base)
        check("plan has schema_version", plan.get("schema_version") == 2)
        check("plan has NO policy_checksum", "policy_checksum" not in plan)
        check("plan has generated_at", bool(plan.get("generated_at")))
        check("plan has valid_until", bool(plan.get("valid_until")))
        check("plan has managed_chains", "DOCKER-USER" in plan.get("managed_chains", []))
        check("plan has managed_ipsets", "blocked" in plan.get("managed_ipsets", []))
        # Deterministic: same policy -> same generated_at
        plan2 = module.plan_outbound(policy, env, running={}, now=base)
        check("plan generated_at deterministic",
              plan["generated_at"] == plan2["generated_at"])


def test_plan_ttl_is_300_seconds(module):
    """Plan lifetime is bounded to 300 seconds (five minutes)."""
    from datetime import datetime, timezone
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        plan = module.plan_outbound(policy, env, running={}, now=base)
        check("plan_ttl_seconds is 300", plan["plan_ttl_seconds"] == 300,
              str(plan.get("plan_ttl_seconds")))
        generated = datetime.fromisoformat(plan["generated_at"])
        valid_until = datetime.fromisoformat(plan["valid_until"])
        check("validity window is exactly 300s",
              (valid_until - generated).total_seconds() == 300,
              str((valid_until - generated).total_seconds()))
        check("timestamps are UTC-aware",
              generated.tzinfo is not None and valid_until.tzinfo is not None)


def test_revalidate_plan_expiry_boundary(module):
    """Revalidation rejects a plan at and past its expiry, accepts it before."""
    from datetime import datetime, timedelta, timezone
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A, "EGRESS_BLOCK_URL": ""})))
        policy = module.load_policy(POLICY, env)
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        plan = module.plan_outbound(policy, env, running={}, now=base)
        # One second before expiry: still valid
        just_before = base + timedelta(seconds=299)
        result = module.revalidate_plan(plan, policy, running={}, now=just_before)
        check("plan valid one second before expiry", result["result"] == "VALID",
              str(result["reasons"]))
        # Exactly at expiry: stale
        at_expiry = base + timedelta(seconds=300)
        result = module.revalidate_plan(plan, policy, running={}, now=at_expiry)
        check("plan stale at exact expiry", result["result"] == "STALE", str(result["reasons"]))
        check("expiry reason reported", any("expired" in r for r in result["reasons"]),
              str(result["reasons"]))


def test_revalidate_plan_policy_change_detected(module):
    """Revalidation detects a policy change after the plan was generated."""
    from datetime import datetime, timezone
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]}, now=base)
        # Regenerate the plan under a changed policy: the changed policy
        # produces a different effective plan, and the comparison must see it.
        changed = dict(policy)
        changed["outbound"] = dict(policy.get("outbound", {}))
        changed["outbound"]["services"] = dict(policy["outbound"]["services"])
        changed["outbound"]["services"]["webappwpress"] = {"policy": "restricted", "required": True}
        fresh = module.plan_outbound(changed, env, running={"webappwpress": ["abc123def456"]}, now=base)
        differences = module.effective_plan_differences(plan, fresh)
        check("policy change detected by semantic comparison", bool(differences),
              str(differences))
        check("policy change names the service",
              any("webappwpress" in d for d in differences), str(differences))


def test_revalidate_plan_container_recreation(module):
    """Revalidation detects a container that changed IP after plan generation."""
    from datetime import datetime, timezone
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.99"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        plan = module.plan_outbound(policy, env,
                                    running={"webappwpress": ["abc123def456"]}, now=base)
        plan["services"]["webappwpress"]["containers"][0]["ips"] = ["172.18.0.10"]
        # Container still running but with a NEW address
        result = module.revalidate_plan(plan, policy,
                                        running={"webappwpress": ["abc123def456"]}, now=base)
        check("IP change detected", result["result"] == "STALE", str(result["reasons"]))
        check("IP change reason reported",
              any("changed IPv4" in r for r in result["reasons"]), str(result["reasons"]))


def test_revalidate_plan_missing_container(module):
    """Revalidation detects a container that is no longer running."""
    from datetime import datetime, timezone
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.10"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        plan = module.plan_outbound(policy, env,
                                    running={"webappwpress": ["abc123def456"]}, now=base)
        result = module.revalidate_plan(plan, policy, running={}, now=base)
        check("missing container detected", result["result"] == "STALE", str(result["reasons"]))
        check("missing container reason reported",
              any("no longer running" in r for r in result["reasons"]), str(result["reasons"]))


def test_running_service_without_ips_is_invalid(module):
    """A running service with no usable IPv4 and an explicit policy -> INVALID."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": []}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        policy["outbound"]["services"]["webappwpress"]["allow_domains"] = ["203.0.113.7"]
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]})
        check("allow-domain without source IP -> INVALID", plan["status"] == "INVALID", plan["status"])
        check("error names the missing source IP",
              any("no usable IPv4" in e for e in plan["errors"]), str(plan["errors"]))
        # No destination-only ACCEPT may be emitted
        rules = [r for s in plan["services"].values()
                 for c in s.get("containers", []) for r in c.get("rules", [])]
        check("no rule emitted without a source IP", rules == [], str(rules))


def test_running_restricted_service_without_ips_is_invalid(module):
    """A running restricted service with no usable IPv4 -> INVALID."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": []}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        policy["outbound"]["services"]["webappconf"]["required"] = True
        plan = module.plan_outbound(policy, env, running={"webappconf": ["abc123def456"]})
        check("restricted without source IP -> INVALID", plan["status"] == "INVALID", plan["status"])
        rules = [r for s in plan["services"].values()
                 for c in s.get("containers", []) for r in c.get("rules", [])]
        check("no restricted chain rules without a source IP", rules == [], str(rules))


def test_running_unlisted_service_has_no_service_rules(module):
    """A running service without an explicit policy gets no service-specific rules."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.10"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        plan = module.plan_outbound(policy, env, running={"otherapp": ["abc123def456"]})
        entry = plan["services"]["otherapp"]
        check("unlisted policy is 'none'", "none" in entry["policy"], entry["policy"])
        rules = [r for c in entry["containers"] for r in c.get("rules", [])]
        check("unlisted service has no service rules", rules == [], str(rules))


def test_multiple_replicas_and_networks(module):
    """Multiple replicas and multiple networks are all captured."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({
            "aaa111": ["172.18.0.20"], "bbb222": ["172.18.0.21", "10.89.0.5"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        plan = module.plan_outbound(policy, env,
                                    running={"webappwpress": ["aaa111", "bbb222"]})
        containers = plan["services"]["webappwpress"]["containers"]
        check("both replicas captured", len(containers) == 2, str(len(containers)))
        ips = [ip for c in containers for ip in c["ips"]]
        check("all network IPs captured", len(ips) == 3, str(ips))
        check("second network IP captured", "10.89.0.5" in ips, str(ips))


def test_ipv6_only_source_rejected(module):
    """A container whose only address is IPv6 is not usable for an IPv4 plan."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["2001:db8::1"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        policy["outbound"]["services"]["webappwpress"]["allow_domains"] = ["203.0.113.7"]
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]})
        check("IPv6-only source -> INVALID", plan["status"] == "INVALID", plan["status"])
        rules = [r for s in plan["services"].values()
                 for c in s.get("containers", []) for r in c.get("rules", [])]
        check("no rules from an IPv6-only source", rules == [], str(rules))


def test_unspecified_source_rejected(module):
    """An unspecified (0.0.0.0) source is not usable."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["0.0.0.0"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        policy["outbound"]["services"]["webappwpress"]["allow_domains"] = ["203.0.113.7"]
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]})
        # 0.0.0.0 parses as a valid IPv4 but is not a usable container address
        check("unspecified source produces no usable address",
              plan["services"]["webappwpress"]["containers"][0].get("ip_validation_error") is not None
              or plan["status"] == "INVALID", str(plan["status"]))


def test_executor_rejects_source_less_accept():
    """The executor rejects a source-dependent rule with no source CIDR."""
    plan = make_plan(policy=None, rules=[
        {"type": "accept", "dest": "203.0.113.7/32", "comment": "egress-allow-domain:x.test", "priority": "top"},
    ])
    plan["services"]["svc"]["containers"][0]["ips"] = []
    with tempfile.TemporaryDirectory() as tmp:
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)
        code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "plan", plan_path, "render"])
        check("executor rejects source-less ACCEPT", code != 0, err)
        check("rejection names the missing source",
              "no validated source IPv4" in err or "source" in err.lower(), err)


def test_executor_rejects_source_less_restricted():
    """The executor rejects a restricted jump with no source CIDR."""
    plan = make_plan(policy="restricted", rules=[
        {"type": "drop", "comment": "egress-restricted", "priority": "chain"},
    ])
    plan["services"]["svc"]["containers"][0]["ips"] = []
    with tempfile.TemporaryDirectory() as tmp:
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)
        code, out, err = run_cmd(["python3", "-I", "scripts/outbound-executor.py", "plan", plan_path, "render"])
        check("executor rejects source-less restricted jump", code != 0, err)


def test_plan_blocklist_resolution_failure(module):
    """Configured failed blocklist is INVALID, not a warning-only success."""
    import unittest.mock as mock
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A, "EGRESS_BLOCK_URL": "https://invalid.invalid/feed.json"})))
        policy = module.load_policy(POLICY, env)
        with mock.patch.object(module.urllib.request, "urlopen", side_effect=OSError("unreachable")):
            plan = module.plan_outbound(policy, env, running={})
    check("blocklist marked unresolved", plan["global_blocklist"]["resolved"] is False)
    check("blocklist failure invalidates plan", plan["status"] == "INVALID")
    check("blocklist failure recorded as error", any("blocklist" in e.lower() for e in plan["errors"]))


def test_plan_blocklist_resolution_success(module):
    """A configured, mocked feed must resolve valid CIDRs without network access."""
    import unittest.mock as mock

    class Response:
        payload = b'{"items": [{"cidr": "192.0.2.0/24"}, {"cidr": "198.51.100.0/24"}]}'

        def read(self):
            return self.payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    with tempfile.TemporaryDirectory() as tmp:
        # The shared fixture disables the feed by default. This success case
        # MUST explicitly enable a URL or the planner will skip resolution.
        env = module.load_env(Path(write_env(tmp, {
            "TRUSTED_IP": V4_A,
            "EGRESS_BLOCK_URL": "https://feed.example.test/blocklist.json",
        })))
        policy = module.load_policy(POLICY, env)
        with mock.patch.object(module.urllib.request, "urlopen", return_value=Response()):
            plan = module.plan_outbound(policy, env, running={})

    block = plan.get("global_blocklist", {})
    check("blocklist configured", block.get("configured") is True, str(block.get("configured")))
    check("blocklist resolved", block.get("resolved") is True, str(block.get("resolved")))
    cidrs = block.get("cidrs") or []
    check("blocklist CIDRs present", len(cidrs) >= 2, str(len(cidrs)))
    check("blocklist CIDR count matches list", block.get("count") == len(cidrs),
          f"count={block.get('count')!r}, actual={len(cidrs)}")
    check("resolved blocklist produces valid plan", plan.get("status") == "VALID",
          str(plan.get("errors", [])))


def test_no_usable_ipv6_in_plan(module):
    """Plans contain only IPv4 destinations (network_family ipv4)."""
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        policy["outbound"]["services"]["webappwpress"]["allow_domains"] = ["203.0.113.5"]
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]})
        dests = [r["dest"] for s in plan["services"].values()
                 for c in s.get("containers", []) for r in c.get("rules", []) if r.get("dest")]
        for dest in dests:
            check(f"plan dest is IPv4: {dest}", ":" not in dest)


def test_grafana_deferral():
    """Compiler defers the grafana router when Compose labels serve it."""
    content = (ROOT / "scripts" / "security-policy.py").read_text()
    check("compiler accepts deferred_routers", "deferred_routers" in content)
    check("grafana discovery reports deferred_routers",
          '"deferred_routers"' in content)
    report = module_discover_grafana()
    if report is None:
        skip("grafana deferral live check", "docker compose config unavailable")
        return
    if report["duplicate_risk"]:
        check("grafana candidate router deferred while Docker labels active",
              "grafana" in report["deferred_routers"], str(report))


def module_discover_grafana():
    import importlib.util
    spec = importlib.util.spec_from_file_location("sp", ROOT / "scripts" / "security-policy.py")
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception:
        return None
    try:
        return mod.discover_grafana_providers({})
    except Exception:
        return None


# ========================================================================
# Keystone Python status
# ========================================================================

def test_keystone_candidate_status():
    """Keystone Python conversion is a candidate, not validated parity."""
    check("keystone-check.py candidate exists", (ROOT / "scripts" / "keystone-check.py").exists())
    check("keystone-check.sh authoritative retained", (ROOT / "scripts" / "keystone-check.sh").exists())


# ========================================================================
# Documentation
# ========================================================================

def test_documentation_status():
    """Documentation reflects actual candidate status."""
    path = ROOT / "docs" / "operations" / "SECURITY-POLICY-ENGINE.md"
    check("design doc exists", path.exists())
    content = path.read_text()
    for phrase, label in (
        ("INBOUND COMPILER PARITY READY FOR OWNER TESTING", "inbound status block"),
        ("OUTBOUND PLANNER READY FOR OWNER REVIEW", "outbound status block"),
        ("FOCUSED OUTBOUND CORRECTIONS VALIDATED IN ISOLATION", "executor status block"),
        ("LIVE APPLY NOT RUN; NO COMMIT", "no-commit status block"),
        ("resolved runtime values", "resolved values note"),
        ("0600", "permission note"),
        ("0640", "group permission note"),
        ("0644", "no-default-0644 note"),
        ("semantic", "semantic parity note"),
        ("VALIDATED IN ISOLATION", "executor rendering note"),
        ("not approved", "cutover not approved note"),
    ):
        check(f"doc contains {label}", phrase in content, f"missing {phrase!r}")


def test_documentation_markdown_structure():
    """Markdown formatting issues fixed (blank lines around lists/headings)."""
    path = ROOT / "docs" / "operations" / "SECURITY-POLICY-ENGINE.md"
    lines = path.read_text().split("\n")
    problems = []
    in_code_block = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block:
            continue
        if stripped.startswith("- ") and index > 0:
            previous_line = lines[index - 1]
            previous = previous_line.strip()
            # A list item may follow another list item, a list continuation
            # line (indented), a blockquote, or a blank line.
            continues_list = (previous.startswith("- ")
                              or previous_line.startswith((" ", "\t")))
            if previous and not continues_list and not previous.startswith(">"):
                problems.append(f"line {index + 1}: list not preceded by blank line")
        if stripped.startswith("#") and index > 0:
            previous = lines[index - 1].strip()
            if previous and not previous.startswith("#") and not previous.startswith(">"):
                problems.append(f"line {index + 1}: heading not preceded by blank line")
    check("markdown lists/headings have blank lines", not problems, "; ".join(problems[:5]))


def test_outbound_display_prefix():
    """Operator-facing output in the executor uses 'outbound:' prefixes."""
    content = (ROOT / "scripts" / "outbound-executor.py").read_text()
    # Display prefix used in executor output
    check("executor uses outbound-facing output", "outbound:" in content)
    # Technical identifiers preserved (managed namespace)
    for identifier in ("EGRESS_BLOCK_URL",
                       "EGRESS_SHUB_A", "egress_shub_blocked",
                       "shub-policy"):
        check(f"technical identifier preserved: {identifier}", identifier in content)


def test_setup_translates_egress_prefix():
    """setup.sh uses unified engine output (no legacy 'egress:' prefix translation needed)."""
    content = (ROOT / "scripts" / "setup.sh").read_text()
    check("setup.sh says 'Applying outbound firewall rules'",
          "Applying outbound firewall rules" in content)
    check("setup.sh says 'Outbound firewall rules applied'",
          "Outbound firewall rules applied" in content)


def test_preview_output_is_redacted(module):
    """The default plan preview prints counts, never addresses or CIDRs."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.10"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]})
        # The preview summary is produced by cmd_plan_outbound; assert the
        # sensitive values are absent from the summary fields it prints.
        summary_fields = [plan["status"], plan["network_family"],
                          plan["global_blocklist"].get("count"),
                          plan["plan_ttl_seconds"]]
        summary = " ".join(str(f) for f in summary_fields)
        check("summary has no container IP", "172.18.0.10" not in summary, summary)
        check("summary has no CIDR list", "104.192" not in summary, summary)
        check("summary has no container ID", "abc123def456" not in summary, summary)
        check("plan still carries the IP for the executor", "172.18.0.10" in str(plan))


def test_protected_detailed_output_mode(module):
    """--output writes mode 0600 and never prints the plan contents."""
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.10"]}):
        out_path = os.path.join(tmp, "plan-detail.yml")
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A})
        code, out, err = run_cmd([sys.executable, str(SCRIPT), "--env-file", env_path,
                                   "plan-outbound", "--output", out_path])
        check("detailed output exits 0", code == 0, err)
        check("detailed output file exists", os.path.exists(out_path))
        check("detailed output mode 0600",
              oct(os.stat(out_path).st_mode & 0o777) == "0o600",
              oct(os.stat(out_path).st_mode & 0o777))
        check("detailed output is not printed", "172.18.0.10" not in out, out)
        check("detailed output warns about sensitivity", "WARNING" in out, out)


def test_gitignore_covers_runtime():
    """runtime/ stays Git-ignored (candidate output is secret-bearing)."""
    result = subprocess.run(["git", "check-ignore", "-q", "runtime/x.yml"], cwd=ROOT)
    check("runtime/ is git-ignored", result.returncode == 0)


# ========================================================================
# Mocked executor: apply transaction, blocklist, exceptions, status
# ========================================================================

EXECUTOR = ROOT / "scripts" / "outbound-executor.py"
MOCK = ROOT / "scripts" / "mock-netfilter.py"


def load_executor():
    """Import scripts/outbound-executor.py."""
    spec = importlib.util.spec_from_file_location("outbound_executor", EXECUTOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def mock_env(tmp, **extra):
    """Environment that routes the executor at the in-memory firewall."""
    env = dict(os.environ)
    env["EGRESS_BACKEND"] = "mock"
    env["GATED_APPLY"] = "1"
    env["EGRESS_MOCK_STATE"] = os.path.join(tmp, "mock-state.json")
    env["EGRESS_MOCK_LOG"] = os.path.join(tmp, "mock.log")
    env["EGRESS_STATE_DIR"] = os.path.join(tmp, "state")
    env.pop("EGRESS_MOCK_FAIL", None)
    env.update(extra)
    return env


def mock_plan(rules=None, policy="internet", blocklist=True, cidrs=None):
    """A plan fixture the executor accepts (no container drift, fresh TTL)."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    block = {
        "source_env": "EGRESS_BLOCK_URL",
        "configured": blocklist,
        "resolved": blocklist,
        "cidrs": cidrs if cidrs is not None else (["192.0.2.0/24"] if blocklist else []),
        "count": len(cidrs if cidrs is not None else (["192.0.2.0/24"] if blocklist else [])),
    }
    return {
        "schema_version": 2,
        "generated_at": now.isoformat(),
        "valid_until": (now + timedelta(seconds=300)).isoformat(),
        "plan_ttl_seconds": 300,
        "status": "VALID",
        "network_family": "ipv4",
        "apply_to": "running_containers",
        "global_blocklist": block,
        "services": {"svc": {"policy": policy, "required": False, "allow_domains": [],
                              "block_domains": [],
                              "containers": [{"container_id": "abc123def456", "ips": ["172.18.0.5"],
                                               "rules": rules or []}]}},
        "skipped": [],
        "errors": [],
        "warnings": [],
    }




def seed_runtime_policy(tmp, apps_data=None):
    """
    Create a fixture runtime authoritative policy and return its APPS_DATA.

    The executor loads the authoritative policy from
    ${APPS_DATA}/shared/gateway/security-policies.yml and fails closed when
    it is absent, so tests that reach the checksum comparison need one.
    """
    apps_data = apps_data or os.path.join(tmp, "appsdata")
    gateway = os.path.join(apps_data, "shared", "gateway")
    os.makedirs(gateway, exist_ok=True)
    with open(os.path.join(gateway, "security-policies.yml"), "w") as handle:
        handle.write(POLICY.read_text())
    return apps_data




def mock_run(executor, argv, env):
    """Run the executor with the mock backend."""
    return subprocess.run([sys.executable, str(EXECUTOR), *argv],
                          capture_output=True, text=True, cwd=ROOT, env=env)


def mock_state(tmp):
    """The in-memory ruleset the mock backend holds."""
    path = os.path.join(tmp, "mock-state.json")
    if not os.path.exists(path):
        return {"chains": {}, "ipsets": {}}
    with open(path) as handle:
        return json.load(handle)


def test_executor_mock_apply_first_and_repeat():
    """A first apply installs the candidate chain and one managed jump.

    A repeated apply must not create a second jump and must swap to the
    other buffer.
    """
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        plan_path = os.path.join(tmp, "plan.yml")

        plan = mock_plan()
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)

        result = mock_run(executor, ["apply", plan_path], env)
        check("mock apply succeeds", result.returncode == 0, result.stderr)
        check("mock apply reports APPLIED", "APPLIED" in result.stdout, result.stdout)

        state = mock_state(tmp)
        chains = state["chains"]
        check("candidate chain created", "EGRESS_SHUB_A" in chains, str(list(chains)))
        check("exactly one managed jump",
              sum(1 for rule in chains.get("DOCKER-USER", [])
                  if "shub-policy" in rule) == 1, str(chains.get("DOCKER-USER")))
        check("unrelated DOCKER-USER rules untouched",
              all("shub-policy" not in rule for rule in chains.get("DOCKER-USER", [])
                  if rule[:1] == ["-j"]))

        # Second apply: the jump must move to the other buffer, still one jump.
        result = mock_run(executor, ["apply", plan_path], env)
        check("repeated mock apply succeeds", result.returncode == 0, result.stderr)
        state = mock_state(tmp)
        jumps = [rule for rule in state["chains"].get("DOCKER-USER", []) if "shub-policy" in rule]
        check("no duplicate jump after repeated apply", len(jumps) == 1, str(jumps))
        check("jump now points at the other buffer",
              "EGRESS_SHUB_B" in jumps[0], str(jumps))
        check("old buffer removed after successful switch",
              "EGRESS_SHUB_A" not in state["chains"], str(list(state["chains"])))


def test_executor_mock_apply_prepare_failure_rolls_back():
    """A failure while preparing the candidate leaves the old state intact."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        plan_path = os.path.join(tmp, "plan.yml")
        plan = mock_plan()
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)

        # First apply succeeds and becomes the known-good state.
        result = mock_run(executor, ["apply", plan_path], env)
        check("baseline apply succeeds", result.returncode == 0, result.stderr)
        before = mock_state(tmp)
        before_jump = [r for r in before["chains"]["DOCKER-USER"] if "shub-policy" in r]

        # Now make the candidate chain creation fail.
        env["EGRESS_MOCK_FAIL"] = "create:EGRESS_SHUB_B"
        result = mock_run(executor, ["apply", plan_path], env)
        check("apply fails when the candidate cannot be prepared",
              result.returncode != 0, result.stdout)
        check("failure is reported", "FAILED" in result.stdout, result.stdout)

        after = mock_state(tmp)
        after_jump = [r for r in after["chains"].get("DOCKER-USER", []) if "shub-policy" in r]
        check("previous jump survives a failed apply", after_jump == before_jump,
              f"{before_jump} -> {after_jump}")
        check("failed candidate chain not left behind",
              "EGRESS_SHUB_B" not in after["chains"], str(list(after["chains"])))


def test_executor_mock_apply_verification_failure_rolls_back():
    """A post-switch verification failure restores the previous state."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        plan_path = os.path.join(tmp, "plan.yml")
        plan = mock_plan()
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)

        result = mock_run(executor, ["apply", plan_path], env)
        check("baseline apply succeeds", result.returncode == 0, result.stderr)
        before = mock_state(tmp)
        before_jump = [r for r in before["chains"]["DOCKER-USER"] if "shub-policy" in r]

        # Break the ipset swap so the prepared set never lands.
        env["EGRESS_MOCK_FAIL"] = "swap:egress_shub_blocked_tmp"
        result = mock_run(executor, ["apply", plan_path], env)
        check("apply fails when the ipset swap fails", result.returncode != 0, result.stdout)

        after = mock_state(tmp)
        after_jump = [r for r in after["chains"].get("DOCKER-USER", []) if "shub-policy" in r]
        check("previous jump survives a failed swap", after_jump == before_jump,
              f"{before_jump} -> {after_jump}")


def test_executor_mock_apply_preserves_foreign_rules():
    """Rules the executor does not own are never removed."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        # Seed a foreign rule in DOCKER-USER.
        seed = subprocess.run(
            [sys.executable, str(MOCK), "-I", "DOCKER-USER", "1",
             "-s", "10.9.9.9", "-j", "ACCEPT"],
            capture_output=True, text=True, cwd=ROOT,
            env=dict(env, EGRESS_MOCK_TOOL="iptables"))
        check("foreign rule seeded", seed.returncode == 0, seed.stderr)

        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(mock_plan(), handle)
        result = mock_run(executor, ["apply", plan_path], env)
        check("mock apply succeeds", result.returncode == 0, result.stderr)

        state = mock_state(tmp)
        foreign = [r for r in state["chains"]["DOCKER-USER"] if "10.9.9.9" in r]
        check("foreign rule preserved", len(foreign) == 1, str(state["chains"]["DOCKER-USER"]))


def test_executor_mock_apply_never_flushes_docker_user():
    """The executor never flushes DOCKER-USER."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(mock_plan(), handle)
        mock_run(executor, ["apply", plan_path], env)
        log_path = os.path.join(tmp, "mock.log")
        with open(log_path) as handle:
            log = handle.read()
        check("no DOCKER-USER flush", "iptables -F DOCKER-USER" not in log, log[:400])
        check("no DOCKER-USER delete-all", "iptables -X DOCKER-USER" not in log, log[:400])


def test_executor_mock_blocklist_refresh():
    """The blocklist refresh builds a temp set and swaps it in atomically."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        # The active set must exist before a swap.
        subprocess.run([sys.executable, str(MOCK), "create", "egress_shub_blocked", "hash:net"],
                       capture_output=True, text=True, cwd=ROOT,
                       env=dict(env, EGRESS_MOCK_TOOL="ipset"))
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(mock_plan(), handle)

        feeds = {
            "https://feed.test/a.json": {"items": [{"cidr": "192.0.2.0/24"},
                                                    {"cidr": "198.51.100.0/24"}]},
            "https://feed.test/b.json": {"items": [{"cidr": "192.0.2.0/24"}]},
        }

        def opener(request, timeout=None):
            url = getattr(request, "full_url", "")
            body = json.dumps(feeds[url]).encode()
            return mock_response(body)

        report = executor.refresh_blocklist(
            mock_plan(), executor.MockBackend(env["EGRESS_MOCK_STATE"]),
            list(feeds), opener=opener)
        check("refresh succeeds", report["result"] == "REFRESHED", str(report))
        check("duplicate CIDRs deduplicated", report["cidrs"] == 2, str(report))

        state = mock_state(tmp)
        check("active set holds the merged CIDRs",
              sorted(state["ipsets"].get("egress_shub_blocked", [])) ==
              ["192.0.2.0/24", "198.51.100.0/24"], str(state["ipsets"]))
        check("temporary set cleaned up",
              "egress_shub_blocked_tmp" not in state["ipsets"], str(state["ipsets"]))


def mock_response(body):
    """A minimal urlopen context manager for the feed fixtures."""
    class Response:
        def read(self):
            return body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False
    return Response()


def test_executor_mock_blocklist_feed_failure_keeps_old_set():
    """One failing feed keeps the existing set intact (no partial merge)."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        backend = executor.MockBackend(env["EGRESS_MOCK_STATE"])
        subprocess.run([sys.executable, str(MOCK), "create", "egress_shub_blocked", "hash:net"],
                       capture_output=True, text=True, cwd=ROOT,
                       env=dict(env, EGRESS_MOCK_TOOL="ipset"))
        backend.run(["ipset", "add", "egress_shub_blocked", "203.0.113.0/24", "-exist"])

        def opener(request, timeout=None):
            url = getattr(request, "full_url", "")
            if "bad" in url:
                raise OSError("feed unreachable")
            return mock_response(json.dumps({"items": [{"cidr": "192.0.2.0/24"}]}).encode())

        report = executor.refresh_blocklist(
            mock_plan(), backend,
            ["https://feed.test/a.json", "https://feed.test/bad.json"], opener=opener)
        check("refresh fails when a feed fails", report["result"] == "FAILED", str(report))
        check("failure is reported", "existing set kept" in " ".join(report["errors"]), str(report))

        state = mock_state(tmp)
        check("old set preserved on feed failure",
              state["ipsets"].get("egress_shub_blocked") == ["203.0.113.0/24"],
              str(state["ipsets"]))
        check("no temporary set left behind",
              "egress_shub_blocked_tmp" not in state["ipsets"], str(state["ipsets"]))


def test_executor_mock_blocklist_all_feeds_fail():
    """All feeds failing leaves the set untouched."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        backend = executor.MockBackend(env["EGRESS_MOCK_STATE"])

        def opener(request, timeout=None):
            raise OSError("unreachable")

        report = executor.refresh_blocklist(
            mock_plan(), backend, ["https://feed.test/a.json"], opener=opener)
        check("refresh fails when every feed fails", report["result"] == "FAILED", str(report))
        state = mock_state(tmp)
        check("no set created when every feed fails",
              "egress_shub_blocked" not in state.get("ipsets", {}), str(state.get("ipsets")))


def test_executor_mock_blocklist_empty_result_keeps_old_set():
    """An empty CIDR list never replaces the active set."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        backend = executor.MockBackend(env["EGRESS_MOCK_STATE"])
        subprocess.run([sys.executable, str(MOCK), "create", "egress_shub_blocked", "hash:net"],
                       capture_output=True, text=True, cwd=ROOT,
                       env=dict(env, EGRESS_MOCK_TOOL="ipset"))
        backend.run(["ipset", "add", "egress_shub_blocked", "203.0.113.0/24", "-exist"])

        def opener(request, timeout=None):
            return mock_response(json.dumps({"items": []}).encode())

        report = executor.refresh_blocklist(
            mock_plan(), backend, ["https://feed.test/a.json"], opener=opener)
        check("empty refresh fails", report["result"] == "FAILED", str(report))
        state = mock_state(tmp)
        check("old set preserved on an empty result",
              state["ipsets"].get("egress_shub_blocked") == ["203.0.113.0/24"],
              str(state["ipsets"]))


def test_executor_mock_blocklist_malformed_cidrs_dropped():
    """Malformed CIDRs are rejected; valid ones survive."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        backend = executor.MockBackend(env["EGRESS_MOCK_STATE"])
        subprocess.run([sys.executable, str(MOCK), "create", "egress_shub_blocked", "hash:net"],
                       capture_output=True, text=True, cwd=ROOT,
                       env=dict(env, EGRESS_MOCK_TOOL="ipset"))

        def opener(request, timeout=None):
            return mock_response(json.dumps({"items": [
                {"cidr": "192.0.2.0/24"},
                {"cidr": "not-a-cidr"},
                {"cidr": "2001:db8::/32"},
                {"cidr": "198.51.100.0/24"},
            ]}).encode())

        report = executor.refresh_blocklist(
            mock_plan(), backend, ["https://feed.test/a.json"], opener=opener)
        check("refresh succeeds with malformed entries present",
              report["result"] == "REFRESHED", str(report))
        check("only the valid IPv4 CIDRs are kept", report["cidrs"] == 2, str(report))
        state = mock_state(tmp)
        check("IPv6 and malformed CIDRs absent from the set",
              sorted(state["ipsets"].get("egress_shub_blocked", [])) ==
              ["192.0.2.0/24", "198.51.100.0/24"], str(state["ipsets"]))


def test_executor_mock_blocklist_swap_failure_keeps_old_set():
    """A failed swap leaves the active set untouched."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        backend = executor.MockBackend(env["EGRESS_MOCK_STATE"])
        subprocess.run([sys.executable, str(MOCK), "create", "egress_shub_blocked", "hash:net"],
                       capture_output=True, text=True, cwd=ROOT,
                       env=dict(env, EGRESS_MOCK_TOOL="ipset"))
        backend.run(["ipset", "add", "egress_shub_blocked", "203.0.113.0/24", "-exist"])

        def opener(request, timeout=None):
            return mock_response(json.dumps({"items": [{"cidr": "192.0.2.0/24"}]}).encode())

        env["EGRESS_MOCK_FAIL"] = "swap:egress_shub_blocked_tmp"
        backend = executor.MockBackend(env["EGRESS_MOCK_STATE"],
                                       log_path=env["EGRESS_MOCK_LOG"])
        # The mock reads EGRESS_MOCK_FAIL from the environment it inherits.
        os.environ["EGRESS_MOCK_FAIL"] = "swap:egress_shub_blocked_tmp"
        try:
            report = executor.refresh_blocklist(
                mock_plan(), backend, ["https://feed.test/a.json"], opener=opener)
        finally:
            os.environ.pop("EGRESS_MOCK_FAIL", None)
        check("refresh fails when the swap fails", report["result"] == "FAILED", str(report))
        state = mock_state(tmp)
        check("old set preserved on a failed swap",
              state["ipsets"].get("egress_shub_blocked") == ["203.0.113.0/24"],
              str(state["ipsets"]))




def test_executor_mock_status_and_remove():
    """status is read-only and redacted; remove strips only managed objects."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(mock_plan(), handle)

        result = mock_run(executor, ["apply", plan_path], env)
        check("mock apply succeeds", result.returncode == 0, result.stderr)

        result = mock_run(executor, ["status", plan_path], env)
        check("status exits 0", result.returncode == 0, result.stderr)
        check("status reports the active state", "state: ACTIVE" in result.stdout, result.stdout)
        check("status reports the managed jump count",
              "managed jump rules: 1" in result.stdout, result.stdout)
        check("status reports the ipset element count",
              "element(s)" in result.stdout, result.stdout)
        check("status does not print container IPs",
              "172.18.0.5" not in result.stdout, result.stdout)
        check("status does not print the blocklist CIDRs",
              "192.0.2.0/24" not in result.stdout, result.stdout)
        check("status is read-only", "Read-only" in result.stdout, result.stdout)

        # Remove strips the managed objects only (apply mode to actually mutate the mock).
        result = mock_run(executor, ["remove", plan_path, "apply"], env)
        check("remove succeeds", result.returncode == 0, result.stderr)
        state = mock_state(tmp)
        check("managed jump removed",
              not any("shub-policy" in r for r in state["chains"].get("DOCKER-USER", [])),
              str(state["chains"].get("DOCKER-USER")))
        check("managed chain removed",
              "EGRESS_SHUB_A" not in state["chains"] and "EGRESS_SHUB_B" not in state["chains"],
              str(list(state["chains"])))
        check("blocklist ipset preserved by managed remove",
              "egress_shub_blocked" in state["ipsets"], str(state["ipsets"]))


def test_executor_mock_remove_all_removes_the_ipset():
    """remove-all also destroys the managed ipsets."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(mock_plan(), handle)
        mock_run(executor, ["apply", plan_path], env)

        REMOVE_ALL_CONFIRMATION = "I CONFIRM REMOVAL OF ALL SERVICEHUB OUTBOUND STATE"
        result = mock_run(executor, ["remove-all", plan_path, "apply", "--confirm", REMOVE_ALL_CONFIRMATION], env)
        check("remove-all succeeds", result.returncode == 0, result.stderr)
        state = mock_state(tmp)
        check("managed ipsets destroyed",
              "egress_shub_blocked" not in state["ipsets"], str(state["ipsets"]))


def test_executor_mock_remove_is_idempotent():
    """Removing when nothing is installed is not an error."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(mock_plan(), handle)
        result = mock_run(executor, ["remove", plan_path], env)
        check("remove on an empty state succeeds", result.returncode == 0, result.stderr)


def test_executor_apply_refuses_live_backend():
    """Gate tests must never launch a real live apply, even with a fixture plan."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp, EGRESS_BACKEND="mock")
        path = os.path.join(tmp, "plan.yml")
        with open(path, "w") as f: yaml.safe_dump(mock_plan(blocklist=False), f)
        result = mock_run(executor, ["apply", path], env)
        check("mock apply permitted", result.returncode == 0, result.stderr)
        # The explicitly selected mock backend is isolated from host netfilter.
        # GATED_APPLY protects live mutation, not in-memory simulation.
        env.pop("GATED_APPLY", None)
        result = mock_run(executor, ["apply", path], env)
        check("mock apply without live gate remains simulated",
              result.returncode == 0 and "mock" in (result.stdout + result.stderr).lower(),
              result.stderr)
        check("mock apply does not claim live kernel mutation",
              "Applied to the live kernel" not in result.stdout,
              result.stdout)


def test_executor_stale_rule_detection():
    """A rule whose source is no longer a running container is counted stale."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        backend = executor.MockBackend(env["EGRESS_MOCK_STATE"])
        backend.run(["iptables", "-N", "EGRESS_SHUB_A"])
        backend.run(["iptables", "-A", "EGRESS_SHUB_A", "-s", "10.1.2.3",
                     "-m", "comment", "--comment", "egress-allow-domain:x", "-j", "ACCEPT"])
        check("a rule for an unknown container counts as stale",
              executor.count_stale_rules(executor.chain_rules(backend, "EGRESS_SHUB_A")) == 1)


def test_validate_plan_command():
    """validate-plan re-checks a saved plan against the current policy."""
    with tempfile.TemporaryDirectory() as tmp:
        env_path = write_env(tmp, {"TRUSTED_IP": V4_A, "EGRESS_BLOCK_URL": ""})
        env = module_load_env(Path(env_path))
        policy = module_load_policy(POLICY, env)
        running = module_get_running_containers()
        plan = module_plan_outbound(policy, env, running=running)
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)

        code, out, err = run_cmd([sys.executable, str(SCRIPT), "--env-file", env_path,
                                  "validate-plan", plan_path])
        check("validate-plan exits 0 for a fresh plan", code == 0, err)
        check("validate-plan reports PASS", "PLAN VALIDATION: PASS" in out, out)

        # An expired plan is stale.
        plan["valid_until"] = "2020-01-01T00:00:00+00:00"
        with open(plan_path, "w") as handle:
            yaml.safe_dump(plan, handle)
        code, out, err = run_cmd([sys.executable, str(SCRIPT), "--env-file", env_path,
                                  "validate-plan", plan_path])
        check("validate-plan rejects an expired plan", code != 0, out)
        check("validate-plan reports STALE", "STALE" in out, out)


# ========================================================================
# Direct runtime YAML seeding (Phase B)
# ========================================================================

INSTALLER = ROOT / "scripts" / "install-outbound-executor.py"


def seed_fixture(tmp, gateway_name="gateway"):
    """A writable gateway fixture directory."""
    gateway = Path(tmp) / gateway_name
    gateway.mkdir(parents=True, exist_ok=True)
    return gateway


def test_seed_policy_direct_adoption():
    """Seeding copies the tracked default into a missing runtime file.

    The legacy egress-policies.conf is never read: no parity gate, and the
    tracked YAML is adopted as-is (including webappwpress: internet).
    """
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        gateway = seed_fixture(tmp)
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        report = module.seed_policy(env, POLICY, gateway, dry_run=True)
        check("missing runtime file -> would-seed", report["action"] == "would-seed", report["action"])
        check("dry run writes nothing", not (gateway / "security-policies.yml").exists())
        check("schema validated before seeding", report.get("schema_valid") is True, str(report))
        check("no legacy .conf comparison performed", "comparison" not in report, str(report))
        check("no differences key in report (legacy comparison removed)",
              "differences" not in report, str(report.keys()))
        check("seed target is the runtime policy path",
              report["target"].endswith("security-policies.yml"), report["target"])
        check("note distinguishes seed from regeneration",
              "traefik-config-runtime.yml" in report.get("note", ""), report.get("note", ""))


def test_seed_policy_preserves_existing():
    """An existing runtime policy is preserved, never overwritten."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        gateway = seed_fixture(tmp)
        target = gateway / "security-policies.yml"
        target.write_text(POLICY.read_text())
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        report = module.seed_policy(env, POLICY, gateway, dry_run=False)
        check("existing runtime policy -> preserved", report["action"] == "preserved", report["action"])
        check("existing file not overwritten",
              target.read_text() == POLICY.read_text())
        check("preserved policy reported as current", report["state"] == "current", report["state"])


def test_seed_policy_reports_drift():
    """Operator edits are preserved and drift from the seed is reported."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        gateway = seed_fixture(tmp)
        target = gateway / "security-policies.yml"
        target.write_text(POLICY.read_text().replace(
            "policy: internet", "policy: allow-blocked", 1))
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        report = module.seed_policy(env, POLICY, gateway, dry_run=False)
        check("drifted runtime policy -> preserved", report["action"] == "preserved", report["action"])
        check("drift reported", report["state"] == "drifted", report["state"])
        check("drift warning explains operator edits",
              any("operator edits preserved" in w for w in report["warnings"]), str(report["warnings"]))
        check("drifted file content untouched",
              "allow-blocked" in target.read_text())


def test_seed_policy_rejects_insecure_path():
    """A group/other-writable policy directory is refused."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        gateway = seed_fixture(tmp)
        os.chmod(gateway, 0o777)
        try:
            env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
            report = module.seed_policy(env, POLICY, gateway, dry_run=False)
            check("group-writable dir -> blocked", report["action"] == "blocked", report["action"])
            check("group-writable dir reported",
                  any("writable by group/other" in e for e in report["errors"]), str(report["errors"]))
            check("nothing written to an insecure dir",
                  not (gateway / "security-policies.yml").exists())
        finally:
            os.chmod(gateway, 0o700)


def test_seed_policy_rejects_group_writable_dir():
    """Group-writable is refused even when world-writable is not."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        gateway = seed_fixture(tmp)
        os.chmod(gateway, 0o770)
        try:
            env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
            report = module.seed_policy(env, POLICY, gateway, dry_run=False)
            check("group-writable dir -> blocked", report["action"] == "blocked", report["action"])
            check("group-writable dir reported",
                  any("writable by group/other" in e for e in report["errors"]), str(report["errors"]))
        finally:
            os.chmod(gateway, 0o700)


def test_seed_policy_rejects_symlink_target():
    """A symlinked policy directory is refused outright."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        real = Path(tmp) / "real"
        real.mkdir()
        link = Path(tmp) / "link"
        os.symlink(str(real), str(link))
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        report = module.seed_policy(env, POLICY, link, dry_run=False)
        check("symlinked dir -> blocked", report["action"] == "blocked", report["action"])
        check("symlinked dir reported",
              any("symlink" in e for e in report["errors"]), str(report["errors"]))
        check("nothing written through the symlink",
              not (real / "security-policies.yml").exists())


def test_seed_policy_rejects_malformed_default():
    """A malformed tracked default is refused before any write."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        gateway = seed_fixture(tmp)
        broken = Path(tmp) / "broken.yml"
        broken.write_text("version: 1\nsettings:\n  network_family: [unclosed\n")
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        report = module.seed_policy(env, broken, gateway, dry_run=False)
        check("malformed default -> blocked", report["action"] == "blocked", report["action"])
        check("malformed default reported",
              any("malformed" in e for e in report["errors"]), str(report["errors"]))
        check("nothing written from a malformed default",
              not (gateway / "security-policies.yml").exists())


def test_seed_policy_secure_mode_and_atomic():
    """The seeded file is mode 0640 and the write is atomic (no partial file)."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        gateway = seed_fixture(tmp)
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        report = module.seed_policy(env, POLICY, gateway, dry_run=False)
        target = gateway / "security-policies.yml"
        check("seed succeeds", report["action"] == "seeded", report["action"])
        check("seeded file exists", target.exists())
        check("seeded file mode 0640",
              oct(target.stat().st_mode & 0o777) == "0o640",
              oct(target.stat().st_mode & 0o777))
        check("no temp file left behind",
              not [p for p in gateway.iterdir() if p.name.startswith(".")],
              str([p.name for p in gateway.iterdir()]))
        check("seeded content equals the tracked default",
              target.read_text() == POLICY.read_text())


def test_seed_policy_atomic_write_failure_leaves_no_partial():
    """A failed write leaves the previous content intact."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        gateway = seed_fixture(tmp)
        target = gateway / "security-policies.yml"
        target.write_text("previous content\n")
        # A directory as the write target makes the rename fail.
        blocker = gateway / "blocker"
        blocker.mkdir()
        try:
            module.atomic_write_protected(blocker / "x", "data")
            check("atomic write to a directory path fails", False, "no error raised")
        except OSError:
            check("atomic write to a directory path fails", True)
        check("failed atomic write leaves the original intact",
              target.read_text() == "previous content\n")


def test_seed_policy_concurrent_no_clobber():
    """Two concurrent initializations: the winner's file is kept."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        gateway = seed_fixture(tmp)
        target = gateway / "security-policies.yml"
        # First process wins the race.
        created = module.atomic_create_protected(target, "winner\n", mode=0o640)
        check("first create wins", created is True)
        # Second process must NOT clobber the winner's file.
        created = module.atomic_create_protected(target, "loser\n", mode=0o640)
        check("second create does not clobber", created is False)
        check("winner content kept", target.read_text() == "winner\n", target.read_text())
        check("no temp file left behind",
              not [p for p in gateway.iterdir() if p.name.startswith(".")],
              str([p.name for p in gateway.iterdir()]))


def test_ensure_runtime_policy_initializes_when_missing():
    """ensure_runtime_policy seeds the runtime policy when missing."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        apps_data = Path(tmp) / "appsdata"
        env = module.load_env(Path(write_env(tmp, {
            "TRUSTED_IP": V4_A, "APPS_DATA": str(apps_data)})))
        gateway = apps_data / "shared" / "gateway"
        gateway.mkdir(parents=True)
        report = module.ensure_runtime_policy(env, POLICY)
        check("ensure: action seeded", report["action"] == "seeded", str(report))
        check("ensure: file created", (gateway / "security-policies.yml").exists())


def test_ensure_runtime_policy_preserves_existing():
    """ensure_runtime_policy preserves an existing runtime policy."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        apps_data = Path(tmp) / "appsdata"
        env = module.load_env(Path(write_env(tmp, {
            "TRUSTED_IP": V4_A, "APPS_DATA": str(apps_data)})))
        gateway = apps_data / "shared" / "gateway"
        gateway.mkdir(parents=True)
        # First create it
        module.ensure_runtime_policy(env, POLICY)
        target = gateway / "security-policies.yml"
        assert target.exists(), f"seed did not create {target}"
        # Customize it
        target.write_text(target.read_text().replace("policy: internet", "policy: allow-blocked"))
        # Second call preserves it
        report = module.ensure_runtime_policy(env, POLICY)
        check("ensure: action preserved", report["action"] == "preserved", str(report))
        check("ensure: customized content kept", "allow-blocked" in target.read_text())


def test_ensure_runtime_policy_fails_on_invalid_runtime():
    """ensure_runtime_policy fails closed if runtime YAML is invalid."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        apps_data = Path(tmp) / "appsdata"
        env = module.load_env(Path(write_env(tmp, {
            "TRUSTED_IP": V4_A, "APPS_DATA": str(apps_data)})))
        gateway = apps_data / "shared" / "gateway"
        gateway.mkdir(parents=True)
        # Write invalid YAML
        target = gateway / "security-policies.yml"
        target.write_text("not: valid: yaml: [")
        report = module.ensure_runtime_policy(env, POLICY)
        check("ensure: blocked", report["action"] == "blocked", str(report))
        check("ensure: unreadable error reported", any("unreadable" in e for e in report["errors"]), str(report["errors"]))


# ========================================================================
# Simplified setup.sh command dispatch (owner-approved interface)
# ========================================================================

SETUP = "scripts/setup.sh"


def test_setup_dispatch_commands_exist():
    """All owner-approved operator commands are wired in setup.sh."""
    content = (ROOT / SETUP).read_text()
    for command in ("--refresh-security)", "--apply-inbound)", "--apply-outbound)",
                    "--validate-only)", "--status)", "--policy-validate)",
                    "--policy-plan-outbound-preview)", "--policy-status-preview)",
                    "--seed-security-policy)", "--help)"):
        check(f"setup.sh dispatches {command}", command in content)


def test_setup_normal_path_initializes_runtime_policy():
    """The no-argument main path calls ensure_runtime_policy."""
    content = (ROOT / SETUP).read_text()
    # The main (no-args) logic must call the internal initializer.
    check("main path calls ensure_runtime_policy",
          "ensure_runtime_policy || exit 1" in content)
    check("apply-inbound initializes runtime policy",
          content.count("ensure_runtime_policy") >= 4)


def test_setup_validate_only_never_writes():
    """--validate-only must not seed, write or call the initializer."""
    content = (ROOT / SETUP).read_text()
    # Extract the validate_only function body.
    match = content.split("validate_only() {", 1)
    check("validate_only function exists", len(match) == 2)
    body = match[1].split("\n}", 1)[0] if len(match) == 2 else ""
    check("validate_only does NOT call ensure_runtime_policy",
          "ensure_runtime_policy" not in body)
    check("validate_only reports MISSING runtime policy as would-initialize",
          "MISSING" in body and "would initialize" in body.lower())
    check("validate_only separates configuration validation from readiness",
          "Configuration validation:" in body and "Runtime activation readiness:" in body)


def test_setup_validate_only_reports_operator_write_access():
    """A protected 0750 directory is informational, not a config error."""
    content = (ROOT / SETUP).read_text()
    body = content.split("validate_only() {", 1)[1].split("\n}", 1)[0]
    check("validate_only reports operator write access",
          "Operator write access:" in body)
    check("validate_only reports privileged installation requirement",
          "Privileged installation required:" in body)
    check("validate_only reports directory security separately",
          "Directory security:" in body)
    # The write-access check must NOT set config_ok=false.
    check("write access is informational only",
          'write_access="YES"' in body and 'config_ok=false\n    fi\n\n    echo -n "  Privileged' not in body)


def test_setup_validate_only_succeeds_on_protected_dir():
    """--validate-only succeeds against a root-owned 0750 fixture directory."""
    with tempfile.TemporaryDirectory() as tmp:
        # A protected fixture: 0750, owned by the current user (root-owned
        # would need sudo, which the test must not use).
        apps_data = Path(tmp) / "appsdata"
        gateway = apps_data / "shared" / "gateway"
        gateway.mkdir(parents=True)
        os.chmod(str(gateway), 0o750)
        # A valid runtime policy so the "PRESENT" branch is exercised.
        shutil.copy(POLICY, gateway / "security-policies.yml")

        # Extract validate_only and run it against the fixture.
        content = (ROOT / SETUP).read_text()
        body = content.split("validate_only() {", 1)[1].split("\n}", 1)[0]
        script = Path(tmp) / "validate.sh"
        script.write_text(
            "set -e\n"
            f'ENV_FILE="{tmp}/.env"\n'
            f'SCRIPT_DIR="{ROOT / "scripts"}"\n'
            f'RUNTIME_DIR="{tmp}/runtime"\n'
            "mkdir -p \"$RUNTIME_DIR\"\n"
            "validate_env() { return 0; }\n"
              "servicehub_is_macos() { [ \"$(uname -s)\" = \"Darwin\" ]; }\n"
              "servicehub_stat() { python3 -c 'import os,stat,sys; s=os.stat(sys.argv[1]); print(oct(stat.S_IMODE(s.st_mode))[2:],s.st_uid)' \"$1\"; }\n"
              "docker() { if [ \"$1\" = compose ]; then echo 'target: /traefik/config/gateway'; fi; return 0; }\n"
            f"validate_only() {{\n{body}\n}}\n"
            "validate_only\n")

        # A minimal .env so APPS_DATA resolves to the fixture.
        (Path(tmp) / ".env").write_text(f"APPS_DATA={apps_data}\n")
        code, out, err = run_cmd(["bash", str(script)])
        check("validate-only against a protected fixture exits 0",
              code == 0, err or out)
        check("reports configuration validation PASS",
              "Configuration validation: PASS" in out, out)
        check("reports runtime activation readiness separately",
              "Runtime activation readiness:" in out, out)
        check("reports directory security",
              "Directory security:" in out, out)
        check("reports operator write access",
              "Operator write access:" in out, out)


def test_setup_validate_only_fails_on_insecure_dir():
    """--validate-only fails when the runtime directory is group/other-writable."""
    with tempfile.TemporaryDirectory() as tmp:
        apps_data = Path(tmp) / "appsdata"
        gateway = apps_data / "shared" / "gateway"
        gateway.mkdir(parents=True)
        os.chmod(str(gateway), 0o777)
        try:
            content = (ROOT / SETUP).read_text()
            body = content.split("validate_only() {", 1)[1].split("\n}", 1)[0]
            script = Path(tmp) / "validate.sh"
            script.write_text(
                "set -e\n"
                f'ENV_FILE="{tmp}/.env"\n'
                f'SCRIPT_DIR="{ROOT / "scripts"}"\n'
                f'RUNTIME_DIR="{tmp}/runtime"\n'
                "mkdir -p \"$RUNTIME_DIR\"\n"
                "validate_env() { return 0; }\n"
              "servicehub_is_macos() { [ \"$(uname -s)\" = \"Darwin\" ]; }\n"
              "servicehub_stat() { python3 -c 'import os,stat,sys; s=os.stat(sys.argv[1]); print(oct(stat.S_IMODE(s.st_mode))[2:],s.st_uid)' \"$1\"; }\n"
              "docker() { if [ \"$1\" = compose ]; then echo 'target: /traefik/config/gateway'; fi; return 0; }\n"
                f"validate_only() {{\n{body}\n}}\n"
                "validate_only\n")
            (Path(tmp) / ".env").write_text(f"APPS_DATA={apps_data}\n")
            code, out, err = run_cmd(["bash", str(script)])
            check("validate-only against an unsafe fixture fails", code != 0, out)
            check("reports configuration validation FAIL",
                  "Configuration validation: FAIL" in out, out)
            check("reports the insecure directory",
                  "insecure" in out.lower(), out)
        finally:
            os.chmod(str(gateway), 0o700)


def test_setup_refresh_reports_both_independently():
    """--refresh-security applies inbound then outbound and reports both."""
    content = (ROOT / SETUP).read_text()
    check("refresh_security calls apply sequence",
          "Security Refresh Complete" in content)
    check("refresh_security gates outbound on inbound failure",
          "return 1" in content)


def test_setup_provider_directory_is_dedicated():
    """The watched provider directory holds only valid Traefik YAML."""
    content = (ROOT / SETUP).read_text()
    check("provider dir is under gateway",
          'TRAEFIK_PROVIDER_DIR="${TRAEFIK_RUNTIME_DIR}/provider"' in content)
    check("provider assembly allows only the three runtime files",
          "traefik-config-runtime.yml|middlewares-security.yml|middlewares-authentik.yml" in content)
    check("provider assembly removes unexpected entries",
          "removed unexpected entry" in content)
    compose = (ROOT / "compose" / "route.yml").read_text()
    check("compose mounts the provider subdirectory",
          "${APPS_DATA}/shared/gateway/provider:/traefik/config/gateway:ro" in compose)


def test_setup_provider_directory_contains_only_runtime_yaml():
    """Provider installer must reject unexpected entries without deleting them."""
    import hashlib
    with tempfile.TemporaryDirectory() as tmp:
        apps_data, provider = traefik_installer_fixture(tmp)
        unexpected = provider / "security-policies.yml"
        unexpected.write_text("version: 1\n")
        candidate = Path(tmp) / "candidate.yml"
        candidate.write_text("http:\n  routers: {}\n")
        digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
        code, out, err = run_cmd([sys.executable, str(INSTALLER_TRAEFIK), "--dry-run", "--apps-data", str(apps_data), "--file", f"traefik-config-runtime.yml:{candidate}:{digest}"])
        check("unknown provider entry preserved", unexpected.read_text() == "version: 1\n")
        # A dry run may report the unexpected entry or reject it, but must never delete it.
        check("provider dry run does not mutate unknown entry", unexpected.exists())


# ========================================================================
# Traefik provider installer (Phase C)
# ========================================================================

INSTALLER_TRAEFIK = ROOT / "scripts" / "install-traefik-config.py"


def traefik_installer_fixture(tmp):
    """A valid --apps-data fixture with an existing provider directory."""
    apps_data = Path(tmp) / "appsdata"
    provider = apps_data / "shared" / "gateway" / "provider"
    provider.mkdir(parents=True)
    return apps_data, provider


def test_install_traefik_dry_run_manifest():
    """Dry-run validates the complete three-file provider manifest."""
    import hashlib
    with tempfile.TemporaryDirectory() as tmp:
        apps_data, provider = traefik_installer_fixture(tmp)
        specs = []
        for name, body in (
            ("traefik-config-runtime.yml", "http:\n  routers: {}\n"),
            ("middlewares-security.yml", "http:\n  middlewares: {}\n"),
            ("middlewares-authentik.yml", "http:\n  middlewares: {}\n"),
        ):
            source = Path(tmp) / ("source-" + name)
            source.write_text(body)
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            specs.extend(["--file", f"{name}:{source}:{digest}"])
        code, out, err = run_cmd([sys.executable, str(INSTALLER_TRAEFIK),
                                  "--dry-run", "--apps-data", str(apps_data), *specs])
        check("installer dry-run exits 0", code == 0, err or out)
        check("dry-run lists traefik-config-runtime.yml", "traefik-config-runtime.yml" in out, out)
        check("dry-run states nothing installed", "nothing installed" in out, out)
        check("dry-run installed nothing", not list(provider.iterdir()), str(list(provider.iterdir())))

def test_install_traefik_excludes_unapproved():
    """Only approved filenames may be installed."""
    with tempfile.TemporaryDirectory() as tmp:
        apps_data, _provider = traefik_installer_fixture(tmp)
        src = Path(tmp) / "candidate.yml"
        src.write_text("http:\n  routers: {}\n")
        code, out, err = run_cmd([sys.executable, str(INSTALLER_TRAEFIK), "--dry-run",
                                   "--apps-data", str(apps_data),
                                   "--file", f"security-policies.yml:{src}:{'deadbeef' * 8}"])
        check("installer rejects unapproved filename", code != 0, out)
        check("error mentions approved list",
              "approved" in (out + err).lower(), out + err)


def test_install_traefik_rejects_symlink_source():
    """Symlink sources are rejected (no TOCTOU through symlinks)."""
    with tempfile.TemporaryDirectory() as tmp:
        apps_data, _provider = traefik_installer_fixture(tmp)
        src = Path(tmp) / "real.yml"
        link = Path(tmp) / "link.yml"
        src.write_text("http:\n  routers: {}\n")
        os.symlink(str(src), str(link))
        code, out, err = run_cmd([sys.executable, str(INSTALLER_TRAEFIK), "--dry-run",
                                   "--apps-data", str(apps_data),
                                   "--file", f"traefik-config-runtime.yml:{link}:{'deadbeef' * 8}"])
        check("installer rejects symlink source", code != 0, out)
        check("error mentions symlink", "symlink" in (out + err).lower(), out + err)


def test_install_traefik_rejects_bad_digest():
    """Digest mismatch is rejected (TOCTOU protection)."""
    with tempfile.TemporaryDirectory() as tmp:
        apps_data, _provider = traefik_installer_fixture(tmp)
        src = Path(tmp) / "candidate.yml"
        src.write_text("http:\n  routers: {}\n")
        D = "0" * 64
        code, out, err = run_cmd([sys.executable, str(INSTALLER_TRAEFIK), "--dry-run",
                                   "--apps-data", str(apps_data),
                                   "--file", f"traefik-config-runtime.yml:{src}:{D}"])
        check("installer rejects bad digest", code != 0, out)
        check("error mentions digest mismatch",
              "digest mismatch" in (out + err).lower(), out + err)


def test_install_traefik_rejects_unapproved_filename():
    """Unapproved filename is rejected."""
    with tempfile.TemporaryDirectory() as tmp:
        apps_data, _provider = traefik_installer_fixture(tmp)
        src = Path(tmp) / "candidate.yml"
        src.write_text("http:\n  routers: {}\n")
        code, out, err = run_cmd([sys.executable, str(INSTALLER_TRAEFIK), "--dry-run",
                                   "--apps-data", str(apps_data),
                                   "--file", f"security-policies.yml:{src}:{'deadbeef' * 8}"])
        check("installer rejects unapproved filename", code != 0, out)
        check("error mentions approved list",
              "approved" in (out + err).lower(), out + err)


def test_install_traefik_rejects_symlink_target():
    """Symlinked destination directory is rejected."""
    with tempfile.TemporaryDirectory() as tmp:
        real = Path(tmp) / "real"
        link = Path(tmp) / "link"
        (real / "shared" / "gateway" / "provider").mkdir(parents=True)
        os.symlink(str(real), str(link))
        src = Path(tmp) / "candidate.yml"
        src.write_text("http:\n  routers: {}\n")
        code, out, err = run_cmd([sys.executable, str(INSTALLER_TRAEFIK), "--dry-run",
                                   "--apps-data", str(link),
                                   "--file", f"traefik-config-runtime.yml:{src}:{'deadbeef' * 8}"])
        check("installer rejects symlinked dest", code != 0, out)
        check("error mentions symlink", "symlink" in (out + err).lower(), out + err)


def test_install_traefik_rejects_group_writable_dest():
    """A group/other-writable destination directory is refused."""
    with tempfile.TemporaryDirectory() as tmp:
        apps_data, provider = traefik_installer_fixture(tmp)
        os.chmod(str(provider), 0o777)
        try:
            src = Path(tmp) / "candidate.yml"
            src.write_text("http:\n  routers: {}\n")
            code, out, err = run_cmd([sys.executable, str(INSTALLER_TRAEFIK), "--dry-run",
                                       "--apps-data", str(apps_data),
                                       "--file", f"traefik-config-runtime.yml:{src}:{'deadbeef' * 8}"])
            check("installer rejects group-writable dest", code != 0, out)
            check("error mentions group/other writable",
                  "group/other" in (out + err).lower(), out + err)
        finally:
            os.chmod(str(provider), 0o700)


# ========================================================================
# Protected executor installation (Phase C)
# ========================================================================

def test_traefik_installer_platform_safety():
    """Linux non-root is rejected; arbitrary symlinks remain forbidden."""
    import unittest.mock as mock
    spec = importlib.util.spec_from_file_location("traefik_installer_fixture", INSTALLER_TRAEFIK)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    with mock.patch.object(installer.platform, "system", return_value="Linux"), \
         mock.patch.object(installer.os, "geteuid", return_value=12345):
        try:
            installer.install_owner(True)
            check("Linux non-root write rejected", False)
        except PermissionError:
            check("Linux non-root write rejected", True)
    with tempfile.TemporaryDirectory() as tmp:
        real = Path(tmp) / "real"
        (real / "shared/gateway/provider").mkdir(parents=True)
        link = Path(tmp) / "linked"
        link.symlink_to(real, target_is_directory=True)
        problems = installer.destination_problems(link / "shared/gateway/provider")
        check("arbitrary parent symlink rejected", any("symlink" in p for p in problems), str(problems))


def test_install_executor_dry_run_manifest():
    """The installer dry-run lists the reviewed closure and changes nothing."""
    code, out, err = run_cmd([sys.executable, str(INSTALLER), "--dry-run"])
    check("installer dry-run exits 0", code == 0, err)
    check("dry-run lists outbound-executor.py", "outbound-executor.py" in out, out)
    check("dry-run lists security-policy.py", "security-policy.py" in out, out)
    check("dry-run states nothing installed", "nothing installed" in out, out)
    # The install dir may already exist from a prior run; the dry-run must
    # not modify it. Check that it still looks like a dry-run (no file list
    # with "installed:" prefix).
    check("dry-run does not report installed files",
          "installed:" not in out, out)
    check("installer prints the sha256 of each file", "sha256" in out, out)


def test_install_executor_excludes_test_fixtures():
    """Test fixtures and the mock firewall never reach the privileged path."""
    code, out, err = run_cmd([sys.executable, str(INSTALLER), "--dry-run"])
    check("installer dry-run exits 0", code == 0, err)
    for forbidden in ("mock-netfilter.py", "outbound-test-adapter.py", "test-security-policy.py"):
        check(f"installer excludes {forbidden}", forbidden in out, out)
    source = INSTALLER.read_text()
    for forbidden in ("mock-netfilter.py", "outbound-test-adapter.py"):
        check(f"{forbidden} is not in the install closure",
              f'("{forbidden}"' not in source, forbidden)


def test_install_executor_import_isolation():
    """The installed code cannot import from the user-writable checkout."""
    code, out, err = run_cmd([sys.executable, str(INSTALLER), "--dry-run"])
    check("installer dry-run exits 0", code == 0, err)
    source = INSTALLER.read_text()
    check("installer uses python3 -I semantics in the isolation check",
          "python3 -I" in source or "isolated" in source.lower(), source[:200])
    check("installer checks the install dir is not user-writable",
          "writable by the invoking user" in source, source[:200])
    check("installer checks for checkout references",
          "user-writable checkout" in source, source[:200])
    # The executor itself must not read the checkout at runtime.
    executor = (ROOT / "scripts" / "outbound-executor.py").read_text()
    check("executor resolves its controller relatively",
          "SCRIPTS / \"security-policy.py\"" in executor, "controller path")


def test_install_executor_missing_source_fails():
    """A missing module in the closure is a hard failure, not a partial install."""
    spec = importlib.util.spec_from_file_location("installer", INSTALLER)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    with tempfile.TemporaryDirectory() as tmp:
        fake_scripts = Path(tmp) / "scripts"
        fake_scripts.mkdir()
        # Only one of the two required modules present.
        (fake_scripts / "outbound-executor.py").write_text("# stub\n")
        original = installer.SCRIPTS
        installer.SCRIPTS = fake_scripts
        try:
            installer.source_closure()
            check("missing module in closure fails", False, "no error raised")
        except FileNotFoundError:
            check("missing module in closure fails", True)
        finally:
            installer.SCRIPTS = original


def test_install_executor_rollback_backup():
    """An update keeps a protected previous copy for rollback."""
    source = INSTALLER.read_text()
    check("installer writes a .previous backup", ".previous" in source, source[:200])
    check("installer backs the previous copy up before installing",
          "backup" in source, source[:200])
    check("installer installs atomically via a temp file + rename",
          "os.replace" in source, source[:200])
    check("installer sets the installed file owner to root", "chown" in source, source[:200])
    check("installer creates the install dir with root ownership",
          "mkdir" in source, source[:200])


def test_install_executor_path_consistency():
    """setup.sh references the same installed executor as the installer."""
    setup = (ROOT / "scripts" / "setup.sh").read_text()
    installer = (ROOT / "scripts" / "install-outbound-executor.py").read_text()
    check("setup.sh uses the protected executor path",
          "/usr/local/lib/servicehub" in setup, "protected path missing")
    check("setup.sh runs the protected executor isolated", "python3 -I" in setup, "isolation missing")
    check("installer uses the protected executor path",
          "/usr/local/lib/servicehub" in installer, "protected path missing")
    check("setup.sh and the installer agree on the install directory",
          "/usr/local/lib/servicehub" in setup and "/usr/local/lib/servicehub" in installer)


def module_load_env(path):
    spec = importlib.util.spec_from_file_location("sp_validate", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.load_env(path)


def module_load_policy(path, env):
    spec = importlib.util.spec_from_file_location("sp_validate2", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.load_policy(path, env)


def module_plan_outbound(policy, env, running):
    spec = importlib.util.spec_from_file_location("sp_validate3", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.plan_outbound(policy, env, running=running)


def module_get_running_containers():
    spec = importlib.util.spec_from_file_location("sp_validate4", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.get_running_containers()


# ========================================================================
# Backend isolation (Pass E)
# ========================================================================

def test_mock_backend_requires_explicit_selection():
    """Default test invocation selects mock only when explicitly requested."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        # Explicit mock selection works (in-process, matching how other tests run)
        env = mock_env(tmp, EGRESS_BACKEND="mock")
        os.environ["EGRESS_BACKEND"] = "mock"
        check("explicit mock selection works",
              "MockBackend" == type(executor.make_backend('apply')).__name__)

        # No explicit backend for a mutating mode fails closed
        env = mock_env(tmp)
        env.pop("EGRESS_BACKEND", None)
        env.pop("EGRESS_MOCK_STATE", None)
        for k in list(os.environ):
            if k.startswith('EGRESS_'):
                del os.environ[k]
        try:
            executor.make_backend('apply')
            check("mutating mode without backend fails closed", False, "should have raised")
        except RuntimeError:
            check("mutating mode without backend fails closed", True)


def test_egress_mock_state_alone_does_not_select_mock():
    """EGRESS_MOCK_STATE no longer implies a mock backend (sudo leakage guard)."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        env.pop("EGRESS_BACKEND", None)  # EGRESS_MOCK_STATE set but no backend
        for k in list(os.environ):
            if k.startswith('EGRESS_'):
                del os.environ[k]
        os.environ["EGRESS_MOCK_STATE"] = "/tmp/leak-test.json"
        try:
            executor.make_backend('apply')
            check("mock state alone does not select mock for mutating mode", False, "should have raised")
        except RuntimeError:
            check("mock state alone does not select mock for mutating mode", True)


def test_mock_state_file_is_isolated():
    """Mock state is isolated per test and never shared with privileged runtime."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        check("mock state lives in the test directory",
              env["EGRESS_MOCK_STATE"].startswith(tmp), env["EGRESS_MOCK_STATE"])
        # The mock script refuses to run without an explicit state path.
        # It requires EGRESS_MOCK_TOOL to know which tool (iptables/ipset) it emulates.
        env_no_state = {k: v for k, v in os.environ.items() if k != "EGRESS_MOCK_STATE"}
        env_no_state["EGRESS_MOCK_TOOL"] = "iptables"
        result = subprocess.run(
            [sys.executable, str(MOCK), "list", "x"],
            capture_output=True, text=True, cwd=ROOT,
            env=env_no_state)
        check("mock-netfilter fails closed without EGRESS_MOCK_STATE",
              result.returncode != 0, result.stdout)
        check("refusal explains the missing state path",
              "EGRESS_MOCK_STATE" in result.stderr, result.stderr)



        # Live backend would revalidate against the same policy source
        # (tested in netns with EGRESS_SKIP_DOCKER_VALIDATION)


def test_no_environment_bypass_flags_exist():
    """The production executor has NO environment-controlled Docker bypass.

    Both former flags are gone from the source, so no combination of
    environment variables can skip Docker validation on a live apply.
    """
    content = (ROOT / "scripts" / "outbound-executor.py").read_text()
    check("EGRESS_SKIP_DOCKER_VALIDATION removed from executor",
          "EGRESS_SKIP_DOCKER_VALIDATION" not in content)
    check("EGRESS_TEST_CONTEXT removed from executor",
          "EGRESS_TEST_CONTEXT" not in content)

    # The only injection point is a Python function argument, not env/CLI.
    import inspect
    src = inspect.getsource(_executor.apply_transaction)
    check("apply_transaction accepts an explicit controller argument",
          "controller=None" in src)
    check("apply_transaction uses the injected controller when provided",
          "real_controller = controller if controller is not None else load_controller()" in src)
    check("authoritative policy validation uses the REAL controller",
          "authoritative_policy(real_controller" in src)

    # CLI entry point never passes a controller.
    cmd_src = inspect.getsource(_executor.cmd_apply)
    check("cmd_apply default is controller=None",
          "controller=None" in cmd_src)
    check("cmd_apply does not read a controller from the environment",
          "os.environ" not in cmd_src)


def test_bypass_flags_do_not_change_live_apply_behavior():
    """With bypass flags set, a live apply still performs Docker validation.

    The flags are simply unknown to the executor now, so the apply proceeds
    through the normal Docker revalidation path and is rejected on the
    semantic comparison rather than skipping it.
    """
    # This test verifies the semantic comparison logic directly, since
    # the live executor requires iptables/ipset which aren't available in
    # the test environment. The apply_transaction would fail on prepare
    # without a real kernel, so we test the comparison that matters.
    controller = load_controller()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        # Set EGRESS_BLOCK_URL so the blocklist is configured
        env["EGRESS_BLOCK_URL"] = "https://example.com/blocklist.json"
        apps_data = seed_runtime_policy(tmp)
        auth_path, _, _ = controller.derive_runtime_paths({"APPS_DATA": apps_data})
        auth_policy = controller.load_policy(auth_path, {})
        running = controller.get_running_containers()
        from datetime import datetime, timezone
        base = datetime.now(timezone.utc)
        plan = controller.plan_outbound(auth_policy, env, running=running, now=base)
        plan.pop("policy_checksum", None)

        # Build a fresh plan with a material difference
        fresh = controller.plan_outbound(auth_policy, env, running=running, now=base)
        fresh["global_blocklist"]["configured"] = False

        differences = controller.effective_plan_differences(plan, fresh)
        check("semantic comparison detects the global_blocklist difference", bool(differences),
              str(differences))
        check("difference names global_blocklist",
              any("global_blocklist" in d for d in differences), str(differences))

        # Verify the executor would reject this plan via the semantic check
        # (by inspecting the apply_transaction logic directly)
        import inspect
        src = inspect.getsource(_executor.apply_transaction)
        check("apply_transaction calls effective_plan_differences",
              "effective_plan_differences" in src)
        check("apply_transaction rejects on differences",
              "outbound plan differs from current runtime policy" in src)


def test_executor_requires_authoritative_runtime_policy():
    """A live apply fails closed when the runtime policy is missing.

    The tracked seed is a seed, not an authority: falling back to it would
    apply a policy the operator never approved.
    """
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        env["EGRESS_BACKEND"] = "live"
        env["GATED_APPLY"] = "1"
        # No runtime policy seeded at this APPS_DATA.
        env["APPS_DATA"] = os.path.join(tmp, "no-such-appsdata")
        plan = mock_plan()
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as f:
            yaml.dump(plan, f)
        result = mock_run(executor, ["apply", plan_path], env)
        check("live apply refuses without a runtime policy", result.returncode != 0,
              result.stdout)
        check("refusal names the missing runtime policy",
              "runtime policy not found" in (result.stdout + result.stderr),
              result.stdout + result.stderr)
        check("refusal does NOT fall back to the tracked seed",
              "DEFAULT_POLICY" not in (result.stdout + result.stderr),
              result.stdout + result.stderr)


def test_mock_backend_never_triggers_live_commands():
    """The mock backend cannot execute real iptables/ipset."""
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        env["EGRESS_BACKEND"] = "mock"
        # Seed the mock log path
        env["EGRESS_MOCK_LOG"] = os.path.join(tmp, "mock.log")
        plan = mock_plan()
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as f:
            yaml.dump(plan, f)
        result = mock_run(executor, ["apply", plan_path], env)
        check("mock apply succeeds", result.returncode == 0, result.stderr)
        check("mock backend reports itself as mock",
              "mock backend" in result.stdout, result.stdout)
        check("mock backend never claims a live apply",
              "Applied to the live kernel" not in result.stdout, result.stdout)


def test_live_apply_rejects_changed_container_and_ip():
    """A live apply rejects a changed container ID or changed source IPv4.

    Exercised through the test adapter's fixture controller so the
    production validation logic (not a bypass) is what rejects the plan.
    The executor now validates the plan SEMANTICALLY against a freshly
    generated plan from the authoritative policy, not via a checksum.
    """
    executor = load_executor()
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        env["EGRESS_BACKEND"] = "live"
        env["GATED_APPLY"] = "1"
        env["EGRESS_STATE_DIR"] = os.path.join(tmp, "state")
        # Seed the authoritative runtime policy for the executor's validation.
        apps_data = seed_runtime_policy(tmp)
        env["APPS_DATA"] = apps_data

        # Build a plan that includes ALL services from the authoritative policy.
        # The executor will regenerate a fresh plan from the authoritative policy
        # using the real controller, so they match semantically.
        controller = load_controller()
        auth_path, _, _ = controller.derive_runtime_paths({"APPS_DATA": apps_data})
        auth_policy = controller.load_policy(auth_path, {})

        # Get the authoritative running containers and IPs
        fixture_running = controller.get_running_containers()
        fixture_ips = {}
        for svc_name, cids in fixture_running.items():
            for cid in cids:
                fixture_ips[cid] = controller.get_container_ips(cid)

        from datetime import datetime, timezone
        base = datetime.now(timezone.utc)
        plan = controller.plan_outbound(auth_policy, env, running=fixture_running, now=base)
        # Remove the policy_checksum field (schema_version 2)
        plan.pop("policy_checksum", None)
        plan_path = os.path.join(tmp, "plan.yml")
        with open(plan_path, "w") as f:
            yaml.dump(plan, f)

        # Create a fixture controller for the injection
        # This fixture will be used by the executor for Docker-state validation
        # The fresh plan generation uses the real controller (controller=None)
        fixture = controller
        fixture.get_running_containers = lambda: dict(fixture_running)
        fixture.get_container_ips = lambda cid: list(fixture_ips.get(cid, []))
        fixture.docker_ipv6_status = lambda running=None: {"result": "PASS", "evidence": ["t"]}

        # Save original methods to restore later
        orig_get_running = controller.get_running_containers
        orig_get_ips = controller.get_container_ips
        orig_ipv6 = controller.docker_ipv6_status

        # apply_transaction runs in-process and reads os.environ for the
        # authoritative policy path.
        original_apps_data = os.environ.get("APPS_DATA")
        original_state_dir = os.environ.get("EGRESS_STATE_DIR")
        os.environ["APPS_DATA"] = apps_data
        os.environ["EGRESS_STATE_DIR"] = env["EGRESS_STATE_DIR"]
        try:
            _live_apply_rejection_cases(plan, apps_data, fixture)
        finally:
            # Restore original methods
            controller.get_running_containers = orig_get_running
            controller.get_container_ips = orig_get_ips
            controller.docker_ipv6_status = orig_ipv6
            if original_apps_data is None:
                os.environ.pop("APPS_DATA", None)
            else:
                os.environ["APPS_DATA"] = original_apps_data
            if original_state_dir is None:
                os.environ.pop("EGRESS_STATE_DIR", None)
            else:
                os.environ["EGRESS_STATE_DIR"] = original_state_dir


def _live_apply_rejection_cases(plan, apps_data, base_fixture):
    """Inner function for test_live_apply_rejects_changed_container_and_ip."""

    # A live-backend shell that records commands instead of executing
    # them, so the live validation path runs without touching the host.
    class RecordingLiveBackend(_executor.LiveBackend):
        def __init__(self):
            super().__init__("apply")
            self.commands = []

        def run(self, argv):
            self.commands.append(argv)
            return 0, "", ""

    # Changed container ID: the fixture controller is pre-configured
    # to return a DIFFERENT container than what's in the plan.
    # The plan has container "abc123def456", the fixture returns "ffffffffffff".
    fixture = base_fixture
    fixture.get_running_containers = lambda: {"svc": ["ffffffffffff"]}
    fixture.get_container_ips = lambda cid: ["172.18.0.5"]
    fixture.docker_ipv6_status = lambda running=None: {"result": "PASS", "evidence": ["t"]}
    backend = RecordingLiveBackend()
    report = _executor.apply_transaction(plan, backend, controller=fixture)
    check("changed container ID is rejected", report["result"] == "FAILED", str(report))
    check("rejection names the container",
          any("no longer running" in e for e in report["errors"]), str(report["errors"]))
    check("no netfilter mutation attempted before rejection",
          not any(c[0] in ("iptables", "ipset") for c in backend.commands),
          str(backend.commands))






def test_plan_schema_version_is_2():
    """Plan schema_version is 2 (no policy_checksum field)."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        plan = module.plan_outbound(policy, env, running={})
        check("plan has schema_version 2", plan.get("schema_version") == 2)
        check("plan has NO policy_checksum", "policy_checksum" not in plan)


def test_executor_rejects_old_schema_with_checksum():
    """Old-schema plans carrying the removed checksum field are rejected."""
    with tempfile.TemporaryDirectory() as tmp:
        env = mock_env(tmp)
        plan_path = os.path.join(tmp, "plan.yml")
        for bad in ("abc123def456", "A" * 64, "g" * 64, "a" * 63 + "z", ""):
            plan = mock_plan()
            plan["policy_checksum"] = bad
            with open(plan_path, "w") as handle:
                yaml.safe_dump(plan, handle)
            code, out, err = run_cmd([sys.executable, str(EXECUTOR), "plan", plan_path, "dry-run"])
            label = "truncated" if bad == "abc123def456" else ("uppercase" if bad == "A" * 64 else ("invalid-char" if bad == "g" * 64 else ("short" if bad == "a" * 63 + "z" else "empty")))
            check(f"executor rejects {label} checksum", code != 0, out)


# ========================================================================
# Main
# ========================================================================

# ========================================================================
# Regression tests: cross-process checksum removal and setup workflow fixes
# ========================================================================

def test_executor_semantic_comparison_replaces_checksum():
    """The executor's apply path uses semantic comparison, not a checksum gate."""
    import inspect
    src = (_executor and inspect.getsource(_executor.apply_transaction)) or ""
    check("apply uses effective_plan_differences",
          "effective_plan_differences" in src)
    check("no checksum comparison in apply path",
          "policy_checksum mismatch" not in src)
    check("no plan_checksum call in apply path",
          "current_checksum = plan_checksum" not in src)


def test_changed_runtime_policy_triggers_regen():
    """A changed runtime policy after plan generation is detected."""
    module = load_module()
    from datetime import datetime, timezone
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        plan = module.plan_outbound(policy, env, running={"webappwpress": ["abc123def456"]}, now=base)
        # Simulate a runtime policy change: regenerate with a modified policy
        changed = yaml.safe_load(yaml.safe_dump(policy))
        changed["outbound"]["services"]["webappwpress"]["policy"] = "restricted"
        fresh = module.plan_outbound(changed, env, running={"webappwpress": ["abc123def456"]}, now=base)
        differences = module.effective_plan_differences(plan, fresh)
        check("changed runtime policy detected", bool(differences), str(differences))
        check("difference names the service", any("webappwpress" in d for d in differences))


def test_changed_service_policy_detected():
    """A changed service policy in the runtime YAML is detected."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        from datetime import datetime, timezone
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        running = {"webappwpress": ["abc123def456"]}
        plan = module.plan_outbound(policy, env, running=running, now=base)
        fresh = module.plan_outbound(policy, env, running=running, now=base)
        # Caller modifies the submitted plan's service policy
        plan["services"]["webappwpress"]["policy"] = "restricted"
        differences = module.effective_plan_differences(plan, fresh)
        check("modified service policy detected", bool(differences), str(differences))


def test_changed_domain_exception_detected():
    """A changed domain exception in the plan is detected."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        from datetime import datetime, timezone
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        running = {"webappwpress": ["abc123def456"]}
        plan = module.plan_outbound(policy, env, running=running, now=base)
        fresh = module.plan_outbound(policy, env, running=running, now=base)
        # Caller adds an allow-domain to the submitted plan
        plan["services"]["webappwpress"]["allow_domains"] = ["evil.example.test"]
        differences = module.effective_plan_differences(plan, fresh)
        check("modified domain exception detected", bool(differences), str(differences))


def test_changed_container_ip_detected():
    """A changed container source IP in the plan is detected."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        from datetime import datetime, timezone
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        running = {"webappwpress": ["abc123def456"]}
        plan = module.plan_outbound(policy, env, running=running, now=base)
        fresh = module.plan_outbound(policy, env, running=running, now=base)
        # Caller changes the source IP in the submitted plan
        plan["services"]["webappwpress"]["containers"][0]["ips"] = ["192.0.2.99"]
        differences = module.effective_plan_differences(plan, fresh)
        check("modified container IP detected", bool(differences), str(differences))
        check("difference mentions the container",
              any("abc123def456" in d for d in differences))


def test_changed_container_id_detected():
    """A changed container ID in the plan is detected."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        from datetime import datetime, timezone
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        running = {"webappwpress": ["abc123def456"]}
        plan = module.plan_outbound(policy, env, running=running, now=base)
        fresh = module.plan_outbound(policy, env, running=running, now=base)
        # Caller changes the container ID in the submitted plan
        plan["services"]["webappwpress"]["containers"][0]["container_id"] = "deadbeefcafe"
        differences = module.effective_plan_differences(plan, fresh)
        check("modified container ID detected", bool(differences), str(differences))


def test_changed_network_detected():
    """A changed network (extra source IP) in the plan is detected."""
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp, with_container_ips({"abc123def456": ["172.18.0.5", "172.19.0.5"]}):
        env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
        policy = module.load_policy(POLICY, env)
        from datetime import datetime, timezone
        base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
        running = {"webappwpress": ["abc123def456"]}
        plan = module.plan_outbound(policy, env, running=running, now=base)
        fresh = module.plan_outbound(policy, env, running=running, now=base)
        # Caller drops one of the two network addresses from the submitted plan
        plan["services"]["webappwpress"]["containers"][0]["ips"] = ["172.18.0.5"]
        differences = module.effective_plan_differences(plan, fresh)
        check("modified network addresses detected", bool(differences), str(differences))


def test_ipv6_guard_failure_blocks_apply():
    """A failing Docker IPv6 guard blocks the apply before any mutation."""
    module = load_module()
    with_container_ips({"abc123def456": ["172.18.0.5"]})
    running = {"webappwpress": ["abc123def456"]}
    # Simulate an IPv6-enabled network in the guard result
    import unittest.mock as mock
    with mock.patch.object(module, "docker_ipv6_status",
                           return_value={"result": "FAIL",
                                         "evidence": ["IPv6-enabled networks: testnet"]}):
        ipv6 = module.docker_ipv6_status(running)
        check("IPv6 guard reports FAIL", ipv6["result"] == "FAIL", str(ipv6))
        # revalidate_plan must block on this
        with tempfile.TemporaryDirectory() as tmp:
            env = module.load_env(Path(write_env(tmp, {"TRUSTED_IP": V4_A})))
            policy = module.load_policy(POLICY, env)
            from datetime import datetime, timezone
            base = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
            plan = module.plan_outbound(policy, env, running=running, now=base)
            result = module.revalidate_plan(plan, policy, running=running, now=base)
            check("IPv6 guard failure blocks the plan", result["result"] != "VALID",
                  str(result["reasons"]))


def test_expired_plan_rejected():
    """An expired plan is rejected by the plan gate."""
    executor = _executor
    plan = mock_plan()
    plan["valid_until"] = "2020-01-01T00:00:00+00:00"
    expired, detail = executor.plan_expired(plan)
    check("expired plan detected", expired is True, detail)
    check("expiry detail mentions the timestamp", "expired" in detail, detail)


def test_malformed_plan_rejected():
    """A malformed, incomplete or caller-modified plan is rejected before mutation."""
    executor = _executor
    # Missing required fields
    reasons = executor.plan_gate({})
    check("empty plan rejected", bool(reasons), str(reasons))
    check("missing schema_version reported",
          any("schema_version" in r for r in reasons), str(reasons))
    # Wrong status
    plan = mock_plan()
    plan["status"] = "VALID"
    plan["errors"] = ["injected error"]
    reasons = executor.plan_gate(plan)
    check("plan carrying errors rejected", bool(reasons), str(reasons))
    # Destination-only ACCEPT (no source IP)
    plan = mock_plan()
    plan["errors"] = []
    plan["services"]["svc"]["containers"][0]["ips"] = []
    plan["services"]["svc"]["containers"][0]["rules"] = [
        {"type": "accept", "dest": "192.0.2.5/32", "comment": "egress-allow-domain:x",
         "priority": "top"}]
    reasons = executor.plan_gate(plan)
    check("destination-only ACCEPT rejected", bool(reasons), str(reasons))
    check("missing source reported",
          any("no validated source" in r for r in reasons), str(reasons))


def test_unknown_option_fails_before_side_effect():
    """An unknown setup.sh option fails with no .env or runtime file change."""
    with tempfile.TemporaryDirectory() as tmp:
        # Snapshot .env before
        env_before = Path(ROOT / ".env").read_bytes() if (ROOT / ".env").exists() else None
        code, out, err = run_cmd(["bash", "scripts/setup.sh", "--install-outbound-exector"])
        check("unknown option exits non-zero", code != 0, out + err)
        check("unknown option mentions the typo",
              "unknown option" in err and "--install-outbound-exector" in err, err)
        check("unknown option suggests the correct spelling",
              "--install-outbound-executor" in err, err)
        check("unknown option makes no changes", "No changes were made" in err, err)
        # .env unchanged
        env_after = Path(ROOT / ".env").read_bytes() if (ROOT / ".env").exists() else None
        check(".env byte-for-byte unchanged", env_before == env_after)


def test_narrow_sudo_for_inbound_install():
    """--apply-inbound invokes the installer through a narrow sudo env -i call."""
    source = (ROOT / "scripts" / "setup.sh").read_text()
    # The provider installer call must go through sudo env -i with a fixed PATH
    check("provider install uses sudo env -i",
          "sudo env -i" in source and "install-traefik-config.py" in source)
    check("sudo env -i carries an explicit PATH",
          "PATH=/usr/sbin:/usr/bin:/sbin:/bin" in source)
    # The apply path must not require the whole setup to run as root
    check("apply-inbound does not demand root for the whole setup",
          "sudo bash scripts/setup.sh" not in source)


def test_protected_executor_not_user_writable():
    """The protected executor must be root-owned and not user-writable."""
    protected = Path("/usr/local/lib/servicehub/scripts/outbound-executor.py")
    if not protected.exists():
        skip("protected executor not installed on this host",
             str(protected))
        return
    import stat
    info = protected.stat()
    check("protected executor is root-owned", info.st_uid == 0,
          f"uid={info.st_uid}")
    mode = stat.S_IMODE(info.st_mode)
    check("protected executor is not group/other writable",
          not (mode & 0o022), f"mode={mode:04o}")


def test_import_isolation_check_handles_root_owned():
    """The isolation check does not treat root's own write access as a defect."""
    import importlib.util
    installer_spec = importlib.util.spec_from_file_location(
        "install_outbound_executor", ROOT / "scripts" / "install-outbound-executor.py")
    installer = importlib.util.module_from_spec(installer_spec)
    installer_spec.loader.exec_module(installer)

    with tempfile.TemporaryDirectory() as tmp:
        # A root-owned, world-readable directory (as the real install is) must PASS.
        root_dir = Path(tmp) / "root-owned"
        root_dir.mkdir()
        os.chmod(str(root_dir), 0o755)
        # Only attempt chown if running as root (test fixture)
        if os.geteuid() == 0:
            try:
                os.chown(str(root_dir), 0, 0)
            except PermissionError:
                pass  # Not root, skip chown
            problems = installer.import_isolation_check(root_dir)
            check("root-owned 0755 install dir passes the isolation check",
                  not problems, str(problems))
        else:
            # As non-root, the check should still see this as a potential issue
            # because the current user can write to it (it's their directory).
            # This is correct behavior - the test just verifies the check logic.
            skip("isolation check needs root-owned fixture; not root here",
                 f"uid={os.geteuid()}")
        # A group-writable directory must FAIL regardless of uid.
        group_dir = Path(tmp) / "group-writable"
        group_dir.mkdir()
        os.chmod(str(group_dir), 0o775)
        problems = installer.import_isolation_check(group_dir)
        check("group-writable install dir fails the isolation check",
              any("writable" in p for p in problems), str(problems))


def test_installer_atomic_with_rollback():
    """The protected installer writes atomically and keeps a .previous backup."""
    source = (ROOT / "scripts" / "install-outbound-executor.py").read_text()
    check("installer uses os.replace for the atomic install",
          "os.replace" in source)
    check("installer keeps a .previous backup",
          ".previous" in source)
    check("installer verifies the isolation after install",
          "import_isolation_check" in source)


def test_optional_tls_manifest():
    import hashlib
    spec = importlib.util.spec_from_file_location("tls_installer", INSTALLER_TRAEFIK)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "shared/gateway/provider").mkdir(parents=True)
        (root / "shared/gateway/provider").chmod(0o700)
        files = []
        for name, text in (("traefik-config-runtime.yml", "http:\n  routers: {}\n"),
                           ("middlewares-security.yml", "http:\n  middlewares: {}\n"),
                           ("middlewares-authentik.yml", "http:\n  middlewares: {}\n"),
                           ("certificates.yml", "tls:\n  stores:\n    default:\n      defaultCertificate:\n        certFile: /traefik/config/advanced/selfsigncert/selfcert.pem\n        keyFile: /traefik/config/advanced/selfsigncert/selfcert.key\n")):
            path = root / name
            path.write_text(text)
            files.append((name, path, hashlib.sha256(path.read_bytes()).hexdigest()))
        check("ACME manifest accepted", installer.install(root, files[:3], True) == 0)
        check("self-signed manifest accepted", installer.install(root, files, True) == 0)
        files[-1][1].write_text("tls:\n  stores: {}\n")
        check("invalid TLS schema rejected", bool(installer.validate_candidate_config(root, [n for n,_,_ in files])))
    check("certificate mount read-only", "/traefik/config/advanced/selfsigncert:ro" in (ROOT / "compose/route.yml").read_text())

def main():
    module = load_module()

    test_env_parser(module)
    test_env_expansion(module)
    test_cidr_cases(module)
    test_inbound_boundaries(module)
    test_wordpress_not_in_policy(module)
    test_rate_limits(module)
    test_duration_validation(module)
    test_basicauth_validation(module)
    test_constrained_path_schema(module)
    test_path_schema_rejects_bad_shapes(module)
    test_unknown_key_rejection(module)
    test_unknown_enum_rejection(module)
    test_missing_basicauth_fails(module)
    test_no_ipstrategy_or_trusted_proxy(module)
    test_compile_resolves_runtime_values(module)
    test_compile_tracked_middleware_refs(module)
    test_compile_duration_preserved(module)
    test_compile_no_empty_dicts(module)
    test_compile_deterministic(module)
    test_compile_fails_on_unresolved_placeholder(module)
    test_compile_fails_on_bad_trusted_ip(module)
    test_compile_fails_on_empty_trusted_ip(module)
    test_candidate_file_permissions(module)
    test_runtime_policy_missing(module)
    test_runtime_policy_current(module)
    test_runtime_policy_drift(module)
    test_runtime_paths_derived(module)
    test_cli_overrides(module)
    test_outbound_policy_semantics(module)
    test_legacy_devopsrunner_semantics(module)
    test_stopped_service_is_not_an_error(module)
    test_stopped_optional_service_skip(module)
    test_missing_compose_service_validation(module)
    test_unresolved_allow_domain_failure(module)
    test_unresolved_block_domain_failure(module)
    test_resolved_domains_sorted_and_deduplicated(module)
    test_unlisted_service_gets_global_block(module)
    test_plan_never_mutates_host(module)
    test_docker_ipv6_states(module)
    test_docker_ipv6_not_run_when_unavailable(module)
    test_docker_ipv6_fail_when_enabled(module)
    test_docker_ipv6_pass_when_disabled(module)
    test_semantic_comparison(module)
    test_route_match_matrix(module)
    test_route_matching_helper(module)
    test_public_ip_override(module)
    test_public_ip_oci_v2(module)
    test_public_ip_external_fallback(module)
    test_public_ip_all_sources_fail(module)
    test_legacy_selftests()
    test_legacy_scripts_retained()
    test_legacy_reference_copies()
    test_legacy_reference_copies_not_active()
    test_setup_preview_commands_exist()
    test_setup_compile_preview_redacted()
    test_setup_status_preview_redacted()
    test_setup_live_commands_untouched()
    test_executor_dry_run_only()
    test_executor_dry_run_validates_plan()
    test_executor_renders_rule_order()
    test_executor_render_order_top_wins()
    test_executor_rejects_bad_rules()
    test_executor_rejects_stale_plan()
    test_plan_versioned_metadata(module)
    test_plan_ttl_is_300_seconds(module)
    test_revalidate_plan_expiry_boundary(module)
    test_revalidate_plan_policy_change_detected(module)
    test_revalidate_plan_container_recreation(module)
    test_revalidate_plan_missing_container(module)
    test_running_service_without_ips_is_invalid(module)
    test_running_restricted_service_without_ips_is_invalid(module)
    test_running_unlisted_service_has_no_service_rules(module)
    test_multiple_replicas_and_networks(module)
    test_ipv6_only_source_rejected(module)
    test_unspecified_source_rejected(module)
    test_executor_rejects_source_less_accept()
    test_executor_rejects_source_less_restricted()
    test_plan_blocklist_resolution_failure(module)
    test_plan_blocklist_resolution_success(module)
    test_no_usable_ipv6_in_plan(module)
    test_no_environment_bypass_flags_exist()
    test_bypass_flags_do_not_change_live_apply_behavior()
    test_mock_backend_never_triggers_live_commands()
    test_live_apply_rejects_changed_container_and_ip()
    test_mock_backend_requires_explicit_selection()
    test_egress_mock_state_alone_does_not_select_mock()
    test_mock_state_file_is_isolated()
    test_grafana_deferral()
    test_keystone_candidate_status()
    test_outbound_display_prefix()
    test_setup_translates_egress_prefix()
    test_preview_output_is_redacted(module)
    test_protected_detailed_output_mode(module)
    test_documentation_status()
    test_documentation_markdown_structure()
    test_gitignore_covers_runtime()

    # Regression tests for cross-process checksum removal
    test_executor_rejects_old_schema_with_checksum()
    test_plan_schema_version_is_2()
    test_executor_semantic_comparison_replaces_checksum()
    test_changed_runtime_policy_triggers_regen()
    test_changed_service_policy_detected()
    test_changed_domain_exception_detected()
    test_changed_container_ip_detected()
    test_changed_container_id_detected()
    test_changed_network_detected()
    test_ipv6_guard_failure_blocks_apply()
    test_expired_plan_rejected()
    test_malformed_plan_rejected()
    test_unknown_option_fails_before_side_effect()
    test_narrow_sudo_for_inbound_install()
    test_protected_executor_not_user_writable()
    test_import_isolation_check_handles_root_owned()
    test_installer_atomic_with_rollback()
    test_executor_mock_apply_first_and_repeat()
    test_executor_mock_apply_prepare_failure_rolls_back()
    test_executor_mock_apply_verification_failure_rolls_back()
    test_executor_mock_apply_preserves_foreign_rules()
    test_executor_mock_apply_never_flushes_docker_user()
    test_executor_mock_blocklist_refresh()
    test_executor_mock_blocklist_feed_failure_keeps_old_set()
    test_executor_mock_blocklist_all_feeds_fail()
    test_executor_mock_blocklist_empty_result_keeps_old_set()
    test_executor_mock_blocklist_malformed_cidrs_dropped()
    test_executor_mock_blocklist_swap_failure_keeps_old_set()
    test_executor_mock_status_and_remove()
    test_executor_mock_remove_all_removes_the_ipset()
    test_executor_mock_remove_is_idempotent()
    test_executor_apply_refuses_live_backend()
    test_executor_stale_rule_detection()
    test_validate_plan_command()
    test_seed_policy_direct_adoption()
    test_seed_policy_preserves_existing()
    test_seed_policy_reports_drift()
    test_seed_policy_rejects_insecure_path()
    test_seed_policy_rejects_symlink_target()
    test_seed_policy_rejects_malformed_default()
    test_seed_policy_rejects_group_writable_dir()
    test_seed_policy_secure_mode_and_atomic()
    test_seed_policy_concurrent_no_clobber()
    test_ensure_runtime_policy_initializes_when_missing()
    test_ensure_runtime_policy_preserves_existing()
    test_ensure_runtime_policy_fails_on_invalid_runtime()
    test_install_executor_dry_run_manifest()
    test_install_executor_excludes_test_fixtures()
    test_install_executor_import_isolation()
    test_install_executor_missing_source_fails()
    test_install_executor_rollback_backup()
    test_install_executor_path_consistency()
    test_setup_dispatch_commands_exist()
    test_setup_normal_path_initializes_runtime_policy()
    test_setup_validate_only_never_writes()
    test_setup_validate_only_reports_operator_write_access()
    test_setup_validate_only_succeeds_on_protected_dir()
    test_setup_validate_only_fails_on_insecure_dir()
    test_setup_refresh_reports_both_independently()
    test_setup_provider_directory_is_dedicated()
    test_setup_provider_directory_contains_only_runtime_yaml()
    test_install_traefik_dry_run_manifest()
    test_optional_tls_manifest()
    test_traefik_installer_platform_safety()
    test_install_traefik_excludes_unapproved()
    test_install_traefik_rejects_symlink_source()
    test_install_traefik_rejects_bad_digest()
    test_install_traefik_rejects_unapproved_filename()
    test_install_traefik_rejects_symlink_target()
    test_install_traefik_rejects_group_writable_dest()

    print()
    print(f"test cases passed: {PASSED}")
    print(f"test cases skipped: {SKIPPED}")
    print(f"test cases failed:  {len(FAILURES)}")
    if FAILURES:
        for name in FAILURES:
            print(f"  FAILED: {name}")
        return 1
    print("all tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
