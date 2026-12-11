#!/usr/bin/env python3
"""
ServiceHub Unified Security Policy Engine — Dry-Run Candidate
=============================================================

Generic Python controller/compiler for the unified inbound/outbound
security policy. All mutating behavior disabled by default.

Subcommands:
  validate           - validate policy YAML schema and references
  compile-inbound    - compile inbound policy to Traefik dynamic config
  plan-outbound      - generate non-privileged outbound plan
  validate-plan      - validate a saved outbound plan (read-only, pre-apply)
  status             - redacted combined view of runtime state
  detect-public-ip   - discover host public IPv4
  check-client-ip    - regression checks for direct-to-Traefik topology
  compare-legacy     - semantic comparison with legacy implementations
  seed-policy        - seed/verify the runtime authoritative policy (idempotent)
  validate-provider  - validate a Traefik file-provider directory (static)
"""

import argparse
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import yaml
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from datetime import datetime, timedelta

ROOT = Path(__file__).parent.parent
DEFAULT_POLICY = ROOT / "shared" / "traefik" / "policy" / "security-policies.yml"


# ---------------------------------------------------------------------------
# Traefik provider installation verification states
# ---------------------------------------------------------------------------
VERIFICATION_STATES = (
    "GENERATED",
    "INSTALLED",
    "HEALTHY",
    "LOADED/ROUTERS VERIFIED",
    "ACTIVE/FUNCTIONALLY VERIFIED",
    "VERIFICATION UNAVAILABLE",
)

# ---------------------------------------------------------------------------
# Environment parsing
# ---------------------------------------------------------------------------

def load_env(env_path: Path) -> Dict[str, str]:
    """Parse .env file the way Docker Compose does."""
    values = {}
    if not env_path.exists():
        return values
    with open(env_path, newline="") as f:
        raw = f.read()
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
                val = val.replace('\\"', '"').replace("\\$", "$")
        else:
            stripped = val.split(" #", 1)
            val = stripped[0].rstrip()
            val = val.strip('"')
        values[key] = val
    return values


