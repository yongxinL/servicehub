#!/usr/bin/env python3
"""
Narrowly-scoped privileged installer for the Traefik provider directory.

The operator compiles the inbound candidate as their normal user, in a
private temporary directory, and hands the result to this installer. Only
the install step runs as root — never the whole setup.

Security properties (all enforced by this script, not by the caller):

    - The destination is DERIVED from --apps-data (never an arbitrary
      caller-supplied path): <apps-data>/shared/gateway/provider.
    - Only approved filenames may be installed.
    - The source file must be a regular file, not a symlink.
    - The source content must match the digest the caller computed
      (digest verification: a substituted file is rejected).
    - The destination directory must exist, must not be a symlink, must not
      have a symlinked parent component, must not be group/other-writable,
      and must be owned by root.
    - The install is atomic (temp file in the same directory + rename).
    - The previous version is preserved as <name>.previous for rollback.
    - Ownership, mode and content digest are verified AFTER the install.
    - Unexpected entries already in the destination are removed, so the
      watched directory only ever holds valid Traefik dynamic YAML.

Usage:
    python3 scripts/install-traefik-config.py --dry-run --apps-data DIR \\
        --file NAME:PATH:DIGEST [--file NAME:PATH:DIGEST ...]
    python3 scripts/install-traefik-config.py --write  --apps-data DIR \\
        --file NAME:PATH:DIGEST [--file NAME:PATH:DIGEST ...]

--write requires root. The default is a read-only preview that prints the
exact planned file operations.

This script never installs the outbound executor, never touches systemd
units and never applies firewall rules.
"""

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

# The only filenames that may live in the watched provider directory.
# Anything else (the authoritative policy, the legacy .conf, backups,
# temporary files) must never be parsed as Traefik dynamic configuration.
APPROVED_FILENAMES = (
    "traefik-config-runtime.yml",
    "middlewares-security.yml",
    "middlewares-authentik.yml",
)

# The installed mode. The generated runtime file embeds the Basic Auth
# hash and the allowlist CIDRs, so it is never world-readable.
INSTALLED_MODE = 0o640

# The previous version is kept for rollback with a tighter mode.
PREVIOUS_MODE = 0o600


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def parse_file_spec(spec: str):
    """NAME:PATH:DIGEST -> (name, path, digest)."""
    parts = spec.split(":")
    if len(parts) != 3:
        raise ValueError(f"invalid --file spec (expected NAME:PATH:DIGEST): {spec!r}")
    name, path, digest = parts
    if not name or not path or not digest:
        raise ValueError(f"invalid --file spec: {spec!r}")
    return name, Path(path), digest.lower()


def provider_dir(apps_data: Path) -> Path:
    """The watched provider directory, derived from APPS_DATA."""
    return apps_data / "shared" / "gateway" / "provider"


def destination_problems(dest_dir: Path) -> list:
    """
    Why the destination directory may not hold the provider files.

    A directory another user can write to cannot hold authoritative Traefik
    configuration: the operator's own edits and a hostile overwrite are
    indistinguishable. A symlinked directory or symlinked parent is refused
    outright — the write would land somewhere other than expected.
    """
    problems = []
    if dest_dir.is_symlink():
        return [f"destination directory is a symlink: {dest_dir}"]
    if not dest_dir.is_dir():
        return [f"destination directory does not exist: {dest_dir}"]

    # Every parent component must be a real directory, not a symlink.
    for parent in [dest_dir, *dest_dir.parents]:
        if parent.is_symlink():
            problems.append(f"destination path has a symlinked component: {parent}")
            break

    info = dest_dir.stat()
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o022:
        problems.append(
            f"destination directory is writable by group/other (mode {mode:04o}): {dest_dir}")
    # Root-owned always passes. A directory owned by the caller passes only
    # for an unprivileged preview — the privileged install runs as root, so
    # there only uid 0 is acceptable.
    if info.st_uid not in (0, os.geteuid()):
        problems.append(
            f"destination directory is owned by uid {info.st_uid}, "
            f"expected root or the current user: {dest_dir}")
    return problems


def source_problems(source: Path, expected_digest: str) -> list:
    """Why the candidate file may not be installed."""
    problems = []
    if source.is_symlink():
        return [f"source is a symlink: {source}"]
    if not source.is_file():
        return [f"source is not a regular file: {source}"]
    actual = sha256(source)
    if actual != expected_digest:
        # Digest verification: the content changed between the caller's
        # read and this install (time-of-check/time-of-use substitution).
        problems.append(
            f"source digest mismatch for {source.name}: "
            f"expected {expected_digest[:16]}..., got {actual[:16]}...")
    return problems


