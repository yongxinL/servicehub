#!/usr/bin/env python3
"""
Mock netfilter backend — in-memory iptables/ipset model for offline tests.

This is the mockable execution backend for the outbound executor. It is
invoked through PATH substitution (see scripts/apply-outbound-rules.sh), so the
executor runs its real command sequence against this model instead of the
kernel. No kernel call is ever made.

Symlinked as `iptables`, `iptables-save` and `ipset`; the tool is chosen from
argv[0].

State lives in $EGRESS_MOCK_STATE (a JSON file) so consecutive invocations
share one ruleset. Every invocation is appended to $EGRESS_MOCK_LOG when set.

Failure injection: $EGRESS_MOCK_FAIL holds comma-separated "op:argument"
entries (for example "swap:sh_blocked_tmp,create:SH_EGR_C2"). The matching
operation exits non-zero instead of succeeding.
"""

import json
import os
import shlex
import sys


def state_path() -> str:
    # Mock state MUST be explicitly provided per test (EGRESS_MOCK_STATE).
    # No default to /tmp/ to prevent cross-test and production leakage.
    state = os.environ.get("EGRESS_MOCK_STATE")
    if not state:
        raise RuntimeError(
            "EGRESS_MOCK_STATE not set. Mock backend requires an explicit, "
            "isolated state file per test (e.g., via mktemp)."
        )
    return state


def load() -> dict:
    path = state_path()
    if not os.path.exists(path):
        return {"chains": {"DOCKER-USER": []}, "ipsets": {}}
    with open(path) as handle:
        return json.load(handle)


def save(state: dict) -> None:
    path = state_path()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w") as handle:
        json.dump(state, handle, indent=1, sort_keys=True)


def log(line: str) -> None:
    target = os.environ.get("EGRESS_MOCK_LOG")
    if target:
        with open(target, "a") as handle:
            handle.write(line + "\n")


