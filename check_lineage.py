"""Development-only checks for the reviewed lineage, without importing readers."""
import argparse
import ast
from pathlib import Path
import re

import contracts
import lineage


# These files define the transport, baseline or synthetic upstream, not readers.
_INFRA = {"contracts.py", "check_lineage.py", "offline_pilot/synthetic.py"}


def script_gaps(root, index):
    gaps = []
    for source in root.rglob("*.py"):
        rel = source.relative_to(root)
        if (any(p.startswith(".") or p in {"dist", "build", "tests", "venv"} for p in rel.parts)
                or source.name.startswith("test_") or rel.as_posix() in _INFRA):
            continue
        tree = ast.parse(source.read_text(encoding="utf8"))
        if rel.as_posix() == "gateway.py":
            # Route and authorization tables alone are not field consumers.
            # Method-specific validation and conversion inside Gateway are.
            tree = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Gateway")
        used = {node.value for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
                and node.value in index}
        for op in sorted(used):
            if not any(c["script"] == rel.as_posix() for c in index[op]["consumers"]):
                gaps.append(f"{op} missing reader {rel}")
    for op, row in index.items():
        for script in {c["script"] for c in row["consumers"]}:
            if not (root / script).is_file():
                gaps.append(f"{op} missing script {script}")
    return sorted(gaps)


def check_workflow(path, index):
    """Compare to a supplied API-MAPPING.md without requiring a sibling checkout."""
    found = {}
    for line in path.read_text(encoding="utf8").splitlines():
        match = re.match(r"^\| (\d{2}) \| `([A-Z]+) ([^\x60]+)`([^|]+)\| `(\w+)`", line)
        if not match:
            continue
        number, method, route, labels, op = match.groups()
        if op not in index or op in found:
            raise ValueError("Unexpected Workflow operation")
        row = index[op]
        expected = row["path"] + ("/json" if op == "GetCampaignDailyStats" else "")
        if (method != contracts.METHODS[op][1] or expected != route
                or row["workflow_api_id"] != number
                or set(row["workflows"]) != set(re.findall(r"WF\d{2}", labels))):
            raise ValueError(f"Workflow mismatch for {op}")
        found[op] = number
    if set(found) != {op for op, row in index.items() if row["workflow_api_id"]}:
        raise ValueError("Workflow coverage mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workflow", type=Path, metavar="API-MAPPING.md")
    args = parser.parse_args()
    try:
        index = lineage.load()
        gaps = script_gaps(Path(__file__).resolve().parent, index)
        if gaps:
            print(*gaps, sep="\n")
            return 1
        if args.workflow:
            check_workflow(args.workflow, index)
    except (ValueError, StopIteration, KeyError, TypeError, AttributeError, OSError, SyntaxError, RecursionError):
        print("Invalid lineage, source or Workflow mapping.")
        return 1
    print(f"{len(index)} contracts, {sum(bool(r['workflows']) for r in index.values())} Workflow mappings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
