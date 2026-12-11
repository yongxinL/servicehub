#!/usr/bin/env python3
"""
Install the privileged outbound executor into a root-owned runtime path.

The source scripts live in a user-writable Git checkout. Running a privileged
service from that path lets the checkout owner change the code that runs as
root. This installer copies the reviewed closure into a root-owned directory
that the invoking user cannot write to, so the scheduled privileged unit
executes reviewed code only.

Installed layout (one consistent absolute path):

    /usr/local/lib/servicehub/
      scripts/outbound-executor.py     0755 root:root
      scripts/security-policy.py       0644 root:root

The relative layout matters: outbound-executor.py resolves its controller
(security-policy.py) as <parent-of-script-dir>/scripts/security-policy.py via
importlib, so the two files must keep the same parent directory.

Module closure (reviewed, minimal):

    scripts/outbound-executor.py   the privileged engine
    scripts/security-policy.py     the controller it imports

Deliberately NOT installed: mock-netfilter.py, outbound-test-adapter.py and
every other test fixture. A privileged runtime must not contain a mock
firewall.

Usage:
    python3 scripts/install-outbound-executor.py --dry-run
    python3 scripts/install-outbound-executor.py --write       # requires root
    python3 scripts/install-outbound-executor.py --uninstall   # requires root

--write and --uninstall are the only mutating modes; the default is a
read-only preview that prints the exact planned file operations.
"""

import argparse
import hashlib
import importlib.util
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
SCRIPTS = REPO_ROOT / "scripts"

DEFAULT_INSTALL_DIR = Path("/usr/local/lib/servicehub")

# The reviewed module closure. Each entry is (source, install mode).
# The executor is executable; the controller is imported, not executed.
CLOSURE = (
    ("outbound-executor.py", 0o755),
    ("security-policy.py", 0o644),
)