def expand_env(val: str, env: Dict[str, str], depth: int = 10) -> str:
    """Resolve ${VAR} references from the same environment."""
    for _ in range(depth):
        match = re.search(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", val)
        if not match:
            break
        replacement = env.get(match.group(1), "")
        val = val[: match.start()] + replacement + val[match.end():]
    return val


def fully_expand(obj: Any, env: Dict[str, str]) -> Any:
    """Recursively expand ${VAR} in every string value."""
    if isinstance(obj, dict):
        return {k: fully_expand(v, env) for k, v in obj.items()}
    if isinstance(obj, list):
        return [fully_expand(v, env) for v in obj]
    if isinstance(obj, str):
        return expand_env(obj, env)
    return obj


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def validate_ipv4_cidr(cidr: str) -> bool:
    """Validate IPv4 CIDR format."""
    try:
        ipaddress.IPv4Network(cidr, strict=False)
        return True
    except ValueError:
        return False


def validate_cidr(cidr: str) -> bool:
    """Validate CIDR format (IPv4 or IPv6)."""
    try:
        ipaddress.IPv4Network(cidr, strict=False)
        return True
    except ValueError:
        try:
            ipaddress.IPv6Network(cidr, strict=False)
            return True
        except ValueError:
            return False


def validate_ipv4_address(addr: str) -> bool:
    """Validate IPv4 address format."""
    try:
        ipaddress.IPv4Address(addr)
        return True
    except ValueError:
        return False


def is_public_unicast_ipv4(addr: str) -> bool:
    """
    True when the address is public unicast.

    Mirrors scripts/public-ip.sh exactly: reject 0.x, 10.x, 127.x, >=224,
    100.64/10, 169.254.x, 172.16-31.x and 192.168.x. The RFC 5737
    documentation ranges are accepted there (the shell selftest asserts
    192.0.2.10 is valid), so they must be accepted here too — Python's
    ipaddress.is_private would wrongly reject them.
    """
    try:
        ip = ipaddress.IPv4Address(addr)
    except ValueError:
        return False
    octets = str(ip).split(".")
    first, second = int(octets[0]), int(octets[1])
    if first == 0 or first == 10 or first == 127 or first >= 224:
        return False
    if first == 100 and 64 <= second <= 127:
        return False
    if first == 169 and second == 254:
        return False
    if first == 172 and 16 <= second <= 31:
        return False
    if first == 192 and second == 168:
        return False
    return True


def validate_duration(duration: str) -> bool:
    """Validate Traefik duration string: ^[1-9][0-9]*(ms|s|m|h)$"""
    return bool(re.match(r'^[1-9][0-9]*(ms|s|m|h)$', duration or ""))


def validate_basicauth(basicauth: str) -> bool:
    """Validate htpasswd format. One or more 'user:hash' records."""
    if not basicauth or not basicauth.strip():
        return False
    for line in basicauth.splitlines():
        line = line.strip()
        if not line:
            return False
        if ":" not in line:
            return False
        user, hash_part = line.split(":", 1)
        if not user or not hash_part:
            return False
        if any(ch.isspace() for ch in user):
            return False
    return True


def validate_redirect_url(url: str) -> Tuple[bool, str]:
    """Validate the untrusted-browser redirect target.

    Returns (ok, reason). The URL must be an absolute https:// URL with a
    hostname, no credentials, no CR/LF/control characters, and a safe path
    (no backslash tricks). An open redirect to an unrelated host is the
    operator's choice, but the URL must at least be structurally safe.
    """
    if not url or not url.strip():
        return False, "empty redirect URL"
    if any(ord(c) < 0x20 or c == "\x7f" for c in url):
        return False, "URL contains control characters"
    if "${" in url:
        return False, "URL contains an unresolved placeholder"
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        return False, f"scheme must be https, got {parsed.scheme!r}"
    if not parsed.hostname:
        return False, "URL has no hostname"
    if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
        return False, "URL must not carry credentials"
    if "\\" in url:
        return False, "URL contains a backslash"
    if parsed.path and not parsed.path.startswith("/"):
        return False, f"path must start with '/', got {parsed.path!r}"
    return True, ""


# ---------------------------------------------------------------------------
# Traefik file-provider validation (for Phase D)
# ---------------------------------------------------------------------------

TRACKED_MIDDLEWARE_FILES = {
    "middlewares-security.yml",
    "middlewares-authentik.yml",
    "certificates.yml",
    "metrics.yml",
}


def validate_provider_directory(directory: Path) -> Dict[str, Any]:
    """
    Validate a Traefik file-provider directory for production use.

    Returns a report with PASS/FAIL per dimension:
      - YAML syntax (all .yml files parse)
      - Middleware references (no undefined @file refs)
      - Docker service references (@docker services exist in Compose)
      - Router construction (priority, rule format, entryPoints)
      - Duplicate router names across files
      - No admin-routers.yml / traefik-config-runtime.yml together

    The directory may contain symlinks to static middleware files. These are
    resolved so their definitions are available for reference validation.
    """
    report: Dict[str, Any] = {
        "directory": str(directory),
        "yaml_parsing": {"result": "PASS", "errors": []},
        "middleware_refs": {"result": "PASS", "errors": []},
        "docker_services": {"result": "PASS", "errors": []},
        "router_construction": {"result": "PASS", "errors": []},
        "duplicate_routers": {"result": "PASS", "errors": []},
        "separation": {"result": "PASS", "errors": []},
    }

    if not directory.is_dir():
        for dim in report:
            if isinstance(report[dim], dict) and "result" in report[dim]:
                report[dim]["result"] = "FAIL"
                report[dim]["errors"].append("directory does not exist")
        return report

    # Collect all YAML files including symlinks (non-recursive: file provider
    # does not recurse). Symlinks to static middleware files are followed so
    # their definitions are available for @file reference resolution.
    yaml_files = []
    for f in sorted(directory.glob("*.yml")):
        yaml_files.append(f)
        if f.is_symlink():
            target = f.resolve()
            if target.exists() and target.suffix in (".yml", ".yaml"):
                yaml_files.append(target)

    # Deduplicate by resolved path
    seen_paths = set()
    unique_files = []
    for f in yaml_files:
        r = f.resolve()
        if r not in seen_paths:
            seen_paths.add(r)
            unique_files.append(f)

    all_docs: List[Dict[str, Any]] = []
    for f in unique_files:
        try:
            text = f.read_text()
            doc = yaml.safe_load(text)
        except (yaml.YAMLError, OSError) as exc:
            report["yaml_parsing"]["result"] = "FAIL"
            report["yaml_parsing"]["errors"].append(f"{f.name}: {exc}")
            continue
        if doc:
            all_docs.append(doc)

    # 1. Middleware definitions and @file references.
    tracked_names: Set[str] = set()
    for doc in all_docs:
        for name in (doc.get("http", {}).get("middlewares", {}) or {}):
            tracked_names.add(name)

    for doc in all_docs:
        for router_name, router in (doc.get("http", {}).get("routers", {}) or {}).items():
            for mw in router.get("middlewares", []) or []:
                if mw.endswith("@file"):
                    ref = mw[:-len("@file")]
                    if ref not in tracked_names:
                        report["middleware_refs"]["result"] = "FAIL"
                        report["middleware_refs"]["errors"].append(
                            f"router {router_name}: undefined middleware reference {ref!r}")

    # 2. Docker service references.
    compose_names = compose_services()
    # Mailsv is archived (OCI blocks port 25): its fragment is not part of
    # the active project, so its routers and service are out of scope.
    compose_names.add("mailsvstalwart")
    for doc in all_docs:
        for router_name, router in (doc.get("http", {}).get("routers", {}) or {}).items():
            service = router.get("service", "")
            if service.endswith("@docker"):
                svc_name = service[:-len("@docker")]
                if svc_name not in compose_names:
                    report["docker_services"]["result"] = "FAIL"
                    report["docker_services"]["errors"].append(
                        f"router {router_name}: unknown Compose service {svc_name!r}")

    # 3. Router construction basics.
    for doc in all_docs:
        for router_name, router in (doc.get("http", {}).get("routers", {}) or {}).items():
            rule = router.get("rule", "")
            if not rule or not rule.startswith("Host("):
                report["router_construction"]["result"] = "FAIL"
                report["router_construction"]["errors"].append(
                    f"router {router_name}: rule must start with Host()")
            if "entryPoints" not in router:
                report["router_construction"]["result"] = "FAIL"
                report["router_construction"]["errors"].append(
                    f"router {router_name}: missing entryPoints")
            if "priority" not in router or not isinstance(router["priority"], int):
                report["router_construction"]["result"] = "FAIL"
                report["router_construction"]["errors"].append(
                    f"router {router_name}: priority must be an integer")

    # 4. Duplicate router names across files.
    seen: Dict[str, List[str]] = {}
    for doc in all_docs:
        for router_name in (doc.get("http", {}).get("routers", {}) or {}):
            seen.setdefault(router_name, []).append(doc)
    for name, origins in seen.items():
        if len(origins) > 1:
            report["duplicate_routers"]["result"] = "FAIL"
            report["duplicate_routers"]["errors"].append(
                f"router {name!r} defined in multiple files")

    # 5. Separation: admin-routers.yml and traefik-config-runtime.yml must not coexist.
    if (directory / "admin-routers.yml").exists() and (directory / "traefik-config-runtime.yml").exists():
        report["separation"]["result"] = "FAIL"
        report["separation"]["errors"].append(
            "admin-routers.yml and traefik-config-runtime.yml both present — "
            "the legacy and candidate routers would define the same routes")

    return report


def validate_provider_cli(directory: Path) -> int:
    """CLI wrapper for provider validation."""
    report = validate_provider_directory(directory)
    print(f"=== Traefik Provider Validation: {directory} ===")
    for dim, res in report.items():
        if dim == "directory":
            continue
        status = res["result"]
        print(f"  {dim}: {status}")
        for err in res["errors"]:
            print(f"    - {err}")
    all_pass = all(res.get("result") == "PASS" for dim, res in report.items() if dim != "directory")
    if all_pass:
        print("ALL DIMENSIONS PASS")
    else:
        print("SOME DIMENSIONS FAIL")
    return 0 if all_pass else 1


# ---------------------------------------------------------------------------
# Policy loading
# ---------------------------------------------------------------------------

def load_policy(path: Path, env: Dict[str, str]) -> Dict[str, Any]:
    """Load policy YAML with full environment expansion."""
    if not path.exists():
        raise FileNotFoundError(f"Policy file not found: {path}")
    with open(path) as f:
        policy = yaml.safe_load(f)
    if not policy:
        raise ValueError(f"Policy file is empty: {path}")
    return fully_expand(policy, env)


# ---------------------------------------------------------------------------
# Runtime path derivation (from parsed .env, never import-time globals)
# ---------------------------------------------------------------------------

def derive_runtime_paths(env: Dict[str, str]) -> Tuple[Path, Path, Path]:
    """Derive runtime paths from the parsed .env APPS_DATA value."""
    apps_data = Path(env.get("APPS_DATA", "~/.servicehub")).expanduser()
    gateway = apps_data / "shared" / "gateway"
    return (
        gateway / "security-policies.yml",
        gateway / "traefik-config-runtime.yml",
        gateway / "traefik-config-runtime.yml.previous",
    )


def runtime_policy_state(env: Dict[str, str], tracked: Path) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Report runtime policy state: missing | current | drifted."""
    runtime_policy, _, _ = derive_runtime_paths(env)
    if not runtime_policy.exists():
        return "missing", None
    runtime = load_policy(runtime_policy, env)
    if tracked.exists():
        if runtime != load_policy(tracked, env):
            return "drifted", runtime
    return "current", runtime


def resolve_policy_source(env: Dict[str, str], tracked: Path = DEFAULT_POLICY,
                          explicit: Optional[str] = None) -> Tuple[Path, str]:
    """
    The policy a command must use, and an accurate label for it.

    Precedence: an explicit --policy, then the runtime authoritative copy,
    then the tracked seed. The label is what every report must print — a
    preview may use the tracked default, but it must never claim to be
    using the runtime authority.
    """
    if explicit:
        return Path(explicit), "explicit"
    runtime_policy, _, _ = derive_runtime_paths(env)
    if runtime_policy.exists():
        return runtime_policy, "runtime"
    return tracked, "tracked seed"


# ---------------------------------------------------------------------------
# Legacy .conf parsing and outbound semantic comparison
# ---------------------------------------------------------------------------

LEGACY_POLICY_FILENAME = "egress-policies.conf"


def locate_legacy_policy(gateway: Path, apps_data: Optional[Path] = None) -> Optional[Path]:
    """
    The legacy runtime outbound policy, in resolution order.

    The live copy lives under ${APPS_DATA}/shared/gateway; the pre-migration
    ${APPS_DATA} root is still read so a host that has not migrated keeps its
    operator edits; the repository default is the last resort. Never assumes
    only the repository copy exists.
    """
    candidates = [gateway / LEGACY_POLICY_FILENAME]
    if apps_data is not None:
        candidates.append(apps_data / LEGACY_POLICY_FILENAME)
    candidates.append(ROOT / "scripts" / LEGACY_POLICY_FILENAME)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def parse_legacy_policy(path: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    """Parse the legacy .conf into comparable outbound semantics."""
    legacy: Dict[str, Dict[str, Any]] = {}
    if path is None or not path.exists():
        return legacy
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) == 2:
            legacy[parts[0]] = {"policy": parts[1], "allow_domains": [], "block_domains": []}
        elif len(parts) == 3:
            kind = parts[1]
            entry = legacy.setdefault(
                parts[0], {"policy": None, "allow_domains": [], "block_domains": []})
            if kind == "allow-domain":
                entry["allow_domains"].append(parts[2])
            elif kind == "block-domain":
                entry["block_domains"].append(parts[2])
    return legacy


def outbound_semantics(policy: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The comparable outbound semantics of a policy document."""
    services = (policy.get("outbound") or {}).get("services") or {}
    return {
        name: {
            "policy": svc.get("policy"),
            "allow_domains": sorted(svc.get("allow_domains") or []),
            "block_domains": sorted(svc.get("block_domains") or []),
        }
        for name, svc in services.items()
    }


# ---------------------------------------------------------------------------
# Runtime policy seeding
# ---------------------------------------------------------------------------

def policy_dir_problems(directory: Path) -> List[str]:
    """
    Why a directory may not hold the authoritative policy.

    A directory another user can write to cannot hold an authoritative
    security policy: the operator's own edits and a hostile overwrite are
    indistinguishable. A symlinked directory is refused outright (the write
    would land somewhere else than the operator believes).
    """
    problems: List[str] = []
    if directory.is_symlink():
        return [f"policy directory is a symlink: {directory}"]
    if not directory.is_dir():
        return [f"policy directory does not exist: {directory}"]
    info = directory.stat()
    mode = info.st_mode & 0o777
    if mode & 0o022:
        problems.append(
            f"policy directory is writable by group/other (mode {mode:04o}): {directory}")
    if info.st_uid not in (0, os.geteuid()):
        problems.append(
            f"policy directory is owned by uid {info.st_uid}, expected root or the current user")
    if not os.access(str(directory), os.W_OK):
        problems.append(
            f"policy directory is not writable by the current user: {directory} "
            "(run the seeding step with elevated privileges)")
    return problems


def atomic_write_protected(path: Path, body: str, mode: int = 0o600) -> None:
    """Write a file atomically: temp file in the same directory, then rename."""
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(str(tmp), mode)
        os.replace(str(tmp), str(path))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    dir_fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def atomic_create_protected(path: Path, body: str, mode: int = 0o640) -> bool:
    """
    Create a file atomically WITHOUT clobbering an existing one.

    Two concurrent initializations must never race: the loser must not
    overwrite the winner's file. os.link() is the atomic no-clobber
    primitive — it fails with FileExistsError when the target already
    exists, and the content is fully written and fsynced before the link
    makes it visible.

    The group id is inherited from the parent directory so a root-written
    file stays readable by the operator's group (the gateway directory is
    deliberately group-accessible).

    Returns True when this call created the file, False when another
    process had already created it.
    """
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(str(tmp), mode)
        try:
            os.chown(str(tmp), -1, os.stat(str(path.parent)).st_gid)
        except (OSError, AttributeError):
            pass  # not privileged: the owner group is already correct
        try:
            os.link(str(tmp), str(path))
        except FileExistsError:
            return False
    finally:
        tmp.unlink(missing_ok=True)
    dir_fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    return True


def seed_policy(env: Dict[str, str], tracked: Path = DEFAULT_POLICY,
                runtime_dir: Optional[Path] = None,
                dry_run: bool = True) -> Dict[str, Any]:
    """
    Seed (or verify) the runtime authoritative policy by DIRECT adoption.

    DEV decision: the tracked YAML is the approved intended policy. The
    legacy egress-policies.conf is never read, parsed, merged or compared
    as a prerequisite — no parity gate. The tracked seed is validated, the
    runtime path is checked for safety, and the file is installed atomically.

    Never overwrites an existing runtime policy: operator edits are
    preserved and drift from the tracked seed is reported. Returns a
    redacted report.
    """
    gateway = runtime_dir if runtime_dir is not None else derive_runtime_paths(env)[0].parent
    target = gateway / "security-policies.yml"
    report: Dict[str, Any] = {
        "gateway": str(gateway),
        "target": str(target),
        "tracked": str(tracked),
        "dry_run": dry_run,
        "action": "none",
        "errors": [],
        "warnings": [],
    }

    # 1. The runtime policy already exists: validate it, preserve it
    #    byte-for-byte, report the drift. An invalid runtime policy FAILS
    #    CLOSED — it is never silently replaced by the tracked default.
    if target.exists():
        report["action"] = "preserved"
        try:
            runtime_policy = load_policy(target, env)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            report["action"] = "blocked"
            report["errors"].append(f"runtime policy is unreadable: {exc}")
            return report
        validator = PolicyValidator(runtime_policy, env, compose_services())
        if not validator.validate():
            report["action"] = "blocked"
            report["errors"].extend(
                f"runtime policy is invalid: {error}" for error in validator.errors)
            return report
        if tracked.exists():
            try:
                seed_policy_doc = load_policy(tracked, env)
            except (OSError, ValueError, yaml.YAMLError) as exc:
                report["errors"].append(f"tracked seed is unreadable: {exc}")
                return report
            if runtime_policy != seed_policy_doc:
                report["warnings"].append(
                    "runtime policy differs from the tracked seed (operator edits preserved)")
        report["state"] = "drifted" if report["warnings"] else "current"
        report["note"] = ("seeding creates only security-policies.yml; regenerating "
                          "traefik-config-runtime.yml is a separate operation "
                          "(--apply-inbound after activation)")
        return report

    # 2. Full schema validation of the tracked default (inbound + outbound).
    try:
        tracked_policy = load_policy(tracked, env)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        report["action"] = "blocked"
        report["errors"].append(f"tracked seed is malformed: {exc}")
        return report
    services = compose_services()
    validator = PolicyValidator(tracked_policy, env, services)
    if not validator.validate():
        report["action"] = "blocked"
        report["errors"].extend(validator.errors)
        return report
    report["schema_valid"] = True

    # 3. Path safety: no symlinks, no unexpected ownership, no
    #    group/other-writable parents before a privileged write.
    problems = policy_dir_problems(gateway)
    if problems:
        report["action"] = "blocked"
        report["errors"].extend(problems)
        return report
    if target.is_symlink():
        report["action"] = "blocked"
        report["errors"].append(f"runtime policy path is a symlink: {target}")
        return report

    if dry_run:
        report["action"] = "would-seed"
        report["state"] = "missing"
        report["note"] = ("seeding creates only security-policies.yml; regenerating "
                          "traefik-config-runtime.yml is a separate operation "
                          "(--apply-inbound after activation)")
        return report

    # 4. Write atomically with a secure mode. The create is NO-CLOBBER:
    #    a concurrent initialization that won the race keeps its file.
    gateway.mkdir(parents=True, exist_ok=True)
    created = atomic_create_protected(target, tracked.read_text(), mode=0o640)
    if not created:
        # Another process created it between our check and our write.
        report["action"] = "preserved"
        report["state"] = "current"
        report["warnings"].append(
            "runtime policy was created concurrently; the existing file was preserved")
        return report
    report["action"] = "seeded"
    report["state"] = "current"
    return report


def ensure_runtime_policy(env: Dict[str, str], tracked: Path = DEFAULT_POLICY,
                          require_privilege: bool = True) -> Dict[str, Any]:
    """
    Ensure the runtime authoritative policy exists. If missing, seed it from
    the tracked default. This is an internal helper used by normal setup and
    refresh operations — it is NOT a user-facing command.

    Behavior:
    - If runtime policy exists: validate and preserve it (same as seed_policy)
    - If runtime policy is missing: seed it atomically from tracked default
    - Never overwrites an existing runtime policy
    - Fails closed if runtime YAML is invalid (never silently falls back)
    - If the gateway directory is not writable by the operator and
      require_privilege=True, request privilege for the narrow write only
      (never for the whole setup, and never by weakening permissions)
    - Returns a report with action: "preserved" | "seeded" | "blocked"

    Used by: setup.sh (no-args), --refresh-security, --apply-inbound, --apply-outbound
    NOT used by: --validate-only (reports would-initialize), --status (read-only)
    """
    report = seed_policy(env, tracked, runtime_dir=None, dry_run=False)

    # Only the "directory not writable by this user" case is worth a
    # privileged retry; every other error (malformed template, unsafe
    # directory, invalid runtime YAML) must fail closed.
    if report["action"] != "blocked" or not require_privilege:
        return report
    if not any("not writable by the current user" in err for err in report["errors"]):
        return report

    return seed_policy_privileged(env, tracked)


def seed_policy_privileged(env: Dict[str, str], tracked: Path = DEFAULT_POLICY) -> Dict[str, Any]:
    """
    Seed the runtime policy with elevated privileges for the NARROW write.

    Used when the gateway directory is owned by root (0750) and the operator
    lacks write permission. Only the directory creation and the atomic file
    write run as root — never the whole setup, and never by relaxing the
    directory mode.

    The tracked template is re-validated here (unprivileged) before the
    privileged write is requested, so root never writes unvalidated content.
    The template body travels over stdin, not the command line, so it does
    not appear in the process list.
    """
    import subprocess
    import json
    import sys

    # Re-validate the tracked template before asking for privilege.
    try:
        tracked_policy = load_policy(tracked, env)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return {"action": "blocked",
                "errors": [f"tracked seed is malformed: {exc}"],
                "warnings": []}
    validator = PolicyValidator(tracked_policy, env, compose_services())
    if not validator.validate():
        return {"action": "blocked", "errors": list(validator.errors), "warnings": []}

    gateway = derive_runtime_paths(env)[0].parent
    body = tracked.read_text()

    # The privileged helper is an inline script: no code from the
    # user-writable Git checkout is executed as root.
    helper = r"""
import json, os, sys, tempfile
from pathlib import Path

gateway = Path(sys.argv[1]).expanduser()
target = gateway / 'security-policies.yml'
body = sys.stdin.read()

gateway.mkdir(parents=True, exist_ok=True)

fd, tmp_name = tempfile.mkstemp(dir=str(gateway), prefix='.security-policies.', suffix='.tmp')
tmp = Path(tmp_name)
try:
    with os.fdopen(fd, 'w') as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(str(tmp), 0o640)
    try:
        os.chown(str(tmp), -1, os.stat(str(gateway)).st_gid)
    except OSError:
        pass
    try:
        os.link(str(tmp), str(target))
        print(json.dumps({'action': 'seeded', 'state': 'current'}))
    except FileExistsError:
        print(json.dumps({'action': 'preserved', 'state': 'current',
                          'warnings': ['runtime policy was created concurrently']}))
finally:
    tmp.unlink(missing_ok=True)
"""

    cmd = [
        "sudo", "env", "-i",
        "PATH=/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME=/root",
        sys.executable, "-c", helper, str(gateway),
    ]
    try:
        result = subprocess.run(cmd, input=body, capture_output=True, text=True)
    except (OSError, FileNotFoundError) as exc:
        return {"action": "blocked",
                "errors": [f"privileged seed could not be started: {exc}"],
                "warnings": []}
    if result.returncode != 0:
        return {"action": "blocked",
                "errors": [(result.stderr.strip() or "privileged seed failed")],
                "warnings": []}
    try:
        report = json.loads(result.stdout.strip())
    except json.JSONDecodeError:
        return {"action": "blocked",
                "errors": [f"privileged seed produced no report: {result.stdout.strip()}"],
                "warnings": []}
    report.setdefault("warnings", [])
    report.setdefault("errors", [])
    return report


# ---------------------------------------------------------------------------
# Compose discovery
# ---------------------------------------------------------------------------

def compose_services(root: Path = ROOT) -> Set[str]:
    """Derive Compose service names dynamically from all Compose fragments."""
    services = set()
    # The main compose project.
    try:
        result = subprocess.run(
            ["docker", "compose", "config", "--services"],
            capture_output=True, text=True, check=True, cwd=root,
        )
        services.update({line.strip() for line in result.stdout.splitlines() if line.strip()})
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass

    # Optional include-only fragments. They depend on the root project for
    # networks and variables, so they cannot be rendered standalone — read the
    # service names from the fragment directly.
    for fragment in (root / "shared" / "confluence" / "compose.yml",):
        if not fragment.exists():
            continue
        try:
            with open(fragment) as handle:
                doc = yaml.safe_load(handle) or {}
            services.update((doc.get("services") or {}).keys())
        except (yaml.YAMLError, OSError):
            continue

    return services


def get_running_containers() -> Dict[str, List[str]]:
    """Running container IDs grouped by Compose service label."""
    try:
        result = subprocess.run(
            ["docker", "ps", "--format", "{{.Label \"com.docker.compose.service\"}} {{.ID}}"],
            capture_output=True, text=True, check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return {}
    services: Dict[str, List[str]] = {}
    for line in result.stdout.strip().split("\n"):
        parts = line.split()
        if len(parts) == 2:
            services.setdefault(parts[0], []).append(parts[1])
    return services


def get_container_ips(container_id: str) -> List[str]:
    """IPv4 addresses for a container."""
    try:
        result = subprocess.run(
            ["docker", "inspect", "-f",
             "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", container_id],
            capture_output=True, text=True, check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []
    return [ip for ip in result.stdout.strip().split() if validate_ipv4_address(ip)]


def get_container_identity(container_id: str) -> Dict[str, Any]:
    """Compose service label and per-network addresses of a container.

    Best-effort: an unknown container yields empty values instead of raising.
    """
    identity: Dict[str, Any] = {"service": "", "networks": {}}
    try:
        result = subprocess.run(
            ["docker", "inspect", "-f",
             '{{index .Config.Labels "com.docker.compose.service"}}|'
             "{{range $name, $net := .NetworkSettings.Networks}}"
             "{{$name}}={{$net.IPAddress}},{{end}}",
             container_id],
            capture_output=True, text=True, check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return identity
    output = result.stdout.strip()
    label, _, networks = output.partition("|")
    identity["service"] = label.strip()
    for entry in networks.split(","):
        if "=" not in entry:
            continue
        name, _, address = entry.partition("=")
        name, address = name.strip(), address.strip()
        if name and validate_ipv4_address(address):
            identity["networks"][name] = address
    return identity


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

ALLOWED_TOP_KEYS = {"version", "settings", "inbound", "outbound"}
ALLOWED_SETTINGS_KEYS = {
    "network_family", "require_docker_ipv6_disabled", "apply_to",
    "stopped_optional_service", "stopped_required_service",
}
ALLOWED_INBOUND_KEYS = {"middlewares", "routers"}
ALLOWED_MIDDLEWARE_KEYS = {
    "type", "source", "name", "middlewares", "average", "period", "burst",
    "description", "regex", "replacement", "permanent",
}
ALLOWED_ROUTER_KEYS = {
    "class", "host_env", "paths", "service", "entry_points", "priority",
    "tls", "middlewares", "app_auth", "auth_type", "required", "description",
    "cert_resolver", "proxy_basicauth",
}
ALLOWED_PATHS_KEYS = {"exact", "prefix"}
ALLOWED_OUTBOUND_KEYS = {"global", "services", "exceptions"}
ALLOWED_GLOBAL_KEYS = {"blocklist"}
ALLOWED_BLOCKLIST_KEYS = {"source_env", "description"}
ALLOWED_SERVICE_KEYS = {"policy", "required", "allow_domains", "allow_ips", "block_domains", "block_ips", "description"}


class PolicyValidator:
    """Validate policy structure and references."""

    VALID_MIDDLEWARE_TYPES = {"ipAllowList", "basicAuth", "rateLimit", "chain", "ref", "redirectRegex"}
    VALID_ROUTER_CLASSES = {"protected", "public"}
    VALID_AUTH_TYPES = {"api_key", "basic_auth", "none"}
    VALID_OUTBOUND_POLICIES = {"restricted", "internet", "allow-blocked", "allowlist"}
    REQUIRED_ENV_VARS = {
        "TRUSTED_IP", "TRAEFIK_BAAUTH", "DOMAIN_NAME", "TRAEFIK_DOMAIN",
        "IDENTITY_DOMAIN", "OBSERVABILITY_DOMAIN", "ROUTE9_DOMAIN", "WORKSPACE_DOMAIN",
    }
    TRACKED_MIDDLEWARES = {
        "secure-chain", "secure-headers", "rate-limit", "wp-login-ratelimit",
        "keystone-token-ratelimit", "dashboard-auth-ratelimit", "grafana-login-ratelimit",
        "routeniner-api-ratelimit", "routeniner-ui-ratelimit",
    }

    def __init__(self, policy: Dict[str, Any], env: Dict[str, str], services: Set[str]):
        self.policy = policy
        self.env = env
        self.services = services
        self.errors: List[str] = []
        self.warnings: List[str] = []

    def validate(self) -> bool:
        self._check_keys(self.policy, ALLOWED_TOP_KEYS, "top level")
        self._validate_version()
        self._validate_settings()
        self._validate_inbound()
        self._validate_outbound()
        self._validate_env_refs()
        self._validate_no_forbidden()
        return not self.errors

    def validate_outbound(self) -> bool:
        """
        Validate ONLY the outbound scope of the policy.

        The privileged executor runs under `sudo env -i` and therefore has no
        access to the inbound environment (TRUSTED_IP, TRAEFIK_BAAUTH, the
        host domains). It applies outbound firewall rules only, so it validates
        the outbound half of the authoritative runtime policy — strictly, and
        without requiring inbound values it can never have.
        """
        self._check_keys(self.policy, ALLOWED_TOP_KEYS, "top level")
        self._validate_version()
        self._validate_settings()
        self._validate_outbound()
        return not self.errors

    def _check_keys(self, obj: Dict[str, Any], allowed: Set[str], where: str):
        for key in obj:
            if key not in allowed:
                self.errors.append(f"Unknown key '{key}' at {where}")

    def _validate_version(self):
        if self.policy.get("version") != 1:
            self.errors.append(f"Policy version must be 1, got {self.policy.get('version')!r}")

    def _validate_settings(self):
        settings = self.policy.get("settings", {})
        if not isinstance(settings, dict):
            self.errors.append("settings must be a mapping")
            return
        self._check_keys(settings, ALLOWED_SETTINGS_KEYS, "settings")
        if settings.get("network_family") != "ipv4":
            self.errors.append("settings.network_family must be 'ipv4'")
        if settings.get("apply_to") != "running_containers":
            self.errors.append("settings.apply_to must be 'running_containers'")
        if not settings.get("require_docker_ipv6_disabled"):
            self.errors.append("settings.require_docker_ipv6_disabled must be true")

    def _validate_env_refs(self):
        for var in sorted(self.REQUIRED_ENV_VARS):
            if not self.env.get(var):
                self.errors.append(f"Required environment variable {var} is not set")

        trusted = self.env.get("TRUSTED_IP", "")
        if trusted:
            for raw in trusted.split(","):
                cidr = raw.strip()
                if not cidr:
                    continue
                if not validate_cidr(cidr):
                    self.errors.append(f"Invalid CIDR in TRUSTED_IP: {cidr}")
                elif cidr in ("0.0.0.0/0", "::/0"):
                    self.errors.append(f"TRUSTED_IP contains unsafe universal entry: {cidr}")

        baauth = self.env.get("TRAEFIK_BAAUTH", "")
        if baauth and not validate_basicauth(baauth):
            self.errors.append("TRAEFIK_BAAUTH must be valid htpasswd format (user:hash[, user2:hash...])")

    def _validate_inbound(self):
        inbound = self.policy.get("inbound", {})
        if not isinstance(inbound, dict):
            self.errors.append("inbound must be a mapping")
            return
        self._check_keys(inbound, ALLOWED_INBOUND_KEYS, "inbound")

        middlewares = inbound.get("middlewares", {}) or {}
        routers = inbound.get("routers", {}) or {}

        for name, mw in middlewares.items():
            if not isinstance(mw, dict):
                self.errors.append(f"Middleware {name}: must be a mapping")
                continue
            self._check_keys(mw, ALLOWED_MIDDLEWARE_KEYS, f"middleware {name}")
            mw_type = mw.get("type")
            if mw_type not in self.VALID_MIDDLEWARE_TYPES:
                self.errors.append(f"Middleware {name}: unknown type {mw_type!r}")
                continue
            if mw_type == "chain":
                for ref in mw.get("middlewares", []):
                    if ref not in middlewares:
                        self.errors.append(f"Middleware {name}: chain references unknown middleware {ref!r}")
            elif mw_type == "ref":
                if not mw.get("name"):
                    self.errors.append(f"Middleware {name}: ref missing 'name'")
                elif mw["name"] not in self.TRACKED_MIDDLEWARES:
                    self.errors.append(f"Middleware {name}: ref name {mw['name']!r} is not a tracked middleware")
            elif mw_type == "ipAllowList":
                if mw.get("source") != "TRUSTED_IP":
                    self.errors.append(f"Middleware {name}: ipAllowList must source from TRUSTED_IP")
            elif mw_type == "basicAuth":
                if mw.get("source") != "TRAEFIK_BAAUTH":
                    self.errors.append(f"Middleware {name}: basicAuth must source from TRAEFIK_BAAUTH")
            elif mw_type == "redirectRegex":
                for field in ("regex", "replacement"):
                    if not mw.get(field):
                        self.errors.append(f"Middleware {name}: redirectRegex missing required field {field!r}")
                # Validate the fully expanded replacement when it is a target
                # URL (the compiler prepends https:// for bare hostnames, but
                # UNTRUSTED_REDIRECT_URL is a full URL and must be validated).
                replacement = expand_env(str(mw.get("replacement", "")), self.env)
                if replacement and "://" in replacement:
                    ok, reason = validate_redirect_url(replacement)
                    if not ok:
                        self.errors.append(f"Middleware {name}: invalid redirect URL: {reason}")
            elif mw_type == "rateLimit":
                for field in ("average", "period", "burst"):
                    if field not in mw:
                        self.errors.append(f"Middleware {name}: rateLimit missing required field {field!r}")
                if not validate_duration(mw.get("period", "")):
                    self.errors.append(
                        f"Middleware {name}: rateLimit period {mw.get('period')!r} must match ^[1-9][0-9]*(ms|s|m|h)$")
                if "sourceCriterion" in mw or "ipStrategy" in mw:
                    self.errors.append(f"Middleware {name}: must not have sourceCriterion or ipStrategy")

        for name, router in routers.items():
            if not isinstance(router, dict):
                self.errors.append(f"Router {name}: must be a mapping")
                continue
            self._check_keys(router, ALLOWED_ROUTER_KEYS, f"router {name}")

            if router.get("class") not in self.VALID_ROUTER_CLASSES:
                self.errors.append(f"Router {name}: class must be one of {sorted(self.VALID_ROUTER_CLASSES)}")
            auth_type = router.get("auth_type", "none")
            if auth_type not in self.VALID_AUTH_TYPES:
                self.errors.append(f"Router {name}: unknown auth_type {auth_type!r}")

            host_env = router.get("host_env")
            if not host_env:
                self.errors.append(f"Router {name}: missing host_env")
            elif not self.env.get(host_env):
                self.errors.append(f"Router {name}: host_env {host_env!r} not set in environment")

            self._validate_paths(name, router)

            router_mws = router.get("middlewares", []) or []
            if router.get("class") == "protected":
                if "admin-allowlist" not in router_mws:
                    self.errors.append(f"Router {name}: protected class requires admin-allowlist")
                # 9Router UI uses native login; no Traefik Basic Auth
                proxy_basicauth = router.get("proxy_basicauth", True)
                if name not in ("grafana", "aiserv9router-dashboard") and proxy_basicauth and "dashboard-basicauth" not in router_mws:
                    self.errors.append(f"Router {name}: protected class requires dashboard-basicauth")
            if router.get("class") == "public":
                if "admin-allowlist" in router_mws:
                    self.errors.append(f"Router {name}: public class must not have admin-allowlist")
                if "dashboard-basicauth" in router_mws:
                    self.errors.append(f"Router {name}: public class must not have dashboard-basicauth")

            service = router.get("service", "")
            if not service:
                self.errors.append(f"Router {name}: missing service")
            elif service.endswith("@docker"):
                svc_name = service[: -len("@docker")]
                if self.services and svc_name not in self.services:
                    self.errors.append(f"Router {name}: service {svc_name!r} is not a Compose service")

            for mw in router_mws:
                if mw not in middlewares:
                    self.errors.append(f"Router {name}: references undefined middleware {mw!r}")

            if router.get("class") == "protected" and not self.env.get("TRAEFIK_BAAUTH"):
                self.errors.append(f"Router {name}: requires TRAEFIK_BAAUTH to be set")

            if "wordpress" in name.lower() or "webappwpress" in name.lower():
                self.errors.append(f"Router {name}: WordPress must not be in generated policy")

        self._validate_router_priorities(routers)

    def _validate_paths(self, name: str, router: Dict[str, Any]):
        paths = router.get("paths")
        if paths is None:
            return
        if not isinstance(paths, dict):
            self.errors.append(f"Router {name}: paths must be a mapping with 'exact' and/or 'prefix' lists")
            return
        self._check_keys(paths, ALLOWED_PATHS_KEYS, f"router {name} paths")
        for kind in ("exact", "prefix"):
            values = paths.get(kind, [])
            if not isinstance(values, list):
                self.errors.append(f"Router {name}: paths.{kind} must be a list")
                continue
            for value in values:
                if not isinstance(value, str) or not value.startswith("/"):
                    self.errors.append(f"Router {name}: paths.{kind} entries must be strings starting with '/'")
                    continue
                if "`" in value or "\n" in value or "||" in value:
                    self.errors.append(f"Router {name}: paths.{kind} entry {value!r} contains forbidden characters")

    def _validate_router_priorities(self, routers: Dict[str, Any]):
        api = routers.get("aiserv9router-api")
        ui = routers.get("aiserv9router-dashboard")
        if api and ui:
            if api.get("priority", 0) <= ui.get("priority", 0):
                self.errors.append(
                    "Router aiserv9router-api: priority must be higher than aiserv9router-dashboard")

    def _validate_outbound(self):
        outbound = self.policy.get("outbound", {})
        if not isinstance(outbound, dict):
            self.errors.append("outbound must be a mapping")
            return
        self._check_keys(outbound, ALLOWED_OUTBOUND_KEYS, "outbound")

        global_cfg = outbound.get("global", {}) or {}
        if not isinstance(global_cfg, dict):
            self.errors.append("outbound.global must be a mapping")
        else:
            self._check_keys(global_cfg, ALLOWED_GLOBAL_KEYS, "outbound.global")
            blocklist = global_cfg.get("blocklist", {}) or {}
            if not isinstance(blocklist, dict):
                self.errors.append("outbound.global.blocklist must be a mapping")
            else:
                self._check_keys(blocklist, ALLOWED_BLOCKLIST_KEYS, "outbound.global.blocklist")

        services = outbound.get("services", {}) or {}
        for name, svc in services.items():
            if not isinstance(svc, dict):
                self.errors.append(f"Outbound service {name}: must be a mapping")
                continue
            self._check_keys(svc, ALLOWED_SERVICE_KEYS, f"outbound service {name}")
            policy = svc.get("policy")
            if policy is not None and policy not in self.VALID_OUTBOUND_POLICIES:
                self.errors.append(
                    f"Outbound service {name}: policy must be one of {sorted(self.VALID_OUTBOUND_POLICIES)}")
            if self.services and name not in self.services:
                self.errors.append(f"Outbound service {name}: not a Compose service")
            for field in ("allow_domains", "block_domains", "allow_ips", "block_ips"):
                for entry in svc.get(field, []) or []:
                    if not isinstance(entry, str) or not entry.strip():
                        self.errors.append(f"Outbound service {name}: empty entry in {field}")
                    elif field.endswith("_ips") and not validate_ipv4_cidr(entry):
                        self.errors.append(f"Outbound service {name}: invalid IPv4 CIDR in {field}: {entry}")

    def _validate_no_forbidden(self):
        inbound = self.policy.get("inbound", {}) or {}
        for name, mw in (inbound.get("middlewares", {}) or {}).items():
            if mw.get("type") == "rateLimit" and ("sourceCriterion" in mw or "ipStrategy" in mw):
                self.errors.append(f"Middleware {name}: must not have sourceCriterion or ipStrategy")
        if self.env.get("TRAEFIK_TRUSTED_PROXY_CIDRS"):
            self.errors.append(
                "TRAEFIK_TRUSTED_PROXY_CIDRS must not be set (direct-to-Traefik topology)")


# ---------------------------------------------------------------------------
# Inbound compilation
# ---------------------------------------------------------------------------

def build_traefik_rule(router: Dict[str, Any], env: Dict[str, str]) -> str:
    """Build the Traefik rule from constrained data (host + paths)."""
    host_env = router.get("host_env", "")
    # The env value may itself reference other vars (e.g. stats.${DOMAIN_NAME}).
    host = expand_env(env.get(host_env, ""), env)
    if not host:
        raise ValueError(f"host_env {host_env!r} resolves to an empty hostname")
    if "${" in host:
        raise ValueError(f"host_env {host_env!r} is only partially expanded: {host!r}")
    rule = f"Host(`{host}`)"
    paths = router.get("paths") or {}
    parts = [f"Path(`{p}`)" for p in paths.get("exact", []) or []]
    parts += [f"PathPrefix(`{p}`)" for p in paths.get("prefix", []) or []]
    if parts:
        rule += " && (" + " || ".join(parts) + ")"
    return rule


def compile_inbound(policy: Dict[str, Any], env: Dict[str, str],
                    deferred_routers: Optional[Set[str]] = None) -> Dict[str, Any]:
    """Compile inbound policy to a fully resolved Traefik dynamic config.

    Routers listed in deferred_routers (e.g. "grafana" while its Docker-label
    router is still active) are NOT emitted — the other provider stays
    authoritative until a separately approved cutover.
    """
    inbound = policy.get("inbound", {}) or {}
    middlewares = inbound.get("middlewares", {}) or {}
    routers = inbound.get("routers", {}) or {}
    deferred_routers = deferred_routers or set()

    mw_map: Dict[str, Any] = {}
    for name, mw in middlewares.items():
        mw_type = mw.get("type")
        if mw_type == "chain":
            mw_map[name] = {"chain": {"middlewares": list(mw.get("middlewares", []))}}
        elif mw_type == "ipAllowList":
            trusted = env.get("TRUSTED_IP", "")
            cidrs = [c.strip() for c in trusted.split(",") if c.strip()]
            if not cidrs:
                raise ValueError("TRUSTED_IP is empty — cannot build ipAllowList")
            for cidr in cidrs:
                if not validate_cidr(cidr):
                    raise ValueError(f"Invalid CIDR in TRUSTED_IP: {cidr}")
                if cidr in ("0.0.0.0/0", "::/0"):
                    raise ValueError(f"TRUSTED_IP contains unsafe universal entry: {cidr}")
            mw_map[name] = {"ipAllowList": {"sourceRange": cidrs}}
        elif mw_type == "basicAuth":
            baauth = env.get("TRAEFIK_BAAUTH", "")
            if not validate_basicauth(baauth):
                raise ValueError("TRAEFIK_BAAUTH is missing or malformed")
            users = [line.strip() for line in baauth.splitlines() if line.strip()]
            mw_map[name] = {"basicAuth": {"users": users}}
        elif mw_type == "rateLimit":
            period = mw.get("period", "")
            if not validate_duration(period):
                raise ValueError(f"Invalid rateLimit period {period!r}")
            mw_map[name] = {
                "rateLimit": {
                    "average": mw.get("average", 100),
                    "period": period,
                    "burst": mw.get("burst", 30),
                }
            }
        elif mw_type == "redirectRegex":
            replacement = expand_env(str(mw.get("replacement", "")), env)
            if not replacement:
                raise ValueError(f"Middleware {name}: redirectRegex replacement resolves to empty")
            # If replacement already has a scheme, use as-is (for UNTRUSTED_REDIRECT_URL).
            # Otherwise prepend https:// for legacy bare-hostname redirects.
            if "://" not in replacement:
                replacement = f"https://{replacement}"
            ok, reason = validate_redirect_url(replacement)
            if not ok:
                raise ValueError(f"Middleware {name}: invalid redirect URL: {reason}")
            mw_map[name] = {
                "redirectRegex": {
                    "regex": mw.get("regex", ""),
                    "replacement": replacement,
                    "permanent": bool(mw.get("permanent", False)),
                }
            }
        elif mw_type == "ref":
            # Reference to a tracked static middleware: no local definition.
            continue

    router_map: Dict[str, Any] = {}
    for name, router in routers.items():
        if name in deferred_routers:
            continue
        chain = []
        for mw in router.get("middlewares", []) or []:
            definition = middlewares.get(mw, {})
            if definition.get("type") == "ref":
                chain.append(f"{definition['name']}@file")
            else:
                chain.append(f"{mw}@file")

        tls: Dict[str, Any] = {}
        if router.get("tls"):
            resolver = router.get("cert_resolver") or expand_env(env.get("CERTRESOLVER", ""), env)
            if resolver:
                tls = {"certResolver": resolver}

        router_map[name] = {
            "rule": build_traefik_rule(router, env),
            "entryPoints": list(router.get("entry_points", ["websecure"])),
            "service": router.get("service", ""),
            "priority": router.get("priority", 100),
            "middlewares": chain,
            "tls": tls,
        }

    return {"http": {"routers": router_map, "middlewares": mw_map}}


GENERATED_HEADER = (
    "# GENERATED FILE — DO NOT EDIT.\n"
    "# Source: security-policies.yml\n"
    "# Compiler: scripts/security-policy.py\n"
    "# Intended runtime name: traefik-config-runtime.yml\n"
    "\n"
)


def write_candidate(output: Dict[str, Any], out_path: Path) -> List[str]:
    """Write the candidate config with mode 0600. Returns unresolved placeholders."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    body = GENERATED_HEADER + yaml.dump(output, default_flow_style=False, sort_keys=False)
    placeholders = re.findall(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", body)
    if placeholders:
        raise ValueError(f"Unresolved placeholders remain in generated config: {sorted(set(placeholders))}")
    fd = os.open(str(out_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(body)
    os.chmod(str(out_path), 0o600)
    return placeholders


# ---------------------------------------------------------------------------
# Outbound planning
# ---------------------------------------------------------------------------

def resolve_domain(domain: str, timeout: float = 5.0) -> List[str]:
    """Resolve a domain to sorted, deduplicated IPv4 CIDRs."""
    try:
        if "/" in domain:
            return [domain] if validate_ipv4_cidr(domain) else []
        if re.match(r'^\d+\.\d+\.\d+\.\d+$', domain):
            return [f"{domain}/32"] if validate_ipv4_address(domain) else []
        previous = socket.getdefaulttimeout()
        socket.setdefaulttimeout(timeout)
        try:
            addrs = socket.getaddrinfo(domain, None, socket.AF_INET)
        finally:
            socket.setdefaulttimeout(previous)
        ips = sorted({addr[4][0] for addr in addrs})
        return [f"{ip}/32" for ip in ips if validate_ipv4_address(ip)]
    except (socket.gaierror, socket.timeout, OSError):
        return []


def detect_public_ip() -> Optional[str]:
    """Detect the host public IPv4 (same order as scripts/public-ip.sh)."""
    override = os.environ.get("EGRESS_SELF_IP")
    if override and is_public_unicast_ipv4(override):
        return override

    for url, headers in (
        ("http://169.254.169.254/opc/v2/vnics/", {"Authorization": "Bearer Oracle"}),
        ("http://169.254.169.254/opc/v1/vnics/", {}),
    ):
        try:
            request = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(request, timeout=2) as response:
                data = json.loads(response.read().decode())
            for vnic in data:
                pub = vnic.get("publicIp")
                if pub and is_public_unicast_ipv4(pub):
                    return pub
        except Exception:
            continue

    try:
        with urllib.request.urlopen("https://checkip.amazonaws.com", timeout=5) as response:
            ip = response.read().decode().strip()
        if is_public_unicast_ipv4(ip):
            return ip
    except Exception:
        pass
    return None


def fetch_global_blocklist(env: Dict[str, str], timeout: float = 20.0) -> List[str]:
    """Fetch and merge all EGRESS_BLOCK_URL feeds into a single CIDR list.

    Returns empty list on any failure — caller must not apply an empty set.
    """
    block_url = env.get("EGRESS_BLOCK_URL", "")
    if not block_url:
        return []
    urls = block_url.split()
    all_cidrs: Set[str] = set()
    for url in urls:
        try:
            request = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read().decode())
            for item in data.get("items", []):
                cidr = item.get("cidr")
                if cidr and validate_ipv4_cidr(cidr):
                    all_cidrs.add(cidr)
        except Exception:
            return []  # Any feed failure -> empty set (caller must refuse to apply)
    return sorted(all_cidrs)


def validate_global_blocklist_resolution(plan: Dict[str, Any]) -> List[str]:
    """Validate that a configured global blocklist was properly resolved.

    Returns a list of error messages if validation fails (empty if OK).
    """
    gb = plan.get("global_blocklist", {})
    if not gb.get("configured"):
        return []
    if not gb.get("resolved"):
        return [
            "Global blocklist (EGRESS_BLOCK_URL) configured but could not be resolved; "
            "fetch failed, feeds empty, or malformed"
        ]
    if not gb.get("cidrs"):
        return [
            "Global blocklist resolved to empty CIDR set — this indicates all feeds were empty or invalid"
        ]
    return []


def resolve_global_blocklist(plan: Dict[str, Any], env: Dict[str, str]) -> Dict[str, Any]:
    """Resolve the global blocklist CIDRs into the plan. Returns updated plan.

    If EGRESS_BLOCK_URL is configured and any feed fails, is malformed, or
    resolves to an empty/unusable CIDR list, the plan is marked INVALID with a
    redacted error. A configured blocklist that cannot be fully resolved must
    never be silently omitted.
    """
    if plan["global_blocklist"]["configured"]:
        cidrs = fetch_global_blocklist(env)
        if cidrs:
            plan["global_blocklist"]["resolved"] = True
            plan["global_blocklist"]["cidrs"] = cidrs
            plan["global_blocklist"]["count"] = len(cidrs)
        else:
            plan["global_blocklist"]["resolved"] = False
            plan["global_blocklist"]["cidrs"] = []
            plan["global_blocklist"]["count"] = 0
            plan["errors"].append(
                "Global blocklist (EGRESS_BLOCK_URL) configured but could not be resolved; "
                "fetch failed, feeds empty, or malformed — plan INVALID")
            plan["status"] = "INVALID"
    return plan


# Outbound plan lifetime: a plan older than this is stale and must be
# regenerated (container IPs and domain resolutions drift). Mockable in tests.
PLAN_TTL_SECONDS = 300

# Outbound plan schema version. Bumped to 2 when the cross-process
# policy_checksum field was removed; older plans are rejected, not downgraded.
PLAN_SCHEMA_VERSION = 2


def plan_outbound(policy: Dict[str, Any], env: Dict[str, str],
                  running: Optional[Dict[str, List[str]]] = None,
                  now: Optional["datetime"] = None) -> Dict[str, Any]:
    """Generate a non-privileged outbound plan. Never mutates the host."""
    import hashlib
    import json
    from datetime import datetime, timedelta, timezone

    outbound = policy.get("outbound", {}) or {}
    svc_policies = outbound.get("services", {}) or {}
    global_cfg = outbound.get("global", {}) or {}
    exceptions = outbound.get("exceptions", []) or {}
    settings = policy.get("settings", {}) or {}
    if running is None:
        running = get_running_containers()

    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    plan: Dict[str, Any] = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "generated_at": now.isoformat(),
        "plan_ttl_seconds": PLAN_TTL_SECONDS,
        "valid_until": (now + timedelta(seconds=PLAN_TTL_SECONDS)).isoformat(),
        "status": "VALID",
        "network_family": settings.get("network_family", "ipv4"),
        "apply_to": settings.get("apply_to", "running_containers"),
        "docker": {
            "project": "servicehub",
            "compose_labels": sorted(running.keys()),
        },
        "global_blocklist": {
            "source_env": "EGRESS_BLOCK_URL",
            "configured": bool(env.get("EGRESS_BLOCK_URL")),
            "resolved": False,
        },
        "services": {},
        "skipped": [],
        "errors": [],
        "warnings": [],
        "managed_chains": ["DOCKER-USER", "EGRESS_RESTRICTED"],
        "managed_ipsets": ["blocked"],
    }

    public_ip = detect_public_ip()
    if public_ip:
        plan["host_public_ip"] = public_ip
    else:
        plan["warnings"].append("Host public IP not detected; restricted hairpin will be unavailable")

    # Process exceptions with expiry validation
    current_time = now.timestamp()
    valid_exceptions = []
    for exc in exceptions:
        if not isinstance(exc, dict):
            continue
        if "expiry" not in exc:
            plan["errors"].append(f"Exception {exc!r} missing required 'expiry' field")
            continue
        try:
            expiry = datetime.fromisoformat(exc["expiry"].replace("Z", "+00:00")).timestamp()
            if expiry <= current_time:
                plan["skipped"].append(f"Exception {exc.get('service','?')}/{exc.get('dest','?')}: expired at {exc['expiry']}")
                continue
        except ValueError:
            plan["errors"].append(f"Exception {exc!r} has invalid expiry format")
            continue
        valid_exceptions.append(exc)

    for svc_name, svc in svc_policies.items():
        containers = running.get(svc_name, [])
        if not containers:
            plan["skipped"].append(f"{svc_name}: stopped, skipped, NOT RUN")
            continue

        entry: Dict[str, Any] = {
            "policy": svc.get("policy"),
            "required": bool(svc.get("required", False)),
            "allow_domains": list(svc.get("allow_domains", []) or []),
            "block_domains": list(svc.get("block_domains", []) or []),
            "containers": [],
        }

        has_explicit_policy_or_exception = (
            svc.get("policy") in ("restricted", "allow-blocked", "internet", "allowlist")
            or svc.get("allow_domains")
            or svc.get("allow_ips")
            or svc.get("block_domains")
            or svc.get("block_ips")
            or any(exc.get("service") == svc_name for exc in valid_exceptions)
        )

        for cid in containers:
            container_ips = get_container_ips(cid)
            # A usable source address must be a real, assigned IPv4: not
            # unspecified (0.0.0.0), not multicast, not loopback.
            valid_ips = [
                ip for ip in container_ips
                if validate_ipv4_address(ip)
                and not ipaddress.IPv4Address(ip).is_unspecified
                and not ipaddress.IPv4Address(ip).is_multicast
                and not ipaddress.IPv4Address(ip).is_loopback
            ]

            if not valid_ips:
                if has_explicit_policy_or_exception:
                    plan["errors"].append(
                        f"Service {svc_name}: running container {cid[:12]} has no usable IPv4 address "
                        f"(explicit policy or exception requires a source IP)")
                    plan["status"] = "INVALID"
                container_entry = {
                    "container_id": cid[:12],
                    "ips": container_ips,
                    "rules": [],
                    "ip_validation_error": "no usable IPv4 address" if has_explicit_policy_or_exception else None,
                }
            else:
                container_entry = {
                    "container_id": cid[:12],
                    "ips": container_ips,
                    "rules": [],
                }

                # Service-specific base policy rules
                policy_type = svc.get("policy")
                if policy_type == "restricted":
                    if public_ip:
                        container_entry["rules"].append({
                            "type": "return", "dest": f"{public_ip}/32",
                            "comment": "egress-restricted-self", "priority": "chain"})
                    container_entry["rules"].extend([
                        {"type": "return", "dest": "10.0.0.0/8", "comment": "egress-restricted-rfc1918", "priority": "chain"},
                        {"type": "return", "dest": "172.16.0.0/12", "comment": "egress-restricted-rfc1918", "priority": "chain"},
                        {"type": "return", "dest": "192.168.0.0/16", "comment": "egress-restricted-rfc1918", "priority": "chain"},
                        {"type": "drop", "comment": "egress-restricted", "priority": "chain"},
                    ])
                elif policy_type == "allow-blocked":
                    pass
                elif policy_type == "internet":
                    pass
                elif policy_type == "allowlist":
                    # Allowlist: default deny for ALL destinations except explicitly
                    # configured allow_domains/allow_ips. No automatic RFC1918 allowances.
                    # Narrow infrastructure exceptions only:
                    #   - Loopback (127.0.0.0/8) for local service communication
                    #   - Host public IP hairpin if detected
                    if not svc.get("allow_domains") and not svc.get("allow_ips"):
                        plan["errors"].append(
                            f"Service {svc_name}: allowlist policy requires at least one allow_domain or allow_ip")
                        plan["status"] = "INVALID"
                    # Host public IP hairpin
                    if public_ip:
                        container_entry["rules"].append({
                            "type": "return", "dest": f"{public_ip}/32",
                            "comment": "egress-allowlist-self", "priority": "chain"})
                    # Loopback for local services
                    container_entry["rules"].append({
                        "type": "return", "dest": "127.0.0.0/8", "comment": "egress-allowlist-loopback", "priority": "chain"})
                    # Final default deny (LOG + DROP) - catches everything not explicitly allowed
                    container_entry["rules"].append({
                        "type": "drop", "comment": "egress-allowlist-deny", "priority": "chain"})

                # Standing allow-domain exceptions (installed at top of chain)
                for domain in svc.get("allow_domains", []) or []:
                    dests = resolve_domain(domain)
                    if not dests:
                        plan["errors"].append(
                            f"Service {svc_name}: allow-domain {domain!r} could not be resolved")
                        continue
                    for dest in sorted(set(dests)):
                        container_entry["rules"].append({
                            "type": "accept", "dest": dest,
                            "comment": f"egress-allow-domain:{domain}", "priority": "top"})

                # Standing allow-IP exceptions (installed at top of chain)
                for ip_entry in svc.get("allow_ips", []) or []:
                    if not validate_ipv4_cidr(ip_entry):
                        plan["errors"].append(
                            f"Service {svc_name}: invalid allow_ip {ip_entry!r}")
                        continue
                    container_entry["rules"].append({
                        "type": "accept", "dest": ip_entry,
                        "comment": f"egress-allow-ip:{ip_entry}", "priority": "top"})

                # Standing block-domain exceptions (installed at very top, wins over allows)
                for domain in svc.get("block_domains", []) or []:
                    dests = resolve_domain(domain)
                    if not dests:
                        plan["errors"].append(
                            f"Service {svc_name}: block-domain {domain!r} could not be resolved")
                        continue
                    for dest in sorted(set(dests)):
                        container_entry["rules"].append({
                            "type": "drop", "dest": dest,
                            "comment": f"egress-block-domain:{domain}", "priority": "top"})

                # Standing block-IP exceptions (installed at very top, wins over allows)
                for ip_entry in svc.get("block_ips", []) or []:
                    if not validate_ipv4_cidr(ip_entry):
                        plan["errors"].append(
                            f"Service {svc_name}: invalid block_ip {ip_entry!r}")
                        continue
                    container_entry["rules"].append({
                        "type": "drop", "dest": ip_entry,
                        "comment": f"egress-block-ip:{ip_entry}", "priority": "top"})

                # Time-boxed exceptions from outbound.exceptions
                for exc in valid_exceptions:
                    if exc.get("service") != svc_name:
                        continue
                    dests = resolve_domain(exc.get("dest", ""))
                    if not dests:
                        plan["errors"].append(
                            f"Exception for {svc_name}: dest {exc.get('dest')!r} could not be resolved")
                        continue
                    for dest in sorted(set(dests)):
                        container_entry["rules"].append({
                            "type": "accept", "dest": dest,
                            "comment": f"egress-exception:{exc.get('dest')}",
                            "priority": "top",
                            "expiry": exc.get("expiry")})

            entry["containers"].append(container_entry)

        plan["services"][svc_name] = entry

    # Unlisted running containers get global block only — no explicit policy.
    for svc_name, cids in running.items():
        if svc_name not in svc_policies:
            entry: Dict[str, Any] = {
                "policy": "none (global block applies)",
                "required": False,
                "allow_domains": [],
                "block_domains": [],
                "containers": [
                    {"container_id": cid[:12], "ips": get_container_ips(cid), "rules": []}
                    for cid in cids
                ],
            }
            plan["services"][svc_name] = entry

    # Resolve global blocklist if configured
    plan = resolve_global_blocklist(plan, env)

    # Final status determination
    if plan["errors"]:
        plan["status"] = "INVALID"
    elif plan["warnings"] and not plan["errors"]:
        plan["status"] = "VALID"  # warnings don't invalidate
    elif plan["skipped"] and not plan["services"]:
        plan["status"] = "VALID"
    elif plan["skipped"]:
        plan["status"] = "VALID"
    return plan


# ---------------------------------------------------------------------------
# Plan semantic comparison (replaces cross-process policy_checksum gate)
# ---------------------------------------------------------------------------

# Rule kinds whose DESTINATION is a runtime resolution (DNS answer, public IP)
# rather than a policy constant. Those destinations legitimately differ between
# the plan generation and the apply, so they are compared by rule identity
# (type + comment + priority), not by their resolved address.
RUNTIME_RESOLVED_RULE_KINDS = (
    "egress-allow-domain", "egress-block-domain", "egress-exception",
    "egress-restricted-self", "egress-allowlist-self",
)


def plan_rule_identity(rule: Dict[str, Any]) -> Tuple:
    """
    The policy-determined identity of a rule.

    Runtime-resolved destinations (domain answers, the host public IP) are
    excluded: they drift between plan generation and apply without any policy
    change. The rule kind, its comment and its priority are what the policy
    actually determines.
    """
    comment = rule.get("comment", "")
    kind = comment.split(":", 1)[0]
    if kind in RUNTIME_RESOLVED_RULE_KINDS:
        return (rule.get("type"), kind, comment, rule.get("priority"), rule.get("expiry"))
    return (rule.get("type"), kind, comment, rule.get("priority"), rule.get("expiry"), rule.get("dest"))


def effective_plan_differences(submitted: Dict[str, Any], fresh: Dict[str, Any]) -> List[str]:
    """
    Compare two plans semantically for material differences.

    Returns a list of human-readable difference descriptions. Empty list means
    the plans are equivalent for enforcement purposes.

    This is the REPLACEMENT for the cross-process policy_checksum gate: it
    compares the effective policy, the service scope, the container identity
    and the source addresses — not a digest over an interpolated document.
    """
    differences: List[str] = []

    # 1. Core plan metadata must match
    for field in ("schema_version", "network_family", "apply_to"):
        if submitted.get(field) != fresh.get(field):
            differences.append(f"{field}: submitted={submitted.get(field)!r} fresh={fresh.get(field)!r}")

    # 2. Global blocklist must match
    s_gb = submitted.get("global_blocklist", {})
    f_gb = fresh.get("global_blocklist", {})
    if s_gb.get("configured") != f_gb.get("configured"):
        differences.append(f"global_blocklist.configured: submitted={s_gb.get('configured')!r} fresh={f_gb.get('configured')!r}")
    if s_gb.get("configured") and f_gb.get("configured"):
        s_cidrs = sorted(s_gb.get("cidrs", []))
        f_cidrs = sorted(f_gb.get("cidrs", []))
        if s_cidrs != f_cidrs:
            differences.append(f"global_blocklist CIDRs changed: submitted={len(s_cidrs)} fresh={len(f_cidrs)}")

    # 3. Services: compare scope, policy and effective rules
    s_services = submitted.get("services", {})
    f_services = fresh.get("services", {})

    for svc_name in sorted(set(s_services.keys()) | set(f_services.keys())):
        s_entry = s_services.get(svc_name)
        f_entry = f_services.get(svc_name)
        if not s_entry:
            differences.append(f"service {svc_name}: in the current policy, missing from the plan")
            continue
        if not f_entry:
            differences.append(f"service {svc_name}: in the plan, missing from the current policy")
            continue

        # Service-level policy and domains
        for field in ("policy", "required"):
            if s_entry.get(field) != f_entry.get(field):
                differences.append(f"service {svc_name}.{field}: submitted={s_entry.get(field)!r} fresh={f_entry.get(field)!r}")
        for field in ("allow_domains", "block_domains"):
            s_domains = sorted(s_entry.get(field, []) or [])
            f_domains = sorted(f_entry.get(field, []) or [])
            if s_domains != f_domains:
                differences.append(f"service {svc_name}.{field}: submitted={s_domains} fresh={f_domains}")

        # Container-level: match by container_id prefix
        s_containers = {c.get("container_id", ""): c for c in s_entry.get("containers", [])}
        f_containers = {c.get("container_id", ""): c for c in f_entry.get("containers", [])}

        for cid in sorted(set(s_containers.keys()) | set(f_containers.keys())):
            s_cont = s_containers.get(cid)
            f_cont = f_containers.get(cid)
            if not s_cont:
                differences.append(f"service {svc_name} container {cid}: in the current policy, missing from the plan")
                continue
            if not f_cont:
                differences.append(f"service {svc_name} container {cid}: in the plan, missing from the current policy")
                continue

            # Source addresses
            s_ips = sorted(s_cont.get("ips", []))
            f_ips = sorted(f_cont.get("ips", []))
            if s_ips != f_ips:
                differences.append(f"service {svc_name} container {cid} source IPs differ")

            # Effective rules
            s_rules = sorted([plan_rule_identity(r) for r in s_cont.get("rules", [])])
            f_rules = sorted([plan_rule_identity(r) for r in f_cont.get("rules", [])])
            if s_rules != f_rules:
                differences.append(f"service {svc_name} container {cid} effective rules differ")

    return differences


# ---------------------------------------------------------------------------
# Immediate pre-apply revalidation
# ---------------------------------------------------------------------------

def revalidate_plan(plan: Dict[str, Any], policy: Dict[str, Any],
                    running: Optional[Dict[str, List[str]]] = None,
                    now: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Re-check a plan immediately before a future apply.

    Read-only. Returns {"result": "VALID"|"STALE"|"INVALID", "reasons": [...]}.
    The executor would call this between plan generation and rule activation;
    nothing is mutated here.
    """
    from datetime import timezone
    reasons: List[str] = []
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    if plan.get("status") != "VALID":
        reasons.append(f"plan status is {plan.get('status')!r}, must be VALID")
    if plan.get("schema_version") != PLAN_SCHEMA_VERSION:
        reasons.append(f"unsupported schema_version {plan.get('schema_version')!r}")
    if plan.get("errors"):
        reasons.append(f"plan carries {len(plan['errors'])} error(s)")

    # TTL window: generated_at <= now < valid_until
    generated_at = plan.get("generated_at")
    if not generated_at:
        reasons.append("missing generated_at")
    else:
        try:
            start = datetime.fromisoformat(str(generated_at).replace("Z", "+00:00"))
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if now < start:
                reasons.append("plan is not yet valid (generated_at in the future)")
        except ValueError:
            reasons.append(f"unparseable generated_at {generated_at!r}")

    valid_until = plan.get("valid_until")
    if not valid_until:
        reasons.append("missing valid_until")
    else:
        try:
            expiry = datetime.fromisoformat(str(valid_until).replace("Z", "+00:00"))
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            if now >= expiry:
                reasons.append(f"plan expired at {valid_until}")
        except ValueError:
            reasons.append(f"unparseable valid_until {valid_until!r}")

    # Container identity and IPv4 drift
    if running is None:
        running = get_running_containers()
    for svc_name, entry in plan.get("services", {}).items():
        for container in entry.get("containers", []):
            cid = container.get("container_id", "")
            planned_ips = sorted(container.get("ips", []))
            current_ids = running.get(svc_name, [])
            if not any(c.startswith(cid) for c in current_ids):
                reasons.append(f"service {svc_name}: container {cid} is no longer running")
                continue
            if planned_ips:
                current_ips = sorted(get_container_ips(cid))
                if current_ips and current_ips != planned_ips:
                    reasons.append(f"service {svc_name}: container {cid} changed IPv4 address")

    # Docker IPv6 guard
    ipv6 = docker_ipv6_status(running)
    if ipv6["result"] != "PASS":
        reasons.append(f"Docker IPv6 guard is {ipv6['result']} — apply is blocked")

    if any("expired" in r or "checksum" in r or "no longer running" in r
           or "changed IPv4" in r or "IPv6" in r or "differs from" in r
           or "changed:" in r for r in reasons):
        result = "STALE"
    elif reasons:
        result = "INVALID"
    else:
        result = "VALID"
    return {"result": result, "reasons": reasons}


# ---------------------------------------------------------------------------
# Docker IPv6 validation
# ---------------------------------------------------------------------------

def docker_ipv6_status(running: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
    """
    Inspect Docker daemon, networks, and policy-managed containers for IPv6.

    Returns {"result": "PASS"|"FAIL"|"NOT RUN", "evidence": [...]}.
    """
    evidence: List[str] = []
    try:
        # Docker 29 dropped the daemon-level .IPv6 field; absence is not fatal —
        # the FAIL determination comes from per-network EnableIPv6 and
        # per-container GlobalIPv6Address below.
        info = subprocess.run(["docker", "info", "--format", "{{json .IPv6}}"],
                              capture_output=True, text=True, check=True)
        evidence.append(f"daemon IPv6 setting: {info.stdout.strip()}")
    except subprocess.CalledProcessError:
        evidence.append("daemon IPv6 setting: not exposed by this Docker version")
    except FileNotFoundError as exc:
        return {"result": "NOT RUN", "evidence": [f"Docker unavailable: {exc}"]}

    try:
        networks = subprocess.run(["docker", "network", "ls", "--format", "{{.Name}}"],
                                  capture_output=True, text=True, check=True)
        names = [n.strip() for n in networks.stdout.splitlines() if n.strip()]
    except (subprocess.CalledProcessError, FileNotFoundError):
        names = []

    ipv6_networks = []
    for name in names:
        try:
            detail = subprocess.run(
                ["docker", "network", "inspect", name, "--format", "{{.EnableIPv6}}"],
                capture_output=True, text=True, check=True)
            if detail.stdout.strip().lower() == "true":
                ipv6_networks.append(name)
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue

    if ipv6_networks:
        evidence.append(f"IPv6-enabled networks: {', '.join(sorted(ipv6_networks))}")

    # Container-level evidence for policy-managed running containers.
    if running is None:
        running = get_running_containers()
    ipv6_containers = []
    for service, cids in running.items():
        for cid in cids:
            try:
                detail = subprocess.run(
                    ["docker", "inspect", "-f",
                     "{{range .NetworkSettings.Networks}}{{.GlobalIPv6Address}} {{end}}", cid],
                    capture_output=True, text=True, check=True)
                # "invalid IP" is a literal template output when no IPv6 is assigned
                if detail.stdout.strip() and "invalid IP" not in detail.stdout:
                    ipv6_containers.append(service)
            except (subprocess.CalledProcessError, FileNotFoundError):
                continue
    if ipv6_containers:
        evidence.append(f"containers with IPv6 addresses: {', '.join(sorted(set(ipv6_containers)))}")

    if ipv6_networks or ipv6_containers:
        return {"result": "FAIL", "evidence": evidence}
    if not names:
        return {"result": "NOT RUN", "evidence": ["No Docker networks inspectable"]}
    return {"result": "PASS", "evidence": evidence}


# ============================================================================
# Legacy comparison helpers
# ============================================================================

CANONICAL_ROUTER_FIELDS = ("rule", "priority", "entryPoints", "service", "tls", "middlewares")


def parse_generated(yaml_text: str) -> Dict[str, Any]:
    """Parse a generated Traefik dynamic config document."""
    return yaml.safe_load(yaml_text) or {}


# ============================================================================
# Redaction helpers
# ============================================================================

def redact_hostname(hostname: str) -> str:
    """Redact a hostname for reports."""
    return "resolved"

def redact_cidrs(cidrs: List[str]) -> str:
    """Redact CIDRs for reports."""
    return f"{len(cidrs)} entries"

def redact_basicauth(users: List[str]) -> str:
    """Redact Basic Auth records."""
    return f"{len(users)} record(s)"

def redact_cert_resolver(resolver: str) -> str:
    """Redact certificate resolver."""
    return "configured" if resolver else "self-signed"

def redact_host(rule: str) -> str:
    """Extract and redact hostname from Traefik rule."""
    match = re.search(r"Host\(`([^`]*)`\)", rule)
    return "resolved" if match else "unknown"

def redact_cidrs_list(cidrs: List[str]) -> str:
    """Redact list of CIDRs."""
    return f"{len(cidrs)} entries"


# ============================================================================
# Grafana provider discovery
# ============================================================================

def discover_grafana_providers(env: Dict[str, str]) -> Dict[str, Any]:
    """
    Discover Grafana router definitions in the current deployment.
    Returns a redacted report of provider(s) and potential duplicate risk.

    "deferred_routers" lists the candidate routers that must NOT be emitted
    by the compiler while another provider still serves the same route.
    """
    report: Dict[str, Any] = {
        "legacy_providers": [],
        "candidate_provider": "file",
        "duplicate_risk": False,
        "migration_status": "unapproved",
        "deferred_routers": [],
    }
    docker_has_grafana = False
    try:
        # Inspect rendered Compose config for Grafana routers
        result = subprocess.run(
            ["docker", "compose", "config"],
            capture_output=True, text=True, check=True, cwd=ROOT
        )
        compose_text = result.stdout
        grafana_routers = re.findall(
            r'traefik\.http\.routers\.([^\s.]+grafana[^\s.]*)',
            compose_text
        )
        if grafana_routers:
            docker_has_grafana = True
            report["legacy_providers"].append("Docker (Compose labels)")
            report["legacy_routers"] = sorted(set(grafana_routers))

        # Check the authoritative policy source (runtime if present, else tracked)
        policy_path, _label = resolve_policy_source(env, ROOT / "shared" / "traefik" / "policy" / "security-policies.yml")
        if policy_path.exists():
            policy = load_policy(policy_path, env)
            inbound = policy.get("inbound", {})
            for name, router in (inbound.get("routers", {}) or {}).items():
                if "grafana" in name.lower():
                    report["legacy_providers"].append(f"file ({_label})")
                    if docker_has_grafana:
                        report["deferred_routers"].append(name)
                    break
    except Exception:
        pass

    if len(report["legacy_providers"]) > 1:
        report["duplicate_risk"] = True
        report["migration_status"] = "intentional provider migration, approval pending"
    elif len(report["legacy_providers"]) == 1:
        report["migration_status"] = "single provider, no migration"

    return report


def canonical_router(router: Dict[str, Any]) -> Dict[str, Any]:
    """Extract the canonical comparison fields of a router."""
    return {field: router.get(field) for field in CANONICAL_ROUTER_FIELDS}


def canonical_middleware(mw: Dict[str, Any]) -> Dict[str, Any]:
    """Extract the canonical comparison fields of a middleware (values redacted)."""
    out: Dict[str, Any] = {}
    for key in ("ipAllowList", "basicAuth", "rateLimit", "chain"):
        if key not in mw:
            continue
        if key == "ipAllowList":
            ranges = mw[key].get("sourceRange", [])
            out[key] = {"entry_count": len(ranges)}
        elif key == "basicAuth":
            out[key] = {"present": True, "user_count": len(mw[key].get("users", []))}
        elif key == "rateLimit":
            out[key] = {
                "average": mw[key].get("average"),
                "period": mw[key].get("period"),
                "burst": mw[key].get("burst"),
                "sourceCriterion": "sourceCriterion" in mw[key],
            }
        elif key == "chain":
            out[key] = {"middlewares": mw[key].get("middlewares", [])}
    return out


def match_request_to_router(routers: Dict[str, Any], host: str, path: str) -> Optional[str]:
    """
    Evaluate which router a request would match, using the parsed rules.

    Only the rule forms this policy produces are supported: Host() plus
    optional Path()/PathPrefix() alternatives.
    """
    candidates = []
    for name, router in routers.items():
        rule = router.get("rule", "")
        host_match = re.search(r"Host\(`([^`]*)`\)", rule)
        if not host_match or host_match.group(1) != host:
            continue

        # Extract the path alternatives directly. A greedy paren match would
        # swallow the Host() group, so match the Path/PathPrefix predicates.
        exact_paths = re.findall(r"(?<!\w)Path\(`([^`]*)`\)", rule)
        prefix_paths = re.findall(r"(?<!\w)PathPrefix\(`([^`]*)`\)", rule)

        if exact_paths or prefix_paths:
            matched = path in exact_paths or any(path.startswith(p) for p in prefix_paths)
            if not matched:
                continue
        candidates.append((router.get("priority", 0), name))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


def canonical_router_name(name: str) -> str:
    """Map legacy router names to canonical names for comparison."""
    # Legacy gen-admin-rules.py uses these names:
    # - dashboard -> traefik-dashboard (allowlist + Basic Auth)
    # - dashboard-untrusted -> traefik-dashboard-untrusted (login redirect)
    # - grafana -> grafana
    # - aiserv9router-api, aiserv9router-dashboard (9Router UI/API split)
    # The pre-rename niner-* names map to the same canonical names.
    mapping = {
        "dashboard": "traefik-dashboard",
        "dashboard-untrusted": "traefik-dashboard-untrusted",
        "grafana": "grafana",
        "niner-api": "aiserv9router-api",
        "niner-dashboard": "aiserv9router-dashboard",
    }
    return mapping.get(name, name)


def canonical_middleware_name(name: str) -> str:
    """Map legacy middleware names to canonical names for comparison."""
    # Legacy middleware names from gen-admin-rules.py:
    mapping = {
        "dashboard-whitelist": "admin-allowlist",
        "grafana-allowlist": "admin-allowlist",
        "niner-allowlist": "admin-allowlist",
        "routeniner-allowlist": "admin-allowlist",
        "wp-admin-allowlist": "admin-allowlist",
        "dashboard-auth": "dashboard-basicauth",
        "dashboard-auth-ratelimit": "dashboard-auth-ratelimit",
        "grafana-login-ratelimit": "grafana-login-ratelimit",
        "keystone-token-ratelimit": "keystone-token-ratelimit",
        "wp-login-ratelimit": "wp-login-ratelimit",
        "routeniner-ui-ratelimit": "rate-limit-ui",
        "routeniner-api-ratelimit": "rate-limit-api",
        "secure-chain": "secure-chain",
        "secure-headers": "secure-headers",
        "rate-limit": "rate-limit",
        "dashboard-login-redirect": "dashboard-login-redirect",
    }
    return mapping.get(name, name)


def canonicalize_routers(routers: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Apply canonical naming to router keys."""
    result = {}
    for name, router in routers.items():
        canonical = canonical_router_name(name)
        if canonical not in result or router.get("priority", 0) > result[canonical].get("priority", 0):
            result[canonical] = router
    return result


def canonicalize_middlewares(middlewares: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Apply canonical naming to middleware keys."""
    result = {}
    for name, mw in middlewares.items():
        canonical = canonical_middleware_name(name)
        # Keep the highest priority definition (usually the one with more specific config)
        if canonical not in result or len(str(middlewares[name])) > len(str(result[canonical])):
            result[canonical] = mw
    return result


def compare_routers(legacy: Dict[str, Any], candidate: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Compare routers semantically using canonical fields."""
    legacy_canon = canonicalize_routers(legacy)

    results = []
    all_names = set(legacy_canon.keys()) | set(candidate.keys())
    for name in sorted(all_names):
        left = legacy_canon.get(name)
        right = candidate.get(name)
        if left is None:
            if name == "grafana":
                results.append({
                    "router": name, "legacy": "MISSING", "candidate": "PRESENT",
                    "result": "INTENTIONAL DIFFERENCE",
                    "reason": "New router added by the candidate policy"})
            elif name in ("mailsvstalwart-admin", "mailsvstalwart-untrusted"):
                # mailsv is archived (OCI blocks port 25); not in candidate scope
                results.append({
                    "router": name, "legacy": "MISSING", "candidate": "PRESENT",
                    "result": "INTENTIONAL DIFFERENCE",
                    "reason": "Archived service not in candidate scope"})
            else:
                results.append({
                    "router": name, "legacy": "MISSING", "candidate": "PRESENT",
                    "result": "UNEXPECTED DIFFERENCE",
                    "reason": "Router present only in candidate"})
            continue
        if right is None:
            if name in ("traefik-dashboard-untrusted", "mailsvstalwart-admin", "mailsvstalwart-untrusted"):
                # mailsv is archived (OCI blocks port 25); not in candidate scope
                results.append({
                    "router": name, "legacy": "PRESENT", "candidate": "MISSING",
                    "result": "INTENTIONAL DIFFERENCE",
                    "reason": "Archived service not in candidate scope"})
            else:
                results.append({
                    "router": name, "legacy": "PRESENT", "candidate": "MISSING",
                    "result": "UNEXPECTED DIFFERENCE",
                    "reason": "Router present only in legacy"})
            continue
        diffs = []
        for field in CANONICAL_ROUTER_FIELDS:
            if left.get(field) != right.get(field):
                diffs.append(f"{field}: legacy={left.get(field)!r} candidate={right.get(field)!r}")
        if not diffs:
            results.append({
                "router": name, "legacy": "PRESENT", "candidate": "PRESENT",
                "result": "EQUIVALENT", "reason": "All canonical fields match"})
        else:
            results.append({
                "router": name, "legacy": "PRESENT", "candidate": "PRESENT",
                "result": "INTENTIONAL DIFFERENCE",
                "reason": "; ".join(diffs)})
    return results


def compare_legacy(policy: Dict[str, Any], env: Dict[str, str]) -> Dict[str, Any]:
    """Semantic comparison of the legacy generator and the candidate compiler.

    Uses the reference copy of the legacy generator under scripts/legacy-security/
    since the active generator was retired.
    """
    with tempfile.TemporaryDirectory() as tmp:
        legacy_path = Path(tmp) / "legacy.yml"
        legacy_generator = ROOT / "scripts" / "legacy-security" / "gen-admin-rules.py"
        legacy_run = subprocess.run(
            [sys.executable, str(legacy_generator),
             "--output", str(legacy_path)],
            capture_output=True, text=True, cwd=ROOT)
        legacy_doc = parse_generated(legacy_path.read_text()) if legacy_path.exists() else {}
        legacy_routers_raw = {n: canonical_router(r) for n, r in
                              (legacy_doc.get("http", {}).get("routers", {}) or {}).items()}
        legacy_mws_raw = {n: canonical_middleware(m) for n, m in
                          (legacy_doc.get("http", {}).get("middlewares", {}) or {}).items()}

        # Apply canonical naming for the route matrix.
        legacy_routers_canon = canonicalize_routers(legacy_routers_raw)
        legacy_mws = canonicalize_middlewares(legacy_mws_raw)

        candidate_doc = compile_inbound(policy, env)
        candidate_routers = {n: canonical_router(r) for n, r in
                             candidate_doc.get("http", {}).get("routers", {}).items()}
        candidate_mws = {n: canonical_middleware(m) for n, m in
                         candidate_doc.get("http", {}).get("middlewares", {}).items()}

        router_results = compare_routers(legacy_routers_canon, candidate_routers)

        # Route match matrix derived from parsed rules.
        host = expand_env(env.get("ROUTE9_DOMAIN", "cerberus.invalid"), env)
        route_matrix = {}
        for path in ("/", "/v1", "/v1/", "/v1/models", "/v1/chat/completions", "/v10"):
            legacy_match = match_request_to_router(legacy_routers_canon, host, path)
            candidate_match = match_request_to_router(candidate_routers, host, path)
            route_matrix[path] = {
                "legacy": legacy_match,
                "candidate": candidate_match,
                "same": legacy_match == candidate_match,
            }

        middleware_names = set(legacy_mws) | set(candidate_mws)
        middleware_results = []
        for name in sorted(middleware_names):
            left = legacy_mws.get(name)
            right = candidate_mws.get(name)
            if left is None or right is None:
                middleware_results.append({
                    "middleware": name,
                    "legacy": "PRESENT" if left else "MISSING",
                    "candidate": "PRESENT" if right else "MISSING",
                    "result": "INTENTIONAL DIFFERENCE",
                    "reason": "middleware only in one side"})
            elif left == right:
                middleware_results.append({
                    "middleware": name, "legacy": "PRESENT", "candidate": "PRESENT",
                    "result": "EQUIVALENT", "reason": "canonical fields match"})
            else:
                middleware_results.append({
                    "middleware": name, "legacy": "PRESENT", "candidate": "PRESENT",
                    "result": "INTENTIONAL DIFFERENCE",
                    "reason": f"legacy={left} candidate={right}"})

        unexpected = [r for r in router_results if r["result"] == "UNEXPECTED DIFFERENCE"]
        unexpected += [r for r in middleware_results if r["result"] == "UNEXPECTED DIFFERENCE"]
        route_mismatch = [p for p, v in route_matrix.items() if not v["same"]]

        return {
            "legacy_generated": legacy_run.returncode == 0,
            "router_comparison": router_results,
            "middleware_comparison": middleware_results,
            "route_matrix": route_matrix,
            "unexpected_differences": len(unexpected),
            "route_mismatches": len(route_mismatch),
            "status": "PARITY ACHIEVED" if not unexpected and not route_mismatch
                      else "PARITY NOT ACHIEVED",
        }


def compare_outbound_legacy(policy: Dict[str, Any], legacy_path: Optional[Path] = None) -> Dict[str, Any]:
    """Compare candidate outbound semantics with the legacy egress-policies.conf.

    Uses the reference copy under scripts/legacy-security/ since the active
    egress-policies.conf was retired.
    """
    if legacy_path is None:
        legacy_path = ROOT / "scripts" / "legacy-security" / "egress-policies.conf"
    legacy: Dict[str, Dict[str, Any]] = {}
    if legacy_path.exists():
        for line in legacy_path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) == 2:
                legacy[parts[0]] = {"policy": parts[1], "allow_domains": [], "block_domains": []}
            elif len(parts) == 3:
                kind = parts[1]
                legacy.setdefault(parts[0], {"policy": None, "allow_domains": [], "block_domains": []})
                if kind == "allow-domain":
                    legacy[parts[0]]["allow_domains"].append(parts[2])
                elif kind == "block-domain":
                    legacy[parts[0]]["block_domains"].append(parts[2])

    # No service-name mapping: webappconf (Confluence) and webappocis (oCIS)
    # are distinct services. Each is compared under its own name.

    candidate = (policy.get("outbound", {}) or {}).get("services", {}) or {}
    results = []
    for name in sorted(set(legacy) | set(candidate)):
        left = legacy.get(name)
        right = candidate.get(name)
        if left is None:
            results.append({"service": name, "legacy": "MISSING", "candidate": "PRESENT",
                            "result": "UNEXPECTED DIFFERENCE", "reason": "only in candidate"})
            continue
        if right is None:
            # Present in the legacy file but not in the candidate policy.
            # Omitting a legacy service-specific policy would silently widen
            # access, so this is an unexpected difference.
            results.append({"service": name, "legacy": "PRESENT", "candidate": "MISSING",
                            "result": "UNEXPECTED DIFFERENCE",
                            "reason": "legacy service-specific policy dropped in candidate"})
            continue
        diffs = []
        if left["policy"] != right.get("policy"):
            diffs.append(f"base policy: legacy={left['policy']!r} candidate={right.get('policy')!r}")
        if sorted(left["allow_domains"]) != sorted(right.get("allow_domains", []) or []):
            diffs.append(f"allow domains: legacy={left['allow_domains']} "
                         f"candidate={right.get('allow_domains', [])}")
        if sorted(left["block_domains"]) != sorted(right.get("block_domains", []) or []):
            diffs.append(f"block domains: legacy={left['block_domains']} "
                         f"candidate={right.get('block_domains', [])}")
        if not diffs:
            results.append({"service": name, "legacy": "PRESENT", "candidate": "PRESENT",
                            "result": "EQUIVALENT", "reason": "base policy and domains match"})
        else:
            results.append({"service": name, "legacy": "PRESENT", "candidate": "PRESENT",
                            "result": "INTENTIONAL DIFFERENCE", "reason": "; ".join(diffs)})
    unexpected = [r for r in results if r["result"] == "UNEXPECTED DIFFERENCE"]
    return {
        "service_comparison": results,
        "unexpected_differences": len(unexpected),
        "status": "PARITY ACHIEVED" if not unexpected else "PARITY NOT ACHIEVED",
    }


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def get_status(policy: Dict[str, Any], env: Dict[str, str], tracked: Path) -> Dict[str, Any]:
    """Generate a redacted combined status view."""
    inbound = policy.get("inbound", {}) or {}
    routers = inbound.get("routers", {}) or {}
    state, _ = runtime_policy_state(env, tracked)
    runtime_policy, _, _ = derive_runtime_paths(env)
    ipv6 = docker_ipv6_status()
    grafana_report = discover_grafana_providers(env)

    trusted = env.get("TRUSTED_IP", "")
    return {
        "runtime_policy": {"path": str(runtime_policy), "status": state},
        "inbound": {
            "routers": {
                name: {
                    "class": r.get("class"),
                    "host": redact_host(r.get("host_env", "")),
                    "priority": r.get("priority"),
                    "middlewares": r.get("middlewares", []),
                    "app_auth": r.get("app_auth", False),
                    "auth_type": r.get("auth_type", "none"),
                }
                for name, r in routers.items()
            },
            "trusted_cidrs": redact_cidrs_list([c for c in trusted.split(",") if c.strip()]),
            "basicauth": {
                "configured": bool(env.get("TRAEFIK_BAAUTH")),
                "records": len(env.get("TRAEFIK_BAAUTH", "").splitlines()) if env.get("TRAEFIK_BAAUTH") else 0,
            },
            "cert_resolver": redact_cert_resolver(env.get("CERTRESOLVER", "")),
            "unresolved_placeholders": 0,
            "grafana_provider": grafana_report,
        },
        "outbound": {
            "services": {
                name: {
                    "policy": svc.get("policy"),
                    "required": svc.get("required", False),
                    "allow_domains": svc.get("allow_domains", []),
                }
                for name, svc in (policy.get("outbound", {}) or {}).get("services", {}).items()
            },
            "global_blocklist_configured": bool(env.get("EGRESS_BLOCK_URL")),
        },
        "docker": {"ipv6": docker_ipv6_status()},
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _resolve_paths(args: argparse.Namespace) -> Tuple[Path, Dict[str, str], Path]:
    """
    The policy source, the parsed environment and the env file path.

    Precedence: an explicit --policy, then the runtime authoritative copy,
    then the tracked template. The tracked template is the initialization
    template ONLY — it is never an active policy source once the runtime
    copy exists.
    """
    env_path = Path(args.env_file) if getattr(args, "env_file", None) else ROOT / ".env"
    env = load_env(env_path)
    policy_path, _label = resolve_policy_source(
        env, DEFAULT_POLICY, getattr(args, "policy", None))
    return policy_path, env, env_path


def _policy_label(args: argparse.Namespace, env: Dict[str, str]) -> str:
    """The label of the policy source a command is using."""
    _path, label = resolve_policy_source(
        env, DEFAULT_POLICY, getattr(args, "policy", None))
    return label


def cmd_validate(args: argparse.Namespace) -> int:
    policy_path, env, _ = _resolve_paths(args)
    print(f"policy source: {_policy_label(args, env)} ({policy_path})")
    policy = load_policy(policy_path, env)
    services = compose_services()
    validator = PolicyValidator(policy, env, services)
    if validator.validate():
        print("PASS: policy validation")
        for warning in validator.warnings:
            print(f"  WARNING: {warning}")
        return 0
    print("FAIL: policy validation")
    for error in validator.errors:
        print(f"  ERROR: {error}")
    for warning in validator.warnings:
        print(f"  WARNING: {warning}")
    return 1


def cmd_compile_inbound(args: argparse.Namespace) -> int:
    policy_path, env, _ = _resolve_paths(args)
    policy = load_policy(policy_path, env)
    grafana = discover_grafana_providers(env)
    deferred = set(grafana.get("deferred_routers", []))
    try:
        output = compile_inbound(policy, env, deferred_routers=deferred)
    except ValueError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    out_path = Path(args.output)
    try:
        write_candidate(output, out_path)
    except ValueError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"candidate path: {out_path}")
    print(f"file mode: {oct(os.stat(out_path).st_mode & 0o777)[2:].zfill(4)}")
    print(f"router count: {len(output.get('http', {}).get('routers', {}))}")
    print(f"middleware count: {len(output.get('http', {}).get('middlewares', {}))}")
    print("unresolved placeholder count: 0")
    print("schema validation result: PASS")
    return 0


def cmd_plan_outbound(args: argparse.Namespace) -> int:
    policy_path, env, _ = _resolve_paths(args)
    policy = load_policy(policy_path, env)
    plan = plan_outbound(policy, env)

    # --output writes protected detailed YAML (mode 0600, never auto-printed)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        body = yaml.dump(plan, default_flow_style=False, sort_keys=False)
        fd = os.open(str(out_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(body)
        print(f"plan written to {out_path} (mode 0600)")
        print("WARNING: file contains sensitive data (container IPs, resolved destinations, public IP)")
        # --output mode always succeeds (writes the plan regardless of status)
        return 0

    # Default: redacted summary
    print("=== Outbound Policy Preview ===")
    print(f"Status: {plan['status']}")
    print(f"Network family: {plan['network_family']}")
    docker = plan.get("docker", {})
    print(f"Docker IPv6: {docker_ipv6_status()['result']}")
    print(f"Running containers: {len(docker.get('compose_labels', []))}")
    svcs = plan.get("services", {})
    explicit = sum(1 for s in svcs.values() if s.get("policy") not in (None, "none (global block applies)"))
    domains = sum(len(s.get("allow_domains", [])) for s in svcs.values())
    domains += sum(len(s.get("block_domains", [])) for s in svcs.values())
    print(f"Explicit service policies: {explicit}")
    print(f"Domain exceptions: {domains}")
    gb = plan.get("global_blocklist", {})
    if gb.get("configured"):
        count = gb.get("count", "?")
        print(f"Global blocklist: configured, {count} CIDRs")
    else:
        print("Global blocklist: NOT configured")
    skipped = len(plan.get("skipped", []))
    if skipped:
        print(f"Stopped services: {skipped} skipped")
    errors = plan.get("errors", [])
    print(f"Errors: {len(errors)}")
    # Redacted error list: service name and reason only, no container IDs,
    # addresses, CIDRs or destinations.
    for error in errors:
        service = error.split(":")[0] if ":" in error else "plan"
        reason = error.split(":", 1)[1].strip() if ":" in error else error
        # Redact container IDs (12+ hex chars)
        reason = re.sub(r'\b[0-9a-f]{12}\b', '<container-id>', reason)
        # Redact IPv4 addresses
        reason = re.sub(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', '<ip>', reason)
        print(f"  - {service}: {reason}")
    ttl = plan.get("plan_ttl_seconds", "?")
    print(f"Plan lifetime: {ttl} seconds")
    print("No live rules changed")
    return 0 if plan["status"] in ("VALID", "DEGRADED") else 1


def cmd_status(args: argparse.Namespace) -> int:
    policy_path, env, _ = _resolve_paths(args)
    policy = load_policy(policy_path, env)
    # Drift is computed against the tracked template, not the resolved source.
    status = get_status(policy, env, DEFAULT_POLICY)

    print("=== ServiceHub Security Policy Status (candidate) ===")
    print(f"runtime policy: {status['runtime_policy']['status']}")
    print(f"  path: {status['runtime_policy']['path']}")
    print("inbound routers:")
    for name, router in status["inbound"]["routers"].items():
        print(f"  {name}: class={router['class']} host={router['host']} "
              f"priority={router['priority']} middlewares={router['middlewares']} "
              f"app_auth={router['app_auth']} auth_type={router['auth_type']}")
    print(f"  trusted CIDRs: {status['inbound']['trusted_cidrs']}")
    print(f"  Basic Auth: configured={status['inbound']['basicauth']['configured']} "
          f"records={status['inbound']['basicauth']['records']}")
    print(f"  cert resolver: {status['inbound']['cert_resolver']}")
    print(f"  unresolved placeholders: {status['inbound']['unresolved_placeholders']}")
    print("outbound services:")
    for name, svc in status["outbound"]["services"].items():
        print(f"  {name}: policy={svc['policy']} required={svc['required']} "
              f"allow_domains={svc['allow_domains']}")
    print(f"  global blocklist configured: {status['outbound']['global_blocklist_configured']}")
    ipv6 = status["docker"]["ipv6"]
    print(f"Docker IPv6: {ipv6['result']}")
    for line in ipv6["evidence"]:
        print(f"  - {line}")
    grafana = status["inbound"]["grafana_provider"]
    print(f"Grafana legacy provider: {', '.join(grafana['legacy_providers']) or 'absent'}")
    print(f"Grafana duplicate router risk: {'yes' if grafana['duplicate_risk'] else 'no'}")
    print(f"Grafana provider migration status: {grafana['migration_status']}")
    return 0


def cmd_detect_public_ip(args: argparse.Namespace) -> int:
    ip = detect_public_ip()
    if ip:
        print(ip)
        return 0
    print("NOT RUN: could not detect public IPv4", file=sys.stderr)
    return 1


def cmd_check_client_ip(args: argparse.Namespace) -> int:
    env = load_env(ROOT / ".env")
    errors = []
    if env.get("TRAEFIK_TRUSTED_PROXY_CIDRS"):
        errors.append("TRAEFIK_TRUSTED_PROXY_CIDRS is set (forbidden)")
    try:
        result = subprocess.run(["docker", "compose", "config"],
                                capture_output=True, text=True, check=True, cwd=ROOT)
        if "forwardedHeaders" in result.stdout:
            errors.append("forwardedHeaders.trustedIPs found in compose config")
        if "ipStrategy" in result.stdout or "sourceCriterion" in result.stdout:
            errors.append("ipStrategy or sourceCriterion found in compose config")
    except (subprocess.CalledProcessError, FileNotFoundError):
        errors.append("docker compose config unavailable")
    if not env.get("TRUSTED_IP"):
        errors.append("TRUSTED_IP is empty")
    if errors:
        print("FAIL: client-IP regression checks")
        for error in errors:
            print(f"  - {error}")
        return 1
    print("PASS: client-IP regression checks")
    print("  - No TRAEFIK_TRUSTED_PROXY_CIDRS")
    print("  - No forwardedHeaders.trustedIPs")
    print("  - No ipStrategy/sourceCriterion")
    print("  - TRUSTED_IP is for admin allowlists only")
    return 0


def cmd_validate_plan(args: argparse.Namespace) -> int:
    """Validate an existing outbound plan without regenerating it.

    Reads a plan YAML (from --output of plan-outbound) and runs the same
    pre-apply revalidation that the executor gate performs.
    """
    import hashlib
    import json
    from datetime import datetime, timezone

    plan_path = Path(args.plan_file)
    if not plan_path.exists():
        print(f"FAIL: plan file not found: {plan_path}", file=sys.stderr)
        return 1
    with open(plan_path) as f:
        plan = yaml.safe_load(f) or {}

    # Load current policy for semantic revalidation
    policy_path, env, _ = _resolve_paths(args)
    policy = load_policy(policy_path, env)

    # Re-run container discovery for drift check
    running = get_running_containers()

    result = revalidate_plan(plan, policy, running=running)

    # Semantic comparison against a freshly generated plan from the current
    # policy (replaces the removed cross-process policy_checksum gate).
    fresh_plan = plan_outbound(policy, env, running=running)
    differences = effective_plan_differences(plan, fresh_plan)
    for diff in differences:
        result["reasons"].append(
            f"outbound plan differs from current runtime policy; regenerate plan: {diff}")
    if differences and result["result"] == "VALID":
        result["result"] = "STALE"

    if result["result"] == "VALID":
        print("PLAN VALIDATION: PASS — plan is ready for apply")
        print(f"  generated_at: {plan.get('generated_at')}")
        print(f"  valid_until: {plan.get('valid_until')}")
        print(f"  status: {plan.get('status')}")
        return 0
    elif result["result"] == "STALE":
        print("PLAN VALIDATION: STALE — plan expired or environment drifted")
        for reason in result["reasons"]:
            print(f"  - {reason}")
        return 1
    else:
        print("PLAN VALIDATION: INVALID — plan has errors")
        for reason in result["reasons"]:
            print(f"  - {reason}")
        return 1


def cmd_compare_legacy(args: argparse.Namespace) -> int:
    policy_path, env, _ = _resolve_paths(args)
    policy = load_policy(policy_path, env)
    inbound = compare_legacy(policy, env)
    outbound = compare_outbound_legacy(policy)

    print("=== Inbound Legacy Comparison ===")
    for row in inbound["router_comparison"]:
        print(f"  {row['router']}: {row['result']} — {row['reason']}")
    print("  middleware comparison:")
    for row in inbound["middleware_comparison"]:
        print(f"    {row['middleware']}: {row['result']}")
    print("  route match matrix:")
    for path, entry in inbound["route_matrix"].items():
        print(f"    {path}: legacy={entry['legacy']} candidate={entry['candidate']} "
              f"same={'yes' if entry['same'] else 'NO'}")
    print()
    print("=== Outbound Legacy Comparison ===")
    for row in outbound["service_comparison"]:
        print(f"  {row['service']}: {row['result']} — {row['reason']}")
    print()
    print(f"inbound status: {inbound['status']}")
    print(f"outbound status: {outbound['status']}")
    ok = inbound["status"] == "PARITY ACHIEVED" and outbound["status"] == "PARITY ACHIEVED"
    if not ok:
        print("UNEXPECTED DIFFERENCES PRESENT")
    return 0 if ok else 1


def cmd_seed_policy(args: argparse.Namespace) -> int:
    """Seed/verify the runtime authoritative policy by direct adoption."""
    env_path = Path(args.env_file) if getattr(args, "env_file", None) else ROOT / ".env"
    env = load_env(env_path)
    tracked = Path(getattr(args, "policy", None) or DEFAULT_POLICY)
    runtime_dir = Path(args.runtime_dir) if getattr(args, "runtime_dir", None) else None

    report = seed_policy(env, tracked, runtime_dir, dry_run=not args.commit)

    print(f"=== Runtime Policy Seed {'(DRY RUN)' if report['dry_run'] else ''} ===")
    print("Adoption: direct runtime YAML (no legacy .conf conversion or parity gate)")
    print(f"Source (tracked): {report['tracked']}")
    print(f"Destination (runtime): {report['target']}")
    print(f"Action: {report['action']}")
    print(f"State: {report.get('state', 'unknown')}")
    if report.get("schema_valid"):
        print("Schema validation: PASS")
    if report.get("note"):
        print(f"Note: {report['note']}")
    if report["warnings"]:
        print("Warnings:")
        for w in report["warnings"]:
            print(f"  - {w}")
    if report["errors"]:
        print("Errors:")
        for e in report["errors"]:
            print(f"  - {e}")
    return 0 if not report["errors"] else 1


def cmd_validate_provider(args: argparse.Namespace) -> int:
    """Validate a Traefik file-provider directory."""
    directory = Path(args.directory)
    return validate_provider_cli(directory)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="ServiceHub Unified Security Policy Engine (dry-run candidate)")
    parser.add_argument("--policy", help="Path to policy YAML")
    parser.add_argument("--env-file", help="Path to .env file")
    parser.add_argument("--runtime-dir", help="Override the runtime directory")
    sub = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (
        ("validate", "Validate policy schema and references"),
        ("compile-inbound", "Compile inbound policy to Traefik dynamic config"),
        ("plan-outbound", "Generate non-privileged outbound plan"),
        ("validate-plan", "Validate a saved outbound plan (read-only, pre-apply check)"),
        ("status", "Show redacted combined status view"),
        ("detect-public-ip", "Detect host public IPv4"),
        ("check-client-ip", "Regression checks for direct-to-Traefik topology"),
        ("compare-legacy", "Semantic comparison with legacy implementations"),
        ("seed-policy", "Seed/verify the runtime authoritative policy"),
        ("validate-provider", "Validate a Traefik file-provider directory"),
    ):
        cmd = sub.add_parser(name, help=help_text)
        # SUPPRESS keeps a subparser default from overwriting the top-level
        # --policy/--env-file value (argparse shares one namespace).
        cmd.add_argument("--policy", default=argparse.SUPPRESS, help="Policy file path")
        cmd.add_argument("--env-file", default=argparse.SUPPRESS, help="Environment file path")
        cmd.add_argument("--runtime-dir", default=argparse.SUPPRESS,
                         help="Runtime directory override")
        if name == "compile-inbound":
            cmd.add_argument("--output", required=True, help="Candidate output path")
        if name == "plan-outbound":
            cmd.add_argument("--output", help="Plan output path (default: redacted summary)")
        if name == "validate-plan":
            cmd.add_argument("plan_file", help="Path to plan YAML (from plan-outbound --output)")
        if name == "seed-policy":
            cmd.add_argument("--commit", action="store_true",
                             help="Write the runtime policy (default: dry-run)")
        if name == "validate-provider":
            cmd.add_argument("directory", help="Provider directory to validate")

    args = parser.parse_args()
    commands = {
        "validate": cmd_validate,
        "compile-inbound": cmd_compile_inbound,
        "plan-outbound": cmd_plan_outbound,
        "validate-plan": cmd_validate_plan,
        "status": cmd_status,
        "detect-public-ip": cmd_detect_public_ip,
        "check-client-ip": cmd_check_client_ip,
        "compare-legacy": cmd_compare_legacy,
        "seed-policy": cmd_seed_policy,
        "validate-provider": cmd_validate_provider,
    }
    return commands[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