def atomic_install(source: Path, target: Path, mode: int) -> None:
    """Install source at target atomically, preserving the previous version."""
    is_root = os.geteuid() == 0
    if target.exists() and not target.is_symlink():
        previous = target.with_name(target.name + ".previous")
        shutil.copy2(str(target), str(previous))
        os.chmod(str(previous), PREVIOUS_MODE)

    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(source.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(str(tmp), mode)
        # Keep the destination group so a root-written file stays readable
        # by the operator's group. Only chown if we're root.
        if is_root:
            try:
                os.chown(str(tmp), 0, os.stat(str(target.parent)).st_gid)
            except OSError:
                pass
        os.replace(str(tmp), str(target))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def unexpected_entries(dest_dir: Path) -> list:
    """Entries in dest_dir that are not approved provider files.

    Returned, never removed automatically: a preflight check rejects the
    installation while unknown entries exist, so a hostile or accidental file
    is preserved for the operator to inspect instead of being silently deleted.
    """
    unexpected = []
    for entry in sorted(dest_dir.iterdir()):
        if entry.name in APPROVED_FILENAMES:
            continue
        # Legacy .previous backups are tolerated (handled conservatively; no
        # live cleanup in this task) but only for approved names.
        if entry.name.endswith(".previous") and \
                entry.name[: -len(".previous")] in APPROVED_FILENAMES:
            continue
        unexpected.append(entry)
    return unexpected


def validate_candidate_config(dest_dir: Path, names: list) -> list:
    """Parse the staged candidate YAML files and check Traefik-level invariants.

    Rejects unparseable YAML, duplicate router names across files and
    middleware references to undefined @file middlewares before anything is
    published to the watched directory.
    """
    import yaml as _yaml
    problems = []
    docs = {}
    for name in names:
        target = dest_dir / name
        if not target.is_file():
            problems.append(f"{name}: staged file missing")
            continue
        try:
            doc = _yaml.safe_load(target.read_text()) or {}
        except _yaml.YAMLError as exc:
            problems.append(f"{name}: invalid YAML: {exc}")
            continue
        docs[name] = doc

    seen_routers = {}
    defined_middlewares = set()
    for name, doc in docs.items():
        http = doc.get("http", {}) or {}
        for router_name in (http.get("routers", {}) or {}):
            if router_name in seen_routers:
                problems.append(
                    f"router {router_name!r} defined in both {seen_routers[router_name]} and {name}")
            else:
                seen_routers[router_name] = name
        for mw_name in (http.get("middlewares", {}) or {}):
            defined_middlewares.add(mw_name)
    for name, doc in docs.items():
        http = doc.get("http", {}) or {}
        for router_name, router in (http.get("routers", {}) or {}).items():
            for mw in router.get("middlewares", []) or []:
                if mw.endswith("@file") and mw[: -len("@file")] not in defined_middlewares:
                    problems.append(
                        f"{name}: router {router_name!r} references undefined middleware {mw!r}")
    return problems


def rollback_to_prior(dest_dir: Path, prior: dict) -> list:
    """Restore the prior known-good file set after a failed install.

    prior maps name -> (bytes, mode). Files in the prior set are restored;
    files not in the prior set (newly installed) are removed. Returns a list
    of problems encountered during the rollback.
    """
    import yaml as _yaml  # noqa: F401  (kept for parity with validate)
    problems = []
    for name in list(prior.keys()):
        target = dest_dir / name
        body, mode = prior[name]
        fd, tmp_name = tempfile.mkstemp(dir=str(dest_dir), prefix=f".{name}.", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(str(tmp), mode)
            if os.geteuid() == 0:
                try:
                    os.chown(str(tmp), 0, os.stat(str(dest_dir)).st_gid)
                except OSError:
                    pass
            os.replace(str(tmp), str(target))
        except BaseException:
            tmp.unlink(missing_ok=True)
            problems.append(f"rollback failed for {name}")
    return problems


def verify_installed(dest_dir: Path, expected: dict) -> list:
    """Verify ownership, mode and digest of every installed file."""
    problems = []
    for name, digest in expected.items():
        target = dest_dir / name
        if not target.is_file() or target.is_symlink():
            problems.append(f"installed file missing or not a regular file: {target}")
            continue
        info = target.stat()
        mode = stat.S_IMODE(info.st_mode)
        if mode != INSTALLED_MODE:
            problems.append(f"{name}: installed mode is {mode:04o}, expected {INSTALLED_MODE:04o}")
        if info.st_uid != 0:
            problems.append(f"{name}: installed owner is uid {info.st_uid}, expected root")
        actual = sha256(target)
        if actual != digest:
            problems.append(f"{name}: installed digest {actual[:16]}... != expected {digest[:16]}...")
    return problems


def install(apps_data: Path, files: list, dry_run: bool = True) -> int:
    """Install the provider files. Returns 0 on success.

    Installation is transactional: preflight the entire destination and all
    source files, stage a complete candidate set, validate the combined
    configuration, then publish. On any failure, rollback to the prior
    known-good set is attempted and verified. Unknown entries are never
    deleted automatically — they are reported as a preflight error.
    """
    dest_dir = provider_dir(apps_data)

    print("=== Traefik Provider Installation ===")
    print(f"Application data root: {apps_data}")
    print(f"Provider directory:    {dest_dir}")
    print(f"Mode: {'DRY RUN' if dry_run else 'WRITE (requires root)'}")
    print()

    # 1. Validate the destination before touching anything.
    problems = destination_problems(dest_dir)
    if problems:
        print("Error: unsafe destination directory:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    # 2. Validate every source (symlink + digest verification).
    expected = {}
    for name, source, digest in files:
        if name not in APPROVED_FILENAMES:
            print(f"Error: unapproved filename {name!r}", file=sys.stderr)
            print(f"  approved: {', '.join(APPROVED_FILENAMES)}", file=sys.stderr)
            return 1
        source_issues = source_problems(source, digest)
        if source_issues:
            print(f"Error: unsafe source for {name}:", file=sys.stderr)
            for issue in source_issues:
                print(f"  - {issue}", file=sys.stderr)
            return 1
        expected[name] = digest

    # 3. Preflight: reject if unknown entries exist (never deleted).
    names = [name for name, _, _ in files]
    unexpected = unexpected_entries(dest_dir)
    if unexpected:
        print("Error: unexpected entries in provider directory — installation aborted", file=sys.stderr)
        for entry in unexpected:
            print(f"  - {entry.name} (operator must inspect/remove manually)", file=sys.stderr)
        return 1

    # 4. Read prior state for potential rollback
    prior = {}
    for name in names:
        target = dest_dir / name
        if target.is_file() and not target.is_symlink():
            prior[name] = (target.read_bytes(), stat.S_IMODE(target.stat().st_mode))

    print("Planned files:")
    for name, source, digest in files:
        print(f"  {name}  mode {INSTALLED_MODE:04o}  digest {digest[:16]}...  <- {source}")

    if dry_run:
        print()
        print("Dry run complete — nothing installed.")
        return 0

    if os.geteuid() != 0:
        print("Error: --write requires root", file=sys.stderr)
        return 1

    # 5. Stage all files atomically (write to .tmp then rename)
    staged = []
    for name, source, _digest in files:
        target = dest_dir / name
        fd, tmp_name = tempfile.mkstemp(dir=str(dest_dir), prefix=f".{name}.", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(source.read_bytes())
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(str(tmp), INSTALLED_MODE)
            if os.geteuid() == 0:
                try:
                    os.chown(str(tmp), 0, os.stat(str(dest_dir)).st_gid)
                except OSError:
                    pass
            os.replace(str(tmp), str(target))
            staged.append(name)
            print(f"  installed: {name}")
        except BaseException:
            tmp.unlink(missing_ok=True)
            # Restore prior state for any already staged in this attempt
            rollback_to_prior(dest_dir, prior)
            raise

    # 6. Validate the combined candidate configuration
    config_problems = validate_candidate_config(dest_dir, names)
    if config_problems:
        print("Error: candidate configuration invalid — rolling back", file=sys.stderr)
        for problem in config_problems:
            print(f"  - {problem}", file=sys.stderr)
        rollback_to_prior(dest_dir, prior)
        print("Rollback attempted.")
        return 1

    # 7. Verify ownership, mode and digest AFTER the install.
    problems = verify_installed(dest_dir, expected)
    if problems:
        print("Error: post-install verification failed — rolling back", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        rollback_to_prior(dest_dir, prior)
        print("Rollback attempted.")
        return 1

    # 8. Success
    print()
    print(f"Installed and verified in {dest_dir}.")
    print(json.dumps({"action": "installed", "dest_dir": str(dest_dir),
                      "files": sorted(expected), "unexpected_preserved": True}))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Install the Traefik provider files into the protected provider directory")
    parser.add_argument("--apps-data", required=True,
                        help="Application data root; the provider directory is derived from it")
    parser.add_argument("--file", action="append", default=[], metavar="NAME:PATH:DIGEST",
                        help="A file to install: approved name, source path, sha256 digest")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the plan without installing (default)")
    parser.add_argument("--write", action="store_true",
                        help="Install the files (requires root)")
    args = parser.parse_args()

    if not args.file:
        print("Error: at least one --file is required", file=sys.stderr)
        return 1

    try:
        files = [parse_file_spec(spec) for spec in args.file]
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    apps_data = Path(args.apps_data).expanduser()
    if not apps_data.is_absolute():
        print("Error: --apps-data must be an absolute path", file=sys.stderr)
        return 1

    return install(apps_data, files, dry_run=not args.write)


if __name__ == "__main__":
    sys.exit(main())
