#!/usr/bin/env python3
"""
Test-only adapter for the outbound executor.

Provides fixture Docker state for isolated namespace tests.
This module MUST NOT be imported by production code, setup.sh, or any
systemd unit. Only validate-outbound-netns.sh and test-security-policy.py
may import it.

The production outbound-executor.py ALWAYS calls the real Docker CLI through
security-policy.py. This adapter injects a fixture-backed controller object
into the executor's apply path. That injection point is a Python function
argument — it is NOT reachable from the installed production entry point and
NOT reachable through any environment variable, marker file, namespace name
or command-line argument.
"""

import importlib.util
import sys
from pathlib import Path
from typing import Dict, List

EXECUTOR_PATH = Path(__file__).parent / "outbound-executor.py"


def load_executor_module():
    """Import scripts/outbound-executor.py as a module."""
    spec = importlib.util.spec_from_file_location("outbound_executor", EXECUTOR_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture_controller(ee, services: Dict[str, List[str]],
                       ips: Dict[str, List[str]] = None,
                       ipv6_result: str = "PASS",
                       ipv6_evidence: List[str] = None):
    """Build a controller module whose Docker inspection returns fixtures.

    The controller is the real security-policy.py module with ONLY its three
    Docker-inspection functions replaced. Policy loading, plan generation and
    the SHA-256 canonicalization stay real, so checksum verification in the
    executor is not weakened.
    """
    controller = ee.load_controller()
    ips = ips or {}

    controller.get_running_containers = lambda: dict(services)
    controller.get_container_ips = lambda cid: list(ips.get(cid, []))
    controller.docker_ipv6_status = lambda running=None: {
        "result": ipv6_result,
        "evidence": list(ipv6_evidence or ["isolated namespace fixture"]),
    }
    return controller


def run_apply(plan_path: str, services: Dict[str, List[str]],
              ips: Dict[str, List[str]] = None,
              ipv6_result: str = "PASS",
              argv_extra: List[str] = None):
    """Run the executor's apply path with fixture Docker state.

    Returns the executor module's exit code. Used by the isolated namespace
    harness; the production CLI never calls this.
    """
    # Set required environment for the executor module
    import os
    os.environ["EGRESS_BACKEND"] = "live"
    os.environ["GATED_APPLY"] = "1"

    ee = load_executor_module()
    controller = fixture_controller(ee, services, ips, ipv6_result)

    class Args:
        pass

    args = Args()
    args.plan_file = plan_path
    for extra in (argv_extra or []):
        if "=" in extra:
            key, value = extra.split("=", 1)
            setattr(args, key, value)

    return ee.cmd_apply(args, controller=controller)


def main() -> int:
    print("outbound-test-adapter.py is a test-only module.")
    print("Import it from an isolated test harness, not from production code:")
    print("  from outbound_test_adapter import run_apply")
    print("  run_apply(plan_path, {'svc': ['deadbeef1234']}, {'deadbeef1234': ['172.31.0.7']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