def should_fail(op: str, argument: str = "") -> bool:
    for entry in os.environ.get("EGRESS_MOCK_FAIL", "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        name, _, value = entry.partition(":")
        if name == op and (not value or value == argument):
            return True
    return False


def die(message: str) -> None:
    sys.stderr.write(message + "\n")
    sys.exit(1)


def quote(argument: str) -> str:
    """Shell-safe rendering that shlex.split() reads back unchanged."""
    return shlex.quote(argument)


def render_rule(chain: str, rule: list) -> str:
    return "-A " + chain + " " + " ".join(quote(part) for part in rule)


# ---------------------------------------------------------------------------
# iptables
# ---------------------------------------------------------------------------

def do_iptables(argv: list) -> int:
    arguments = list(argv)
    # Drop an explicit table selection; the model has a single table.
    if arguments[:1] == ["-t"]:
        arguments = arguments[2:]

    if not arguments:
        die("iptables: no operation")
    operation = arguments[0]
    rest = arguments[1:]
    state = load()

    if operation == "-S":
        chains = [rest[0]] if rest else sorted(state["chains"])
        for chain in chains:
            if chain not in state["chains"]:
                if rest:
                    die(f"iptables: No chain/target/match by that name.")
                continue
            print(f"-N {chain}")
            for rule in state["chains"][chain]:
                print(render_rule(chain, rule))
        return 0

    if operation == "-N":
        chain = rest[0]
        if should_fail("create", chain):
            die(f"iptables: mock failure creating chain {chain}")
        if chain in state["chains"]:
            die(f"iptables: Chain already exists: {chain}")
        state["chains"][chain] = []
        save(state)
        return 0

    if operation == "-X":
        chain = rest[0]
        if should_fail("destroy-chain", chain):
            die(f"iptables: mock failure destroying chain {chain}")
        if chain not in state["chains"]:
            die(f"iptables: No chain/target/match by that name.")
        if state["chains"][chain]:
            die(f"iptables: Directory not empty: {chain}")
        for other, rules in state["chains"].items():
            if any(rule and rule[-1] == chain for rule in rules):
                die(f"iptables: Directory not empty: {chain}")
        del state["chains"][chain]
        save(state)
        return 0

    if operation == "-F":
        chain = rest[0]
        if chain not in state["chains"]:
            die(f"iptables: No chain/target/match by that name.")
        state["chains"][chain] = []
        save(state)
        return 0

    if operation in ("-A", "-I"):
        chain = rest[0]
        if chain not in state["chains"]:
            die(f"iptables: No chain/target/match by that name.")
        rule = rest[1:]
        if operation == "-A":
            state["chains"][chain].append(rule)
        else:
            position = int(rule[0])
            state["chains"][chain].insert(position - 1, rule[1:])
        save(state)
        return 0

    if operation in ("-D", "-R"):
        chain = rest[0]
        if chain not in state["chains"]:
            die(f"iptables: No chain/target/match by that name.")
        position = int(rest[1])
        if position < 1 or position > len(state["chains"][chain]):
            die("iptables: Index of deletion too big.")
        if operation == "-D":
            state["chains"][chain].pop(position - 1)
        else:
            state["chains"][chain][position - 1] = rest[2:]
        save(state)
        return 0

    if operation == "-C":
        chain = rest[0]
        if chain not in state["chains"]:
            return 1
        wanted = rest[1:]
        for rule in state["chains"][chain]:
            if rule == wanted:
                return 0
        return 1

    if operation in ("-nvL", "-L", "-nL"):
        chain = rest[0]
        if chain not in state["chains"]:
            die(f"iptables: No chain/target/match by that name.")
        print(f"Chain {chain} (1 references)")
        print("num  target     prot opt source               destination")
        for index, rule in enumerate(state["chains"][chain], start=1):
            target = rule[-1] if rule else ""
            source = ""
            if "-s" in rule:
                source = rule[rule.index("-s") + 1]
            print(f"{index:<4} {target:<11} all  --  {source:<20} 0.0.0.0/0")
        return 0

    die(f"iptables: unsupported mock operation {operation}")
    return 1


def do_iptables_save(argv: list) -> int:
    state = load()
    for chain in sorted(state["chains"]):
        print(f"-N {chain}")
        for rule in state["chains"][chain]:
            print(render_rule(chain, rule))
    print("COMMIT")
    return 0


# ---------------------------------------------------------------------------
# ipset
# ---------------------------------------------------------------------------

def do_ipset(argv: list) -> int:
    if not argv:
        die("ipset: no operation")
    operation = argv[0]
    rest = argv[1:]
    state = load()

    if operation == "create":
        name = rest[0]
        if should_fail("set-create", name):
            die(f"ipset: mock failure creating set {name}")
        if name not in state["ipsets"]:
            state["ipsets"][name] = []
        save(state)
        return 0

    if operation == "add":
        name, entry = rest[0], rest[1]
        if should_fail("set-add", name):
            die(f"ipset: mock failure adding to set {name}")
        if name not in state["ipsets"]:
            die(f"ipset: The set with the given name does not exist")
        if entry not in state["ipsets"][name]:
            state["ipsets"][name].append(entry)
        save(state)
        return 0

    if operation == "flush":
        name = rest[0]
        if name not in state["ipsets"]:
            die(f"ipset: The set with the given name does not exist")
        state["ipsets"][name] = []
        save(state)
        return 0

    if operation == "list":
        name = rest[0]
        if name not in state["ipsets"]:
            die(f"ipset: The set with the given name does not exist")
        members = state["ipsets"][name]
        print(f"Name: {name}")
        print("Type: hash:net")
        print(f"Number of entries: {len(members)}")
        print("Members:")
        for member in members:
            print(member)
        return 0

    if operation == "swap":
        first, second = rest[0], rest[1]
        if should_fail("swap", first):
            die(f"ipset: mock failure swapping {first} and {second}")
        if first not in state["ipsets"] or second not in state["ipsets"]:
            die(f"ipset: The set with the given name does not exist")
        state["ipsets"][first], state["ipsets"][second] = (
            state["ipsets"][second], state["ipsets"][first])
        save(state)
        return 0

    if operation == "destroy":
        name = rest[0]
        if should_fail("set-destroy", name):
            die(f"ipset: mock failure destroying set {name}")
        if name not in state["ipsets"]:
            die(f"ipset: The set with the given name does not exist")
        del state["ipsets"][name]
        save(state)
        return 0

    if operation == "save":
        name = rest[0]
        for member in state["ipsets"].get(name, []):
            print(f"add {name} {member}")
        return 0

    die(f"ipset: unsupported mock operation {operation}")
    return 1


def main() -> int:
    # The tool is taken from EGRESS_MOCK_TOOL when the mock is invoked through
    # Python (the executor calls it with an explicit argv[0]); otherwise the
    # basename of argv[0] decides (symlinked as iptables/ipset).
    tool = os.environ.get("EGRESS_MOCK_TOOL") or os.path.basename(sys.argv[0])
    argv = sys.argv[1:]
    log(f"{tool} {' '.join(argv)}")
    if tool.startswith("iptables-save"):
        return do_iptables_save(argv)
    if tool.startswith("iptables"):
        return do_iptables(argv)
    if tool.startswith("ipset"):
        return do_ipset(argv)
    sys.stderr.write(f"mock-netfilter: unknown tool {tool}\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
