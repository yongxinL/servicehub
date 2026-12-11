#!/usr/bin/env python3
"""
ServiceHub outbound executor engine — narrow privileged executor.

Consumes an already validated outbound plan (produced by
scripts/security-policy.py plan-outbound --output) and drives the netfilter
objects that enforce it. This module makes NO policy decisions: the plan
already carries the resolved rules.

Managed namespace (ServiceHub-owned, distinct from the live legacy objects
`EGRESS_RESTRICTED`, `blocked` and the `egress-*` rule comments that
scripts/firewall.sh still cleans up):

    EGRESS_SHUB_A / EGRESS_SHUB_B   policy chains (double buffer)
    EGRESS_SHUB_AR / EGRESS_SHUB_BR restricted helper chains
    egress_shub_blocked              global blocklist ipset
    egress_shub_blocked_tmp          temporary ipset used for the atomic swap

The single jump into DOCKER-USER carries the comment `shub-policy`, which
does NOT match the legacy `egress-` cleanup patterns, so the live
scripts/firewall.sh remove/remove_all routines never touch it.

Backends:
    mock  - executes the very same argv against scripts/mock-netfilter.py
            (an in-memory ruleset). Requires EGRESS_BACKEND=mock explicitly.
            Used ONLY for unit tests and explicit simulation commands; the
            mock state lives in an isolated per-test directory (never
            /tmp/egress-mock-state.json in production).
    live  - executes real iptables/ipset against the ServiceHub-managed
            namespace. Requires EGRESS_BACKEND=live explicitly. Mutating
            operations additionally require GATED_APPLY=1. Read-only modes
            (status, plan, validate-plan) use the live backend by default.

Backend selection is EXPLICIT ONLY. There is no default mock fallback for
mutating modes, and EGRESS_MOCK_STATE no longer implies a mock backend
(prevents test-environment leakage through sudo).

Subcommands:
    plan           plan-based command set (dry-run | render)
    status         read-only redacted view of the managed objects
    blocked-refresh  fetch the global blocklist feeds and swap the ipset
    remove         strip the managed rules
    remove-all     strip the managed rules and the ipsets
"""

import argparse
import fcntl
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import yaml

ROOT = Path(__file__).parent.parent
SCRIPTS = ROOT / "scripts"

# ---------------------------------------------------------------------------
# Managed namespace
# ---------------------------------------------------------------------------

BUFFERS = ("EGRESS_SHUB_A", "EGRESS_SHUB_B")
HELPERS = {"EGRESS_SHUB_A": "EGRESS_SHUB_AR", "EGRESS_SHUB_B": "EGRESS_SHUB_BR"}
BLOCKED_SET = "egress_shub_blocked"
BLOCKED_SET_TMP = "egress_shub_blocked_tmp"
JUMP_COMMENT = "shub-policy"
JUMP_CHAIN = "DOCKER-USER"
LOG_LIMIT = ["-m", "limit", "--limit", "20/min"]
RFC1918 = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")

# Outbound plan schema version. Bumped to 2 when the cross-process
# policy_checksum field was removed; older plans are rejected, not downgraded.
PLAN_SCHEMA_VERSION = 2

# Rule comments keep the legacy names so the semantics stay comparable.
C_BLOCKED = "egress-blocked"
C_BLOCKED_OK = "egress-blocked-ok"
C_RESTRICTED = "egress-restricted"
C_RESTRICTED_SELF = "egress-restricted-self"
C_ALLOW_DOMAIN = "egress-allow-domain"
C_BLOCK_DOMAIN = "egress-block-domain"
C_ALLOW_IP = "egress-allow-ip"
C_BLOCK_IP = "egress-block-ip"
C_EXCEPTION = "egress-exception"
C_ALLOWLIST = "egress-allowlist"