# Files that must never appear in the privileged runtime path.
FORBIDDEN_IN_RUNTIME = (
    "mock-netfilter.py",
    "outbound-test-adapter.py",
    "test-security-policy.py",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def source_closure() -> list:
    """The reviewed (source path, mode) pairs, verified to exist."""
    entries = []
    for name, mode in CLOSURE:
        source = SCRIPTS / name
        if not source.is_file():
            raise FileNotFoundError(f"required module missing: {source}")
        entries.append((source, mode))
    return entries


def import_isolation_check(install_dir: Path) -> list:
    """
    Verify the installed code cannot import from an untrusted location.

    The installed package directory must be root-owned and not writable by
    any unprivileged user. Root's own write permission is NOT a defect: the
    privileged runtime is expected to be maintained by root. A directory
    that is group- or other-writable, or owned by a non-root uid, is a
    defect. Python must not be able to pull modules from the checkout, the
    working directory or PYTHONPATH. python3 -I (isolated mode) removes the
    script directory, the user site directory and PYTHONPATH from sys.path;
    the importlib-based controller load uses an absolute path, so isolation
    does not break it.
    """
    problems = []
    install_dir = install_dir.resolve()

    def writable_by_unprivileged(path: Path) -> bool:
        """True when a user other than root could write to this directory."""
        info = path.stat()
        mode = stat.S_IMODE(info.st_mode)
        if info.st_uid != 0:
            return True
        # Group-write with a non-root group, or other-write, is unsafe.
        group_danger = (mode & 0o020) and info.st_gid != 0
        other_danger = mode & 0o002
        return bool(group_danger or other_danger)

    if not install_dir.is_dir():
        problems.append(f"install directory is missing: {install_dir}")
        return problems
    if writable_by_unprivileged(install_dir):
        problems.append(
            f"install directory is writable by an unprivileged user: {install_dir}")
    scripts_dir = install_dir / "scripts"
    if scripts_dir.exists():
        if writable_by_unprivileged(scripts_dir):
            problems.append(
                f"install scripts directory is writable by an unprivileged user: {scripts_dir}")
    return problems


def verify_no_untrusted_imports(install_dir: Path) -> list:
    """
    Static check: the installed code must not import from the checkout.

    Greps the installed sources for absolute references back to the
    user-writable repository. The controller is loaded by relative path
    (parent-of-scripts/scripts), which resolves inside the install dir.
    """
    problems = []
    scripts_dir = install_dir / "scripts"
    for name, _mode in CLOSURE:
        path = scripts_dir / name
        if not path.exists():
            problems.append(f"installed module missing: {path}")
            continue
        text = path.read_text()
        if str(REPO_ROOT) in text:
            problems.append(f"{name} references the user-writable checkout: {REPO_ROOT}")
    return problems


def install(dry_run: bool = True, install_dir: Path = DEFAULT_INSTALL_DIR) -> int:
    entries = source_closure()
    scripts_dir = install_dir / "scripts"

    print("=== Outbound Executor Installation (Protected Runtime) ===")
    print(f"Install directory: {install_dir}")
    print(f"Mode: {'DRY RUN' if dry_run else 'WRITE (requires root)'}")
    print()
    print("Planned files:")
    for source, mode in entries:
        print(f"  {source.name}  mode {mode:04o}  sha256 {sha256(source)[:16]}...")
    print()
    print("Excluded from the privileged runtime:")
    for name in FORBIDDEN_IN_RUNTIME:
        print(f"  {name}")

    if dry_run:
        print()
        print("Dry run complete — nothing installed.")
        return 0

    if os.geteuid() != 0:
        print("Error: --write requires root", file=sys.stderr)
        return 1

    # Root-owned directories, not writable by the invoking user.
    install_dir.mkdir(parents=True, exist_ok=True)
    scripts_dir.mkdir(parents=True, exist_ok=True)
    os.chown(str(install_dir), 0, 0)
    os.chown(str(scripts_dir), 0, 0)
    os.chmod(str(install_dir), 0o755)
    os.chmod(str(scripts_dir), 0o755)

    # Atomic install with a protected previous version for rollback.
    rolled_back = []
    for source, mode in entries:
        target = scripts_dir / source.name
        if target.exists():
            backup = target.with_suffix(target.suffix + ".previous")
            shutil.copy2(str(target), str(backup))
            os.chown(str(backup), 0, 0)
            os.chmod(str(backup), 0o600)
            rolled_back.append((target, backup))
            print(f"  backup: {backup}")
        fd, tmp_name = tempfile.mkstemp(dir=str(scripts_dir), prefix=f".{source.name}.", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(source.read_bytes())
                handle.flush()
                os.fsync(handle.fileno())
            os.chown(str(tmp), 0, 0)
            os.chmod(str(tmp), mode)
            os.replace(str(tmp), str(target))
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        print(f"  installed: {target}")

    problems = import_isolation_check(install_dir) + verify_no_untrusted_imports(install_dir)
    if problems:
        print()
        print("Error: post-install isolation check failed:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        # Roll back any installed files
        print("Rolling back installed files...")
        for target, backup in rolled_back:
            if backup.exists():
                os.replace(str(backup), str(target))
                print(f"  restored: {target}")
            else:
                if target.exists():
                    target.unlink()
                    print(f"  removed failed install: {target}")
        return 1

    print()
    print(f"Installed to {scripts_dir}. Not enabled or started.")
    return 0


def uninstall(install_dir: Path = DEFAULT_INSTALL_DIR) -> int:
    scripts_dir = install_dir / "scripts"
    if os.geteuid() != 0:
        print("Error: --uninstall requires root", file=sys.stderr)
        return 1
    removed = []
    for name, _mode in CLOSURE:
        target = scripts_dir / name
        if target.exists():
            target.unlink()
            removed.append(str(target))
    print("Removed:")
    for path in removed:
        print(f"  {path}")
    if not removed:
        print("  (nothing installed)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Install the privileged outbound executor into a root-owned path")
    parser.add_argument("--install-dir", default=str(DEFAULT_INSTALL_DIR),
                        help=f"Install directory (default: {DEFAULT_INSTALL_DIR})")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the plan without installing (default)")
    parser.add_argument("--write", action="store_true",
                        help="Install into the protected path (requires root)")
    parser.add_argument("--uninstall", action="store_true",
                        help="Remove the installed executor (requires root)")
    args = parser.parse_args()

    install_dir = Path(args.install_dir)
    if args.uninstall:
        return uninstall(install_dir)
    if args.write:
        return install(dry_run=False, install_dir=install_dir)
    return install(dry_run=True, install_dir=install_dir)


if __name__ == "__main__":
    sys.exit(main())