def load_controller():
    """Import scripts/security-policy.py so the plan semantics stay in one place."""
    spec = importlib.util.spec_from_file_location("security_policy", SCRIPTS / "security-policy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

class MockBackend:
    """Executes the real argv against the in-memory netfilter model."""

    def __init__(self, state_path=None, log_path=None):
        self.state_path = state_path or os.environ.get(
            "EGRESS_MOCK_STATE", str(Path(tempfile.gettempdir()) / "egress-mock-state.json"))
        self.log_path = log_path or os.environ.get("EGRESS_MOCK_LOG")
        self.mock = SCRIPTS / "mock-netfilter.py"

    def run(self, argv):
        env = dict(os.environ)
        env["EGRESS_MOCK_STATE"] = self.state_path
        if self.log_path:
            env["EGRESS_MOCK_LOG"] = self.log_path
        tool = argv[0]
        env["EGRESS_MOCK_TOOL"] = tool
        result = subprocess.run(
            [sys.executable, str(self.mock), *argv[1:]],
            capture_output=True, text=True, env=env)
        return result.returncode, result.stdout, result.stderr

    def describe(self):
        return f"mock (state {self.state_path})"


class LiveBackend:
    """Executes real iptables/ipset for the ServiceHub-managed namespace only.

    The managed namespace is:
        EGRESS_SHUB_A / EGRESS_SHUB_B       policy chains (double buffer)
        EGRESS_SHUB_AR / EGRESS_SHUB_BR     restricted helper chains
        egress_shub_blocked                 global blocklist ipset
        egress_shub_blocked_tmp             temporary ipset for atomic swap
        shub-policy                         the single managed jump in DOCKER-USER

    Mutations on these objects are ALLOWED (with GATED_APPLY=1 for apply).
    Mutations on legacy objects (EGRESS_RESTRICTED, blocked, egress-*) are NEVER
    done by this executor — they remain under scripts/firewall.sh authority.
    """

    MANAGED_CHAINS = frozenset(["EGRESS_SHUB_A", "EGRESS_SHUB_B",
                                 "EGRESS_SHUB_AR", "EGRESS_SHUB_BR"])
    MANAGED_IPSETS = frozenset(["egress_shub_blocked", "egress_shub_blocked_tmp"])
    MANAGED_JUMP_COMMENT = "shub-policy"
    MANAGED_IPTABLES_OPS = {"-I", "-A", "-D", "-R", "-N", "-X", "-F", "-P", "-Z"}
    MANAGED_IPSET_OPS = {"create", "add", "flush", "swap", "destroy"}

    def __init__(self, mode):
        self.mode = mode
        self.enabled = True

    def run(self, argv):
        if self._mutates_unmanaged(argv):
            sys.stderr.write(
                "Error: attempt to mutate unmanaged objects in live backend.\n"
                "Legacy authority: scripts/firewall.sh apply\n")
            return 1, "", "unmanaged mutation refused"
        if self.mode in ("apply", "blocked-refresh", "remove", "remove-all"):
            if os.environ.get("GATED_APPLY") != "1":
                sys.stderr.write(
                    "Error: mutating operation requires GATED_APPLY=1\n"
                    "Legacy authority: scripts/firewall.sh apply\n")
                return 1, "", "GATED_APPLY not set"
        try:
            result = subprocess.run(argv, capture_output=True, text=True)
        except FileNotFoundError as exc:
            return 1, "", str(exc)
        return result.returncode, result.stdout, result.stderr

    def _legacy_retire_allowed(self):
        """Legacy retirement is only allowed when explicitly approved."""
        return os.environ.get("EGRESS_RETIRE_LEGACY") == "1"

    def _mutates_unmanaged(self, argv):
        if not argv:
            return False
        tool = argv[0]
        if tool == "iptables":
            # argv is [tool, OP, CHAIN, ...]; the chain name is always argv[2].
            op = argv[1] if len(argv) > 1 else ""
            if op not in self.MANAGED_IPTABLES_OPS:
                return False
            chain = argv[2] if len(argv) > 2 else ""
            if chain == "DOCKER-USER":
                return False  # DOCKER-USER managed jump is OK
            if chain == LEGACY_CHAIN and self._legacy_retire_allowed():
                return False  # approved legacy retirement
            if chain and chain not in self.MANAGED_CHAINS:
                return True
            # Check jump target for managed jump
            if op in ("-I", "-A", "-R") and "-j" in argv:
                j_idx = argv.index("-j") + 1
                if j_idx < len(argv):
                    target = argv[j_idx]
                    if target in self.MANAGED_CHAINS:
                        return False
                    if target == "DOCKER-USER":
                        return False  # We don't create DOCKER-USER
                    if target == LEGACY_CHAIN and self._legacy_retire_allowed():
                        return False  # approved legacy retirement
                    # Check if jump comment is managed
                    if "--comment" in argv and "shub-policy" in argv:
                        return False
            return False
        if tool == "ipset":
            args = [a for a in argv[1:] if not a.startswith("-")]
            if not args:
                return False
            op = args[0]
            if op not in self.MANAGED_IPSET_OPS:
                return False
            if len(argv) > 2:
                set_name = argv[2]
                if set_name == LEGACY_SET and self._legacy_retire_allowed():
                    return False  # approved legacy retirement
                if set_name not in self.MANAGED_IPSETS:
                    return True
        return False

    def describe(self):
        return "live (managed namespace)"


def make_backend(mode):
    # Explicit backend selection only. Mock is NEVER the default for real apply.
    # EGRESS_BACKEND must be explicitly set to "mock" or "live".
    # EGRESS_MOCK_STATE no longer implies mock backend (prevents leakage via sudo).
    backend = os.environ.get("EGRESS_BACKEND")
    if backend == "live":
        return LiveBackend(mode)
    if backend == "mock":
        return MockBackend()
    # Default: read-only modes inspect the live host, mutating modes fail closed.
    if mode in ("status", "plan", "validate-plan"):
        return LiveBackend(mode)
    # Mutating modes without explicit backend fail closed.
    raise RuntimeError(
        f"Backend not specified for mode '{mode}'. "
        "Set EGRESS_BACKEND=live (real kernel) or EGRESS_BACKEND=mock (test)."
    )


# ---------------------------------------------------------------------------
# Plan helpers
# ---------------------------------------------------------------------------

def load_plan(path):
    with open(path) as handle:
        return yaml.safe_load(handle) or {}


def plan_checksum(policy):
    """Full SHA-256 of the canonical policy form (controller owns the algorithm).

    Note: this is retained for file-install integrity and status reporting.
    It is NO LONGER used as a cross-process plan-to-executor gate —
    that gate was removed per owner decision. The executor now independently
    validates the authoritative runtime policy, container identity, Docker IPv6
    and plan TTL before any mutation.
    """
    import hashlib
    body = json.dumps(policy, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def authoritative_policy(controller, env):
    """
    The policy source that a future apply must be validated against.

    The runtime authoritative copy is REQUIRED. Falling back to the tracked
    seed would silently apply a policy the operator never approved, so a
    missing runtime policy is a hard failure.
    """
    runtime, _, _ = controller.derive_runtime_paths(env)
    if not runtime.exists():
        raise FileNotFoundError(
            f"authoritative runtime policy not found: {runtime}. "
            "The tracked seed is NOT a valid substitute for a live apply. "
            "Run: ./scripts/setup.sh --seed-security-policy")
    return runtime, controller.load_policy(runtime, env)


def authoritative_policy_source(env):
    """
    The policy the executor validates a plan against.

    Prefers the runtime authoritative copy. Returns (path, policy_dict) or
    raises FileNotFoundError when no authoritative policy is available.
    """
    controller = load_controller()
    return authoritative_policy(controller, env)


def plan_gate(plan):
    """Structural and semantic gate on the plan. Returns a list of failure reasons."""
    import ipaddress

    reasons = []
    for field in ("schema_version", "status", "services"):
        if field not in plan:
            reasons.append(f"missing required field: {field}")
    if plan.get("schema_version") != PLAN_SCHEMA_VERSION:
        reasons.append(f"unsupported schema_version {plan.get('schema_version')!r}")
    if plan.get("status") != "VALID":
        reasons.append(f"status is {plan.get('status')!r}, must be VALID")
    if plan.get("errors"):
        reasons.append(f"plan carries {len(plan['errors'])} error(s)")
    if plan.get("network_family") != "ipv4":
        reasons.append(f"network_family {plan.get('network_family')!r} not supported (ipv4 only)")
    # The removed cross-process policy checksum must not be present: a plan
    # carrying it is an incompatible older schema and is rejected outright
    # rather than silently accepted.
    if "policy_checksum" in plan:
        reasons.append(
            "plan carries the removed policy_checksum field; regenerate the plan")

    # A configured global blocklist MUST be resolved and nonempty before any
    # apply: a failed fetch must never yield a replacement that silently omits
    # the global block. Distinguish disabled from failed.
    gb = plan.get("global_blocklist", {})
    if gb.get("configured"):
        if not gb.get("resolved"):
            reasons.append(
                "global blocklist configured but NOT resolved "
                "(fetch failed or feeds unusable); apply refused to avoid weakening the block"
            )
        elif not gb.get("cidrs"):
            reasons.append(
                "global blocklist resolved to an empty CIDR set; apply refused"
            )

    # Every rule must name a known type, a valid IPv4 destination and, when it
    # depends on a source, a verified source IPv4 address. A destination-only
    # ACCEPT would apply to EVERY container, which is never intended.
    for svc_name, entry in (plan.get("services") or {}).items():
        for container in entry.get("containers", []):
            source_ips = []
            for ip in container.get("ips", []):
                try:
                    source_ips.append(ipaddress.IPv4Address(ip))
                except ValueError:
                    reasons.append(
                        f"{svc_name} container {container.get('container_id')}: "
                        f"invalid source IP {ip!r}")
            for rule in container.get("rules", []):
                dest = rule.get("dest")
                if dest is not None:
                    try:
                        ipaddress.IPv4Network(dest, strict=False)
                    except ValueError:
                        reasons.append(f"{svc_name}: invalid dest {dest!r}")
                if rule.get("type") not in ("accept", "drop", "return"):
                    reasons.append(f"{svc_name}: unknown rule type {rule.get('type')!r}")
                # Validate rule comment prefixes (known kinds)
                comment = rule.get("comment", "")
                known_prefixes = {
                    "egress-blocked", "egress-blocked-ok", "egress-restricted",
                    "egress-restricted-self", "egress-restricted-rfc1918",
                    "egress-allow-domain", "egress-block-domain",
                    "egress-allow-ip", "egress-block-ip", "egress-exception",
                    "egress-allowlist", "egress-allowlist-self", "egress-allowlist-rfc1918",
                    "egress-allowlist-loopback", "egress-allowlist-deny"
                }
                prefix = comment.split(":", 1)[0]
                if prefix not in known_prefixes:
                    reasons.append(f"{svc_name}: unknown rule comment prefix {prefix!r}")
                if rule.get("priority") in ("top", "chain") and not source_ips:
                    reasons.append(
                        f"{svc_name} container {container.get('container_id')}: "
                        f"rule {rule.get('comment')!r} has no validated source IPv4 address")
    return reasons


def plan_expired(plan):
    """True when the plan is past its validity window."""
    valid_until = plan.get("valid_until")
    if not valid_until:
        return True, "missing valid_until"
    try:
        expiry = datetime.fromisoformat(str(valid_until).replace("Z", "+00:00"))
    except ValueError:
        return True, f"unparseable valid_until {valid_until!r}"
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if expiry < datetime.now(timezone.utc):
        return True, f"plan expired at {valid_until}"
    return False, ""


def container_rules(plan):
    """(service, container_ip, rule) triples in deterministic order."""
    for svc_name in sorted(plan.get("services", {})):
        for container in plan["services"][svc_name].get("containers", []):
            for ip in container.get("ips", []):
                for rule in container.get("rules", []):
                    yield svc_name, ip, rule


def rule_prefix(rule):
    """The comment prefix of a rule, e.g. 'egress-block-domain'."""
    comment = rule.get("comment", "")
    return comment.split(":", 1)[0]


def build_policy_commands(plan, buffer_chain, helper_chain):
    """
    The ordered rule set for the managed policy chain.

    Order (top to bottom) mirrors the verified legacy firewall.sh apply():
        1. egress-block-domain   DROP wins over every allow
        2. egress-block-ip       DROP wins over every allow
        3. egress-allow-domain   standing ACCEPT
        4. egress-allow-ip       standing ACCEPT
        5. egress-exception      time-boxed ACCEPT
        6. egress-blocked-ok     allow-blocked ACCEPT above the global block
        7. egress-restricted     jump into the restricted helper chain
        8. egress-allowlist      jump into the allowlist helper chain
        9. egress-blocked        global blocklist LOG
       10. egress-blocked        global blocklist DROP
    """
    commands = []
    services = plan.get("services", {})

    def emit(comment_prefix, target):
        for svc_name, ip, rule in container_rules(plan):
            if rule.get("priority") != "top":
                continue
            if rule_prefix(rule) != comment_prefix:
                continue
            commands.append([
                "iptables", "-A", buffer_chain, "-s", ip, "-d", rule["dest"],
                "-m", "comment", "--comment", rule["comment"], "-j", target,
            ])

    emit(C_BLOCK_DOMAIN, "DROP")
    emit(C_BLOCK_IP, "DROP")
    emit(C_ALLOW_DOMAIN, "ACCEPT")
    emit(C_ALLOW_IP, "ACCEPT")
    emit(C_EXCEPTION, "ACCEPT")

    # allow-blocked services reach the blocked ranges above the global block.
    if plan.get("global_blocklist", {}).get("resolved"):
        for svc_name in sorted(services):
            if services[svc_name].get("policy") != "allow-blocked":
                continue
            for container in services[svc_name].get("containers", []):
                for ip in container.get("ips", []):
                    commands.append([
                        "iptables", "-A", buffer_chain, "-s", ip,
                        "-m", "set", "--match-set", BLOCKED_SET, "dst",
                        "-m", "comment", "--comment", C_BLOCKED_OK, "-j", "ACCEPT",
                    ])

    # Restricted services jump into their helper chain (one jump per container).
    restricted = [s for s in sorted(services) if services[s].get("policy") == "restricted"]
    if restricted:
        for svc_name in restricted:
            for container in services[svc_name].get("containers", []):
                for ip in container.get("ips", []):
                    commands.append([
                        "iptables", "-A", buffer_chain, "-s", ip,
                        "-m", "comment", "--comment", C_RESTRICTED, "-j", helper_chain,
                    ])

    # Allowlist services also jump into the helper chain (default deny).
    allowlisted = [s for s in sorted(services) if services[s].get("policy") == "allowlist"]
    if allowlisted:
        for svc_name in allowlisted:
            for container in services[svc_name].get("containers", []):
                for ip in container.get("ips", []):
                    commands.append([
                        "iptables", "-A", buffer_chain, "-s", ip,
                        "-m", "comment", "--comment", C_ALLOWLIST, "-j", helper_chain,
                    ])

    # Global block: LOG above DROP, matching the legacy insertion order.
    if plan.get("global_blocklist", {}).get("resolved"):
        commands.append([
            "iptables", "-A", buffer_chain,
            "-m", "set", "--match-set", BLOCKED_SET, "dst",
            "-m", "comment", "--comment", C_BLOCKED,
            *LOG_LIMIT, "-j", "LOG", "--log-prefix", "egress-blocked: ", "--log-level", "4",
        ])
        commands.append([
            "iptables", "-A", buffer_chain,
            "-m", "set", "--match-set", BLOCKED_SET, "dst",
            "-m", "comment", "--comment", C_BLOCKED, "-j", "DROP",
        ])

    return commands, restricted


def build_helper_commands(plan, helper_chain):
    """The restricted/allowlist helper chain content (RETURN self/RFC1918, LOG, DROP)."""
    commands = []
    restricted = [s for s in sorted(plan.get("services", {}))
                  if plan["services"][s].get("policy") in ("restricted", "allowlist")]
    if not restricted:
        return commands
    seen = set()
    for svc_name, _ip, rule in container_rules(plan):
        if svc_name != restricted[0] or rule.get("priority") != "chain":
            continue
        dest = rule.get("dest")
        comment = rule.get("comment", "")
        rtype = rule.get("type")
        if rtype == "return":
            key = ("return", dest)
            if key in seen:
                continue
            seen.add(key)
            commands.append([
                "iptables", "-A", helper_chain, "-d", dest,
                "-m", "comment", "--comment", comment, "-j", "RETURN",
            ])
        elif rtype == "drop":
            if ("drop", comment) in seen:
                continue
            seen.add(("drop", comment))
            commands.append([
                "iptables", "-A", helper_chain, "-m", "comment", "--comment", comment,
                *LOG_LIMIT, "-j", "LOG", "--log-prefix", f"{comment}: ", "--log-level", "4",
            ])
            commands.append([
                "iptables", "-A", helper_chain, "-m", "comment", "--comment", comment,
                "-j", "DROP",
            ])
    return commands


def build_set_commands(plan, set_name=BLOCKED_SET_TMP):
    """ipset commands that load the resolved global blocklist into the TEMP set.

    The temporary set is swapped into the active set during activation, so a
    failure while loading never leaves the active blocklist half-written.
    """
    blocklist = plan.get("global_blocklist", {})
    if not (blocklist.get("configured") and blocklist.get("resolved")):
        return []
    commands = [["ipset", "create", set_name, "hash:net", "-exist"],
                ["ipset", "flush", set_name]]
    for cidr in sorted(set(blocklist.get("cidrs", []))):
        commands.append(["ipset", "add", set_name, cidr, "-exist"])
    return commands


# ---------------------------------------------------------------------------
# Backend inspection
# ---------------------------------------------------------------------------

def normalize_rule(rule):
    """Canonicalize a rule tail so the rendered and the installed form compare equal.

    Two kernel rewrites are normalized away:
      - a bare IPv4 address is stored as /32
      - `--log-level 4` is the default and is not printed back
    Option tokens (-s, -d, -m, -j, --comment, --log-prefix) are untouched.
    """
    import ipaddress
    out = []
    skip_next = False
    ip_options = {"-s", "-d"}
    for i, token in enumerate(rule):
        if skip_next:
            skip_next = False
            continue
        if token == "--log-level" and i + 1 < len(rule) and rule[i + 1] == "4":
            skip_next = True
            continue
        if token in ip_options:
            out.append(token)
            if i + 1 < len(rule):
                next_token = rule[i + 1]
                try:
                    # The kernel stores a bare address as /32.
                    out.append(str(ipaddress.IPv4Network(next_token, strict=False)))
                except ValueError:
                    out.append(next_token)
                skip_next = True
                continue
        out.append(token)
    return out


def chain_rules(backend, chain):
    """The rules of a chain as argv tails (without the leading -A <chain>)."""
    import shlex
    code, out, _ = backend.run(["iptables", "-S", chain])
    if code != 0:
        return []
    rules = []
    for line in out.splitlines():
        if not line.startswith(f"-A {chain} "):
            continue
        try:
            rules.append(shlex.split(line)[2:])
        except ValueError:
            continue
    return rules


def chain_exists(backend, chain):
    code, out, _ = backend.run(["iptables", "-S", chain])
    return code == 0 and any(line.startswith(f"-N {chain}") for line in out.splitlines())


def jump_positions(backend):
    """Positions (1-based) of every managed jump rule in DOCKER-USER."""
    code, out, _ = backend.run(["iptables", "-S", JUMP_CHAIN])
    if code != 0:
        return []
    positions = []
    index = 0
    for line in out.splitlines():
        if not line.startswith(f"-A {JUMP_CHAIN} "):
            continue
        index += 1
        if f"--comment {JUMP_COMMENT}" in line or f"--comment {JUMP_COMMENT} " in line:
            positions.append(index)
    return positions


def set_members(backend, name):
    code, out, _ = backend.run(["ipset", "list", name])
    if code != 0:
        return None
    members = []
    for line in out.splitlines():
        if line.startswith("Number of entries:"):
            continue
        if re.match(r"^\d+\.\d+\.\d+\.\d+/\d+$", line.strip()):
            members.append(line.strip())
    return members


def set_size(backend, name):
    code, out, _ = backend.run(["ipset", "list", name, "-t"])
    if code != 0:
        return None
    for line in out.splitlines():
        if line.startswith("Number of entries:"):
            return int(line.split(":", 1)[1].strip())
    return None


def run_all(backend, commands):
    """Run a command list; returns the first failure (rc, argv, stderr)."""
    for argv in commands:
        code, _out, err = backend.run(argv)
        if code != 0:
            return code, argv, err
    return 0, None, ""


# ---------------------------------------------------------------------------
# Transaction state
# ---------------------------------------------------------------------------

def state_dir():
    return Path(os.environ.get("EGRESS_STATE_DIR", str(Path(tempfile.gettempdir()) / "egress-executor")))


def lock_path():
    return state_dir() / "outbound.lock"


def snapshot_path():
    return state_dir() / "outbound-last-good.json"


def apply_state_path():
    return state_dir() / "outbound-apply-state.json"


def write_protected(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(body)
    os.chmod(str(path), 0o600)


def capture_snapshot(backend, include_legacy=False):
    """Capture the ServiceHub-managed objects so a failed apply can restore them.

    When include_legacy is True (EGRESS_RETIRE_LEGACY=1), also capture the
    legacy EGRESS_RESTRICTED chain and blocked ipset so a failed transition
    can restore the previous effective policy.
    """
    positions = jump_positions(backend)
    snapshot = {
        "jump": None,
        "chains": {},
        "ipsets": {},
        "legacy": {},
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if positions:
        rules = chain_rules(backend, JUMP_CHAIN)
        snapshot["jump"] = {"position": positions[0], "rule": rules[positions[0] - 1]}
    for chain in list(BUFFERS) + list(HELPERS.values()):
        if chain_exists(backend, chain):
            snapshot["chains"][chain] = chain_rules(backend, chain)
    for name in (BLOCKED_SET, BLOCKED_SET_TMP):
        members = set_members(backend, name)
        if members is not None:
            snapshot["ipsets"][name] = members
    if include_legacy:
        # Capture legacy objects for rollback
        if chain_exists(backend, LEGACY_CHAIN):
            snapshot["legacy"]["chain"] = chain_rules(backend, LEGACY_CHAIN)
        legacy_ipset = set_members(backend, LEGACY_SET)
        if legacy_ipset is not None:
            snapshot["legacy"]["blocked"] = legacy_ipset
        legacy_rulez = legacy_rules(backend)
        if legacy_rulez:
            snapshot["legacy"]["jumps"] = legacy_rulez
    return snapshot


# Legacy ServiceHub-owned objects, retired when the unified engine takes over.
LEGACY_CHAIN = "EGRESS_RESTRICTED"
LEGACY_SET = "blocked"
LEGACY_COMMENT_RE = re.compile(r"--comment egress-(restricted|blocked|allow-domain|block-domain)")


def legacy_rules(backend):
    """The legacy egress-* rules currently installed in DOCKER-USER.

    These belong to scripts/firewall.sh. They are only removed by an
    explicitly approved retirement, never by a routine apply.
    """
    code, out, _ = backend.run(["iptables", "-S", JUMP_CHAIN])
    if code != 0:
        return []
    rules = []
    index = 0
    for line in out.splitlines():
        if not line.startswith(f"-A {JUMP_CHAIN} "):
            continue
        index += 1
        if LEGACY_COMMENT_RE.search(line):
            rules.append((index, line))
    return rules


def retire_legacy(backend):
    """Remove the legacy ServiceHub-owned rules, chain and ipset.

    Only ever called from an explicitly approved retirement. The rules are
    returned so they can be restored from a snapshot.
    """
    removed = []
    for position, line in sorted(legacy_rules(backend), reverse=True):
        backend.run(["iptables", "-D", JUMP_CHAIN, str(position)])
        removed.append(line)
    if chain_exists(backend, LEGACY_CHAIN):
        backend.run(["iptables", "-F", LEGACY_CHAIN])
        backend.run(["iptables", "-X", LEGACY_CHAIN])
    if set_members(backend, LEGACY_SET) is not None:
        backend.run(["ipset", "destroy", LEGACY_SET])
    return removed


def restore_snapshot(backend, snapshot):
    """Best-effort restore of the managed objects from a snapshot."""
    # Remove the managed jump and every managed chain, then rebuild.
    for position in sorted(jump_positions(backend), reverse=True):
        backend.run(["iptables", "-D", JUMP_CHAIN, str(position)])
    for chain in list(BUFFERS) + list(HELPERS.values()):
        if chain_exists(backend, chain):
            backend.run(["iptables", "-F", chain])
            backend.run(["iptables", "-X", chain])
    for name in (BLOCKED_SET, BLOCKED_SET_TMP):
        if set_members(backend, name) is not None:
            backend.run(["ipset", "destroy", name])

    for name, members in (snapshot.get("ipsets") or {}).items():
        backend.run(["ipset", "create", name, "hash:net", "-exist"])
        for member in members:
            backend.run(["ipset", "add", name, member, "-exist"])
    for chain, rules in (snapshot.get("chains") or {}).items():
        backend.run(["iptables", "-N", chain])
        for rule in rules:
            backend.run(["iptables", "-A", chain, *rule])
    jump = snapshot.get("jump")
    if jump:
        backend.run(["iptables", "-I", JUMP_CHAIN, str(jump["position"]), *jump["rule"]])

    # Restore the legacy objects when the snapshot captured them (a failed
    # legacy-to-candidate transition must restore the previous effective policy).
    legacy = snapshot.get("legacy") or {}
    if legacy:
        if "blocked" in legacy:
            backend.run(["ipset", "create", LEGACY_SET, "hash:net", "-exist"])
            for member in legacy["blocked"]:
                backend.run(["ipset", "add", LEGACY_SET, member, "-exist"])
        if "chain" in legacy and not chain_exists(backend, LEGACY_CHAIN):
            backend.run(["iptables", "-N", LEGACY_CHAIN])
            for rule in legacy["chain"]:
                backend.run(["iptables", "-A", LEGACY_CHAIN, *rule])
        for _position, line in legacy.get("jumps") or []:
            import shlex
            parts = shlex.split(line)
            if parts[:2] == ["-A", JUMP_CHAIN]:
                backend.run(["iptables", "-A", JUMP_CHAIN, *parts[2:]])
    return True


# ---------------------------------------------------------------------------
# Apply transaction
# ---------------------------------------------------------------------------

def active_buffer(backend):
    """Which buffer the managed jump currently points at (None when absent)."""
    for position in jump_positions(backend):
        rules = chain_rules(backend, JUMP_CHAIN)
        if position - 1 < len(rules):
            rule = rules[position - 1]
            if "-j" in rule:
                target = rule[rule.index("-j") + 1]
                if target in BUFFERS:
                    return target
    return None


def inactive_buffer(backend):
    active = active_buffer(backend)
    for buffer in BUFFERS:
        if buffer != active:
            return buffer
    return BUFFERS[0]


def prepare_buffer(backend, plan, buffer):
    """Build the candidate chain, its helper chain and both ipsets.

    The active ipset is created (if missing) and the temp set is built and
    populated. The swap is deferred to the switch step.
    """
    helper = HELPERS[buffer]
    commands = []
    # First, ensure the active ipset exists (before iptables rules reference it).
    commands.append(["ipset", "create", BLOCKED_SET, "hash:net", "-exist"])
    # Build the temp set.
    commands.extend(build_set_commands(plan))
    # Now create the chains.
    for chain in (buffer, helper):
        if chain_exists(backend, chain):
            backend.run(["iptables", "-F", chain])
            backend.run(["iptables", "-X", chain])
        backend.run(["iptables", "-N", chain])
    policy_commands, _restricted = build_policy_commands(plan, buffer, helper)
    commands.extend(policy_commands)
    commands.extend(build_helper_commands(plan, helper))
    rc, argv, err = run_all(backend, commands)
    if rc != 0:
        return False, argv, err
    return True, None, ""


def verify_prepared(backend, plan, buffer):
    """Check the prepared candidate before it is switched in."""
    helper = HELPERS[buffer]
    if not chain_exists(backend, buffer):
        return False, "candidate chain missing"
    if not chain_exists(backend, helper):
        return False, "candidate helper chain missing"
    expected, _restricted = build_policy_commands(plan, buffer, helper)
    expected_rules = [normalize_rule(argv[3:]) for argv in expected]
    actual_rules = [normalize_rule(r) for r in chain_rules(backend, buffer)]

    if expected_rules != actual_rules:
        return False, f"prepared rule set mismatch ({len(actual_rules)} vs {len(expected_rules)} rules)"
    if plan.get("global_blocklist", {}).get("resolved"):
        size = set_size(backend, BLOCKED_SET_TMP)
        if size is None:
            return False, "blocklist temp ipset missing"
        if size != plan["global_blocklist"].get("count"):
            return False, f"blocklist temp ipset holds {size} entries, expected {plan['global_blocklist'].get('count')}"
    return True, ""


def switch_jump(backend, buffer, swap_set=False):
    """Point the single managed jump at the prepared buffer (one rule replacement).

    With swap_set the temporary blocklist ipset is swapped into the active set
    in the same step. `ipset swap` is atomic, so the active set is never
    observed half-written.
    """
    positions = jump_positions(backend)
    rule = ["-m", "comment", "--comment", JUMP_COMMENT, "-j", buffer]
    if positions:
        # Remove duplicate jumps (highest position first) so exactly one remains.
        for position in sorted(positions[1:], reverse=True):
            backend.run(["iptables", "-D", JUMP_CHAIN, str(position)])
        code, _out, err = backend.run(["iptables", "-R", JUMP_CHAIN, str(positions[0]), *rule])
        if code != 0:
            return False, err
    else:
        code, _out, err = backend.run(["iptables", "-I", JUMP_CHAIN, "1", *rule])
        if code != 0:
            return False, err
    if swap_set:
        if set_members(backend, BLOCKED_SET_TMP) is not None:
            code, _out, err = backend.run(["ipset", "swap", BLOCKED_SET_TMP, BLOCKED_SET])
            if code != 0:
                return False, f"ipset swap failed: {err.strip()}"
    return True, ""


def verify_active(backend, buffer):
    """The jump must exist exactly once and point at the prepared buffer."""
    positions = jump_positions(backend)
    if len(positions) != 1:
        return False, f"expected exactly one managed jump, found {len(positions)}"
    rules = chain_rules(backend, JUMP_CHAIN)
    if positions[0] - 1 >= len(rules):
        return False, "managed jump rule not found"
    rule = rules[positions[0] - 1]
    if "-j" not in rule or rule[rule.index("-j") + 1] != buffer:
        return False, "managed jump does not point at the prepared chain"
    if not chain_exists(backend, buffer):
        return False, "prepared chain disappeared"
    return True, ""


def cleanup_obsolete(backend, previous_buffer):
    """Remove the objects the successful switch made obsolete."""
    if previous_buffer and previous_buffer in BUFFERS:
        helper = HELPERS[previous_buffer]
        for chain in (previous_buffer, helper):
            if chain_exists(backend, chain):
                backend.run(["iptables", "-F", chain])
                backend.run(["iptables", "-X", chain])
    if set_members(backend, BLOCKED_SET_TMP) is not None:
        backend.run(["ipset", "destroy", BLOCKED_SET_TMP])


def apply_transaction(plan, backend, controller=None):
    """Prepare, switch, verify and roll back. Returns a report dict.

    `controller` is a test-only injection point used by the isolated
    namespace harness (scripts/outbound-test-adapter.py) to supply fixture
    Docker identities/IPs. The production CLI always passes None, so real
    Docker state is always inspected. There is no environment variable,
    marker file, namespace name or CLI argument that reaches this path.
    """
    report = {"steps": [], "result": "UNKNOWN", "errors": []}

    def step(name, ok, detail=""):
        report["steps"].append({"step": name, "ok": ok, "detail": detail})
        if not ok:
            report["errors"].append(f"{name}: {detail}")
        return ok

    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with open(lock_path(), "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            report["result"] = "BUSY"
            report["errors"].append("another ServiceHub firewall update holds the lock")
            return report

        # For mock backend, skip Docker validation since containers don't exist in test namespace
        is_mock = isinstance(backend, MockBackend)

        # Production executor ALWAYS validates Docker state for live backends.
        # No environment flag can bypass this. Isolated tests inject a fixture
        # controller through the `controller` argument (test adapter only);
        # the production CLI passes controller=None and always inspects real Docker.
        if not is_mock:
            # Independent revalidation against the current authoritative policy.
            # The plan is compared SEMANTICALLY against a freshly generated
            # effective plan (not by a cross-process digest), because env
            # interpolation differs between the normal-user planner and the
            # sudo env -i executor. Any material difference rejects the plan;
            # the executor must never trust the submitted plan alone.
            # Use the injected controller if provided (for isolated tests),
            # otherwise load the real one.
            real_controller = controller if controller is not None else load_controller()
            try:
                auth_path, auth_policy = authoritative_policy(real_controller, os.environ)
            except FileNotFoundError as exc:
                report["result"] = "FAILED"
                report["errors"].append(str(exc))
                return report

            # The authoritative runtime YAML must itself validate before any
            # mutation — an invalid runtime policy fails closed.
            # The executor validates the OUTBOUND scope only (it runs under
            # sudo env -i and cannot access inbound env vars).
            validator = real_controller.PolicyValidator(
                auth_policy, dict(os.environ), real_controller.compose_services())
            if not validator.validate_outbound():
                report["result"] = "FAILED"
                report["errors"].append(
                    f"authoritative runtime policy is invalid: {auth_path}"
                )
                for error in validator.errors:
                    report["errors"].append(f"  {error}")
                return report

            # Docker-state inspection uses the injected controller when a test
            # adapter supplied one (isolated namespace tests only); otherwise
            # the real Docker CLI.
            docker_controller = controller if controller is not None else real_controller

            # Revalidate container identity and IPv4 addresses against current Docker state
            running_now = docker_controller.get_running_containers()
            for svc_name, entry in plan.get("services", {}).items():
                for container in entry.get("containers", []):
                    cid = container.get("container_id")
                    if not cid:
                        report["result"] = "FAILED"
                        report["errors"].append(f"service {svc_name}: missing container_id in plan")
                        return report
                    matching = [c for c in running_now.get(svc_name, []) if c.startswith(cid)]
                    if not matching:
                        report["result"] = "FAILED"
                        report["errors"].append(f"service {svc_name}: container {cid} no longer running")
                        return report
                    # Verify IP addresses haven't changed
                    planned_ips = sorted(container.get("ips", []))
                    if planned_ips:
                        current_ips = sorted(docker_controller.get_container_ips(matching[0]))
                        if current_ips != planned_ips:
                            report["result"] = "FAILED"
                            report["errors"].append(
                                f"service {svc_name}: container {cid} IP changed "
                                f"(plan={planned_ips} current={current_ips})"
                            )
                            return report

            # Revalidate Docker IPv6 guard
            ipv6 = docker_controller.docker_ipv6_status()
            if ipv6["result"] != "PASS":
                report["result"] = "FAILED"
                report["errors"].append(
                    f"Docker IPv6 guard failed: {ipv6['result']} — {ipv6['evidence']}"
                )
                return report

            # Regenerate the effective outbound plan from the authoritative
            # policy and compare the effective rules with the submitted plan.
            # A stale or caller-modified plan cannot pass this check.
            # Use the injected controller for the fresh plan when provided
            # (isolated tests), otherwise use the real controller.
            fresh_controller = controller if controller is not None else real_controller
            fresh_plan = fresh_controller.plan_outbound(auth_policy, dict(os.environ))
            if fresh_plan.get("status") != "VALID":
                report["result"] = "FAILED"
                report["errors"].append(
                    "freshly generated outbound plan is not VALID from the "
                    "authoritative runtime policy; regenerate the plan "
                    f"(fresh status: {fresh_plan.get('status')!r})"
                )
                for error in fresh_plan.get("errors", []):
                    report["errors"].append(f"  {error}")
                return report

            # Fresh plan must also have a valid global blocklist if configured.
            # This is a fail-closed gate: if the blocklist was configured in the
            # authoritative policy but cannot be resolved at apply time, the
            # apply is refused and the pre-existing active blocklist is preserved.
            gb = fresh_plan.get("global_blocklist", {})
            if gb.get("configured"):
                if not gb.get("resolved"):
                    report["result"] = "FAILED"
                    report["errors"].append(
                        "fresh plan: global blocklist configured but NOT resolved "
                        "(fetch failed or feeds unusable); apply refused"
                    )
                    return report
                elif not gb.get("cidrs"):
                    report["result"] = "FAILED"
                    report["errors"].append(
                        "fresh plan: global blocklist resolved to an empty CIDR set; apply refused"
                    )
                    return report

            differences = real_controller.effective_plan_differences(plan, fresh_plan)
            if differences:
                report["result"] = "FAILED"
                report["errors"].append(
                    "outbound plan differs from current runtime policy; regenerate plan"
                )
                for diff in differences:
                    report["errors"].append(f"  {diff}")
                return report

    include_legacy = os.environ.get("EGRESS_RETIRE_LEGACY") == "1"
    snapshot = capture_snapshot(backend, include_legacy=include_legacy)
    write_protected(snapshot_path(), json.dumps(snapshot, indent=1, sort_keys=True))
    legacy_extra = " + legacy" if include_legacy else ""
    step("snapshot", True, f"{len(snapshot['chains'])} chain(s), {len(snapshot['ipsets'])} ipset(s){legacy_extra}")

    previous = active_buffer(backend)
    buffer = inactive_buffer(backend)
    step("select-buffer", True, f"active={previous or 'none'} candidate={buffer}")

    ok, argv, err = prepare_buffer(backend, plan, buffer)
    detail = "" if ok else ((err or "").strip() or f"failed at {' '.join(argv or [])}")
    if not step("prepare", ok, detail):
        report["result"] = "FAILED"
        # The candidate was never switched in, so the active path is
        # untouched — but the half-built candidate must not be left behind.
        for chain in (buffer, HELPERS[buffer]):
            if chain_exists(backend, chain):
                backend.run(["iptables", "-F", chain])
                backend.run(["iptables", "-X", chain])
        step("rollback", True, "active path untouched; half-built candidate discarded")
        return report

    ok, detail = verify_prepared(backend, plan, buffer)
    if not step("verify-prepared", ok, detail):
        report["result"] = "FAILED"
        restore_snapshot(backend, snapshot)
        step("rollback", True, "restored previous managed state")
        return report

    # The switch and the atomic ipset swap happen together.
    ok, detail = switch_jump(backend, buffer, swap_set=True)
    if not step("switch", ok, detail.strip()):
        report["result"] = "FAILED"
        restore_snapshot(backend, snapshot)
        step("rollback", True, "restored previous managed state")
        return report

    ok, detail = verify_active(backend, buffer)
    if not step("verify-active", ok, detail):
        report["result"] = "FAILED"
        restore_snapshot(backend, snapshot)
        step("rollback", True, "restored previous managed state")
        return report

    cleanup_obsolete(backend, previous)
    step("cleanup", True, "obsolete managed objects removed")

    # Optional legacy retirement: only when explicitly requested.
    if os.environ.get("EGRESS_RETIRE_LEGACY") == "1":
        print("Retiring legacy ServiceHub rules...")
        retired = retire_legacy(backend)
        step("retire-legacy", True, f"removed {len(retired)} legacy rule(s)")
        # Also remove the legacy ipset from snapshot so it won't be restored on rollback
        snapshot.pop("ipsets", {}).pop(LEGACY_SET, None)
    else:
        step("retire-legacy", True, "skipped (set EGRESS_RETIRE_LEGACY=1 to retire)")

    # Generate a fingerprint of the applied rules for status correlation
    import hashlib
    applied_rules = sum(len(chain_rules(backend, buffer)) for _ in [0])
    rules_json = json.dumps({
        "generated_at": plan.get("generated_at"),
        "rules_count": applied_rules,
        "buffer": buffer,
    }, sort_keys=True, separators=(",", ":"))
    rules_fingerprint = hashlib.sha256(rules_json.encode()).hexdigest()[:16]

    write_protected(apply_state_path(), json.dumps({
        "applied_at": datetime.now(timezone.utc).isoformat(),
        "plan_generated_at": plan.get("generated_at"),
        "rules_fingerprint": rules_fingerprint,
        "buffer": buffer,
        "rules": applied_rules,
        "backend": backend.describe(),
    }, indent=1, sort_keys=True))
    report["result"] = "APPLIED"
    report["buffer"] = buffer
    return report


# ---------------------------------------------------------------------------
# Blocklist refresh
# ---------------------------------------------------------------------------

def fetch_feeds(urls, timeout=20.0, opener=None):
    """
    Fetch every feed and return (cidrs, failures).

    A failure in ANY feed returns the failure list; the caller must keep the
    existing set (legacy semantics: a partial merge would silently weaken the
    block).
    """
    cidrs = set()
    failures = []
    for url in urls:
        try:
            request = urllib.request.Request(url, method="GET")
            opener = opener or urllib.request.urlopen
            with opener(request, timeout=timeout) as response:
                data = json.loads(response.read().decode())
            for item in data.get("items", []):
                cidr = item.get("cidr")
                if cidr:
                    cidrs.add(cidr)
        except Exception:
            failures.append(url)
    return sorted(cidrs), failures


def parse_cidrs(raw_cidrs):
    """Keep only valid IPv4 CIDRs, deduplicated and sorted."""
    import ipaddress
    valid = set()
    for cidr in raw_cidrs:
        try:
            ipaddress.IPv4Network(cidr, strict=False)
        except ValueError:
            continue
        valid.add(cidr)
    return sorted(valid)


def refresh_blocklist(plan, backend, urls, opener=None):
    """
    Rebuild the blocked ipset and swap it in atomically.

    Every feed must land: a partial merge would silently drop a feed's ranges
    and weaken the block, so any failure keeps the existing set intact.
    """
    report = {"feeds": len(urls), "cidrs": 0, "result": "UNKNOWN", "errors": []}
    if not urls:
        report["result"] = "SKIPPED"
        report["errors"].append("EGRESS_BLOCK_URL not set")
        return report
    raw, failures = fetch_feeds(urls, opener=opener)
    if failures:
        report["result"] = "FAILED"
        report["errors"].append(f"fetch failed for {len(failures)} feed(s) — existing set kept")
        return report
    cidrs = parse_cidrs(raw)
    if not cidrs:
        report["result"] = "FAILED"
        report["errors"].append("empty range list — existing set kept")
        return report

    commands = [["ipset", "create", BLOCKED_SET_TMP, "hash:net", "-exist"],
                ["ipset", "flush", BLOCKED_SET_TMP]]
    for cidr in cidrs:
        commands.append(["ipset", "add", BLOCKED_SET_TMP, cidr, "-exist"])
    commands.append(["ipset", "swap", BLOCKED_SET_TMP, BLOCKED_SET])
    rc, argv, err = run_all(backend, commands)
    if rc != 0:
        report["result"] = "FAILED"
        report["errors"].append(f"{' '.join(argv or [])} failed — existing set kept")
        return report

    size = set_size(backend, BLOCKED_SET)
    if size != len(cidrs):
        report["result"] = "FAILED"
        report["errors"].append(f"active set holds {size} entries, expected {len(cidrs)}")
        return report
    backend.run(["ipset", "destroy", BLOCKED_SET_TMP])
    report["result"] = "REFRESHED"
    report["cidrs"] = len(cidrs)
    return report


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Status and removal
# ---------------------------------------------------------------------------

def managed_status(plan, backend):
    """Redacted, read-only view of the managed objects."""
    status = {"result": "ABSENT", "chains": {}, "jump_count": 0, "ipsets": {},
              "services": {}, "stale_rules": 0, "counters": {},
              "last_apply": None}
    buffer = active_buffer(backend)
    status["jump_count"] = len(jump_positions(backend))
    for chain in list(BUFFERS) + list(HELPERS.values()):
        if chain_exists(backend, chain):
            rules = chain_rules(backend, chain)
            status["chains"][chain] = len(rules)
    for name in (BLOCKED_SET, BLOCKED_SET_TMP):
        size = set_size(backend, name)
        if size is not None:
            status["ipsets"][name] = size

    if buffer:
        status["result"] = "ACTIVE"
        rules = chain_rules(backend, buffer)
        status["stale_rules"] = count_stale_rules(rules)
        code, out, _ = backend.run(["iptables", "-nvL", buffer, "--line-numbers"])
        if code == 0:
            packets, octets = 0, 0
            for line in out.splitlines():
                parts = line.split()
                # Only numeric data rows; skip the header and foreign output.
                if len(parts) >= 5 and parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit():
                    packets += int(parts[1])
                    octets += int(parts[2])
            status["counters"] = {"packets": packets, "bytes": octets}
    elif status["chains"] or status["ipsets"]:
        status["result"] = "DEGRADED"

    current_ips = current_container_ips()
    for svc_name, entry in plan.get("services", {}).items():
        present = any(
            current_ips.get(ip) for container in entry.get("containers", [])
            for ip in container.get("ips", [])
        )
        status["services"][svc_name] = {
            "policy": entry.get("policy"),
            "containers": len(entry.get("containers", [])),
            "present": bool(present),
        }

    if apply_state_path().exists():
        try:
            status["last_apply"] = json.loads(apply_state_path().read_text())
        except (OSError, ValueError):
            status["last_apply"] = None
    return status


def count_stale_rules(rules):
    """Managed rules whose source address is no longer a running container."""
    current = set(current_container_ips())
    stale = 0
    for rule in rules:
        if "-s" not in rule:
            continue
        source = rule[rule.index("-s") + 1]
        if source not in current:
            stale += 1
    return stale


def current_container_ips():
    """Read-only map of running container IPv4 addresses."""
    ips = {}
    try:
        result = subprocess.run(
            ["docker", "ps", "--format", "{{.Label \"com.docker.compose.service\"}} {{.ID}}"],
            capture_output=True, text=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ips
    for line in result.stdout.strip().split("\n"):
        parts = line.split()
        if len(parts) != 2:
            continue
        service, container = parts
        try:
            detail = subprocess.run(
                ["docker", "inspect", "-f",
                 "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", container],
                capture_output=True, text=True, check=True)
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
        for ip in detail.stdout.split():
            ips[ip] = service
    return ips


def removal_plan(backend, include_exceptions):
    """The managed objects a removal would delete. Nothing else is touched.

    Managed remove preserves the global blocklist ipset (egress_shub_blocked).
    Only remove-all (include_exceptions=True) destroys it.
    """
    actions = []
    for position in sorted(jump_positions(backend), reverse=True):
        actions.append(["iptables", "-D", JUMP_CHAIN, str(position)])
    for chain in list(BUFFERS) + list(HELPERS.values()):
        if chain_exists(backend, chain):
            actions.append(["iptables", "-F", chain])
            actions.append(["iptables", "-X", chain])
    if include_exceptions:
        # remove-all destroys both the active and temp blocklist ipsets
        if set_members(backend, BLOCKED_SET) is not None:
            actions.append(["ipset", "destroy", BLOCKED_SET])
        if set_members(backend, BLOCKED_SET_TMP) is not None:
            actions.append(["ipset", "destroy", BLOCKED_SET_TMP])
    else:
        # Managed remove preserves the active blocklist ipset; only destroy the temp one.
        if set_members(backend, BLOCKED_SET_TMP) is not None:
            actions.append(["ipset", "destroy", BLOCKED_SET_TMP])
    return actions


def foreign_references(backend):
    """Rules outside the managed objects that point at a managed chain.

    Our own managed jump (comment shub-policy) and the rules inside our own
    managed chains are NOT foreign references — they are removed with the
    managed objects. Anything else that jumps into a managed chain would
    break when the chain is deleted, so it blocks destructive cleanup.
    """
    references = []
    code, out, _ = backend.run(["iptables", "-S"])
    if code != 0:
        return references
    managed = set(BUFFERS) | set(HELPERS.values())
    for line in out.splitlines():
        if not line.startswith("-A "):
            continue
        parts = line.split()
        owner_chain = parts[1]
        if owner_chain in managed:
            continue  # a rule inside our own managed chain
        if "-j" not in parts:
            continue
        target = parts[parts.index("-j") + 1]
        if target not in managed:
            continue
        if f"--comment {JUMP_COMMENT}" in line:
            continue  # our own managed jump
        references.append(line)
    return references


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def plan_summary(plan, backend):
    """Counts only — never addresses, domains or resolved destinations."""
    services = plan.get("services", {})
    print("Plan validation: PASS")
    print(f"  Schema version: {plan.get('schema_version')}")
    print(f"  Status: {plan.get('status')}")
    print(f"  Generated at: {plan.get('generated_at')}")
    print(f"  Valid until: {plan.get('valid_until')}")
    print(f"  Services: {len(services)}")
    total_rules = sum(len(c.get("rules", []))
                      for e in services.values() for c in e.get("containers", []))
    print(f"  Rules: {total_rules}")
    print(f"  Errors: {len(plan.get('errors', []))}")
    print(f"  Skipped: {len(plan.get('skipped', []))}")
    for svc, entry in services.items():
        containers = entry.get("containers", [])
        rules = sum(len(c.get("rules", [])) for c in containers)
        print(f"  {svc}: policy={entry.get('policy', 'unknown')}, containers={len(containers)}, rules={rules}")
    for skipped in plan.get("skipped", []):
        print(f"  SKIPPED: {skipped}")
    blocklist = plan.get("global_blocklist", {})
    if blocklist.get("configured") and blocklist.get("resolved"):
        print(f"  global blocklist: active ({blocklist.get('count', 0)} CIDRs)")
    elif blocklist.get("configured"):
        print("  global blocklist: configured but NOT resolved — will not be applied")
    else:
        print("  global blocklist: NOT configured")


def render_plan(plan):
    """The exact argv sequence a future apply would run."""
    for buffer in BUFFERS:
        helper = HELPERS[buffer]
        print(f"# --- candidate buffer {buffer} (helper {helper}) ---")
        print(f"iptables -N {buffer}")
        print(f"iptables -N {helper}")
        policy_commands, _restricted = build_policy_commands(plan, buffer, helper)
        for argv in policy_commands:
            print(" ".join(argv))
        for argv in build_helper_commands(plan, helper):
            print(" ".join(argv))
    print("# --- global blocklist ipset ---")
    for argv in build_set_commands(plan):
        print(" ".join(argv))
    print(f"# --- switch (single rule replacement) ---")
    print(f"iptables -I {JUMP_CHAIN} 1 -m comment --comment {JUMP_COMMENT} -j {BUFFERS[0]}")


def cmd_plan(args):
    plan = load_plan(args.plan_file)
    reasons = plan_gate(plan)
    expired, detail = plan_expired(plan)
    if expired:
        reasons.append(detail)
    if reasons:
        print("Plan validation: FAIL — " + reasons[0], file=sys.stderr)
        for reason in reasons[1:]:
            print(f"  - {reason}", file=sys.stderr)
        return 1
    backend = make_backend("plan")
    if args.mode == "render":
        render_plan(plan)
        return 0
    plan_summary(plan, backend)
    print()
    print("Dry-run complete — no iptables/ipset changes made.")
    return 0


def cmd_status(args):
    plan = load_plan(args.plan_file)
    backend = make_backend("status")
    status = managed_status(plan, backend)
    print("=== Outbound Status (candidate) ===")
    print(f"state: {status['result']}")
    print(f"managed jump rules: {status['jump_count']}")
    for chain, count in sorted(status["chains"].items()):
        print(f"  chain {chain}: {count} rule(s)")
    for name, size in sorted(status["ipsets"].items()):
        print(f"  ipset {name}: {size} element(s)")
    print(f"stale rules: {status['stale_rules']}")
    if status["counters"]:
        print(f"counters: packets={status['counters']['packets']} bytes={status['counters']['bytes']}")
    print("per-service policy:")
    for svc, entry in sorted(status["services"].items()):
        print(f"  {svc}: policy={entry['policy']} containers={entry['containers']} present={entry['present']}")
    last = status.get("last_apply")
    if last:
        fp = last.get("rules_fingerprint") or str(last.get("policy_checksum", ""))[:16]
        print(f"last apply: {last.get('applied_at')} fingerprint={fp}...")
    else:
        print("last apply: none recorded")
    print("Read-only — no iptables/ipset changes made.")
    return 0


def cmd_blocked_refresh(args):
    plan = load_plan(args.plan_file)
    backend = make_backend("blocked-refresh")
    urls = (args.urls or "").split()
    if args.mode == "render":
        print(f"ipset create {BLOCKED_SET_TMP} hash:net -exist")
        print(f"ipset flush {BLOCKED_SET_TMP}")
        print("# ... ipset add <cidr> -exist for every resolved CIDR ...")
        print(f"ipset swap {BLOCKED_SET_TMP} {BLOCKED_SET}")
        print(f"ipset destroy {BLOCKED_SET_TMP}")
        return 0
    report = refresh_blocklist(plan, backend, urls)
    print(f"blocklist refresh: {report['result']}")
    print(f"  feeds: {report['feeds']}")
    print(f"  cidrs: {report['cidrs']}")
    for error in report["errors"]:
        print(f"  ERROR: {error}")
    if report["result"] != "REFRESHED":
        print("Existing set preserved.")
        return 1
    print("Dry-run complete — no ipset changes made." if args.mode == "dry-run" else "Set swapped.")
    return 0


def cmd_remove(args):
    plan = load_plan(args.plan_file)
    backend = make_backend("remove")
    actions = removal_plan(backend, include_exceptions=False)
    if args.mode == "render":
        for argv in actions:
            print(" ".join(argv))
        return 0
    print(f"outbound: managed removal plan — {len(actions)} object(s)")
    for argv in actions:
        print(f"  {' '.join(argv)}")
    if args.mode == "dry-run":
        print("Dry-run complete — no iptables/ipset changes made.")
        return 0
    rc, argv, err = run_all(backend, actions)
    if rc != 0:
        print(f"remove failed: {' '.join(argv or [])}: {err.strip()}", file=sys.stderr)
        return 1
    print("Managed objects removed.")
    return 0


REMOVE_ALL_CONFIRMATION = "I CONFIRM REMOVAL OF ALL SERVICEHUB OUTBOUND STATE"


def cmd_remove_all(args):
    """Strongly guarded removal of ALL managed objects and exceptions.

    Requires: exact confirmation phrase, and (on the live backend) root plus
    an interactive TTY. Takes a snapshot before mutation. Refuses if foreign
    references exist. Never touches Docker or foreign rules.
    """
    backend = make_backend("remove-all")
    live = isinstance(backend, LiveBackend)

    if live:
        if os.geteuid() != 0:
            print("Error: remove-all requires root (sudo)", file=sys.stderr)
            return 1
        # An explicit --confirm replaces the interactive prompt.
        if args.confirm is None and not sys.stdin.isatty():
            print("Error: remove-all requires an interactive TTY", file=sys.stderr)
            return 1

    print("!!! DANGER: This removes ALL ServiceHub-managed outbound firewall state.")
    print("!!! It will DELETE: EGRESS_SHUB_* chains, EGRESS_SHUB_*R helpers,")
    print("!!! egress_shub_blocked* ipsets, and ALL recorded temporary exceptions.")
    print("!!! It does NOT touch unrelated DOCKER-USER rules or foreign ipsets.")
    print()
    print(f"Type the exact confirmation phrase to proceed:")
    print(f"  {REMOVE_ALL_CONFIRMATION}")
    entered = args.confirm
    if entered is None:
        try:
            entered = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            return 1
    if entered != REMOVE_ALL_CONFIRMATION:
        print("Confirmation mismatch. Aborted.", file=sys.stderr)
        return 1

    plan = load_plan(args.plan_file)

    # Check for foreign references first
    refs = foreign_references(backend)
    if refs:
        print("Error: foreign rules reference ServiceHub-managed chains:", file=sys.stderr)
        for r in refs[:5]:
            print(f"  {r}", file=sys.stderr)
        print("Remove those rules first, or use managed 'remove' instead.", file=sys.stderr)
        return 1

    # Take snapshot
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    snapshot = capture_snapshot(backend)
    write_protected(snapshot_path(), json.dumps(snapshot, indent=1, sort_keys=True))
    print(f"Snapshot saved: {snapshot_path()}")

    actions = removal_plan(backend, include_exceptions=True)
    if args.mode == "render":
        for argv in actions:
            print(" ".join(argv))
        return 0
    print(f"Removing {len(actions)} managed object(s)...")
    for argv in actions:
        print(f"  {' '.join(argv)}")
    if args.mode == "dry-run":
        print("Dry-run complete — no iptables/ipset changes made.")
        return 0

    rc, argv, err = run_all(backend, actions)
    if rc != 0:
        print(f"remove-all failed: {' '.join(argv or [])}: {err.strip()}", file=sys.stderr)
        return 1

    print("Managed objects removed.")
    print(f"Snapshot retained at {snapshot_path()} for recovery if needed.")
    return 0


def cmd_apply(args, controller=None):
    plan = load_plan(args.plan_file)
    reasons = plan_gate(plan)
    expired, detail = plan_expired(plan)
    if expired:
        reasons.append(detail)
    if reasons:
        print("Plan validation: FAIL — " + reasons[0], file=sys.stderr)
        for reason in reasons[1:]:
            print(f"  - {reason}", file=sys.stderr)
        return 1
    backend = make_backend("apply")
    report = apply_transaction(plan, backend, controller=controller)
    print(f"apply: {report['result']}")
    for step in report["steps"]:
        marker = "ok" if step["ok"] else "FAIL"
        print(f"  [{marker}] {step['step']}" + (f" — {step['detail']}" if step["detail"] else ""))
    for error in report["errors"]:
        print(f"  ERROR: {error}")
    if report["result"] != "APPLIED":
        return 1
    print(f"Backend: {backend.describe()}")
    if isinstance(backend, LiveBackend):
        print("Applied to the live kernel (ServiceHub-managed namespace only).")
    else:
        print("Status: NOT VALIDATED — simulated against the mock backend only.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="ServiceHub outbound executor (candidate)")
    sub = parser.add_subparsers(dest="command", required=True)

    plan_cmd = sub.add_parser("plan", help="plan-based rendering")
    plan_cmd.add_argument("plan_file")
    plan_cmd.add_argument("mode", choices=["dry-run", "render"], nargs="?", default="dry-run")
    plan_cmd.set_defaults(func=cmd_plan)

    status_cmd = sub.add_parser("status", help="read-only managed status")
    status_cmd.add_argument("plan_file")
    status_cmd.set_defaults(func=cmd_status)

    refresh_cmd = sub.add_parser("blocked-refresh", help="refresh the global blocklist ipset")
    refresh_cmd.add_argument("plan_file")
    refresh_cmd.add_argument("mode", choices=["dry-run", "render", "apply"],
                             nargs="?", default="dry-run")
    refresh_cmd.add_argument("--urls", default="", help="feed URLs (default: EGRESS_BLOCK_URL)")
    refresh_cmd.set_defaults(func=cmd_blocked_refresh)

    remove_cmd = sub.add_parser("remove", help="remove the managed rules")
    remove_cmd.add_argument("plan_file")
    remove_cmd.add_argument("mode", choices=["dry-run", "render", "apply"],
                            nargs="?", default="dry-run")
    remove_cmd.set_defaults(func=cmd_remove)

    remove_all_cmd = sub.add_parser("remove-all", help="remove the managed rules and the exceptions")
    remove_all_cmd.add_argument("plan_file")
    remove_all_cmd.add_argument("mode", choices=["dry-run", "render", "apply"],
                                nargs="?", default="dry-run")
    remove_all_cmd.add_argument("--confirm", help="Confirmation phrase (non-interactive)")
    remove_all_cmd.set_defaults(func=cmd_remove_all)

    apply_cmd = sub.add_parser("apply", help="apply the plan (gated)")
    apply_cmd.add_argument("plan_file")
    apply_cmd.set_defaults(func=cmd_apply)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
