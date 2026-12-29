"""Read-only OzonOps inspect integration; no task decisions or mutations."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timezone

COMMANDS = {
    "ops tasks": "--store STORE [--sku SKU] [--as-of RFC3339]",
    "ops health": "",
}
FIELDS = (
    "id", "part", "sku", "store", "category", "stage", "status", "due",
    "nextCheck", "overdue", "purpose", "timing", "owner", "suspended",
)
TIMEOUT = 15
MAX_BYTES = 2 * 1024 * 1024
MAX_TASKS = 10000
# Never forward caller credentials, Python hooks, HOME, or executable overrides.
CHILD_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}


class UsageError(ValueError):
    pass


def _paths():
    home = Path.home()
    root = Path(__file__).resolve().parent
    installed = root.parent.name == "releases" or (root / "release.json").exists()
    engine = root / "deps/ops/engine.py" if installed else home / "Workspace/OzonOps/engine.py"
    return engine, home / ".local/share/OzonOps/tasks.sqlite3"


def _options(command, argv):
    if command not in COMMANDS:
        raise UsageError("Unknown ops command.")
    allowed = {"--store", "--sku", "--as-of"} if command == "ops tasks" else set()
    options = {}
    if len(argv) > 6:
        raise UsageError("Invalid ops arguments.")
    index = 0
    while index < len(argv):
        flag, sep, value = argv[index].partition("=")
        if flag not in allowed or flag in options:
            raise UsageError("Unknown or repeated ops option.")
        if not sep:
            index += 1
            if index >= len(argv):
                raise UsageError("Missing ops option value.")
            value = argv[index]
        if (not value or len(value) > 256 or value.startswith("--")
                or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)):
            raise UsageError("Invalid ops option value.")
        options[flag] = value
        index += 1
    if command == "ops tasks":
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", options.get("--store", "")):
            raise UsageError("An explicit normalized --store is required.")
        at = options.get("--as-of")
        if at is None:
            at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", at):
            raise UsageError("--as-of must be timezone-aware RFC3339.")
        try:
            moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
            offset = at[-6:]
            if offset[0] in "+-" and (int(offset[1:3]) > 23 or int(offset[4:6]) > 59):
                raise ValueError
            if moment.utcoffset() is None:
                raise ValueError
        except ValueError:
            raise UsageError("--as-of must be timezone-aware RFC3339.") from None
        options["--as-of"] = at
    return options


def _dump(data, stdout):
    stdout.write(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("Non-finite JSON value")


def _inspect(engine, db, at):
    # inspect is the sole allowed verb; the engine opens SQLite with mode=ro.
    completed = subprocess.run(
        [sys.executable, "-IB", str(engine), "--db", str(db), "--mode", "live",
         "--at", at, "inspect"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=dict(CHILD_ENV), cwd=str(engine.parent), timeout=TIMEOUT, check=False,
        shell=False,
    )
    if (completed.returncode != 0 or not isinstance(completed.stdout, bytes)
            or len(completed.stdout) > MAX_BYTES or len(completed.stderr) > MAX_BYTES):
        raise ValueError("Inspect failed")
    data = json.loads(completed.stdout.decode("utf-8"), object_pairs_hook=_pairs,
                      parse_constant=_invalid_constant)
    if (not isinstance(data, dict) or not isinstance(data.get("tasks"), list)
            or len(data["tasks"]) > MAX_TASKS
            or any(not isinstance(row, dict) for row in data["tasks"])):
        raise ValueError("Invalid inspect response")
    return data["tasks"]


def _scalar(value):
    # Never expose nested events, audit records, triggers or arbitrary objects,
    # even if they are hidden under a permitted field name.
    return (value is None or isinstance(value, (str, bool, int))
            or (isinstance(value, float) and math.isfinite(value)))


def run(command, argv, stdin, stdout, stderr, environ):
    """Return 0 for a completed read (including no matches), 1 failure, 2 usage."""
    try:
        options = _options(command, argv)
    except UsageError as exc:
        stderr.write(str(exc) + "\n")
        return 2
    try:
        engine, db = _paths()
        if command == "ops health":
            # Stat only: no engine execution, SQLite connection, or file reads.
            availability = {"python": Path(sys.executable).is_file(),
                            "engine": engine.is_file(), "database": db.is_file()}
            available = all(availability.values())
            _dump({"command": command, "status": "available" if available else "unavailable",
                   "availability": availability, "databaseOpened": False}, stdout)
            if not available:
                stderr.write("OzonOps is unavailable; no database was opened.\n")
            return 0 if available else 1
        rows = _inspect(engine, db, options["--as-of"])
        store, sku = options["--store"], options.get("--sku")
        tasks = []
        for row in rows:
            # No substring matching, store inference, SKU coercion or fallback.
            if row.get("store") != store or (sku is not None and row.get("sku") != sku):
                continue
            tasks.append({key: row[key] for key in FIELDS if key in row and _scalar(row[key])})
        _dump({"command": command, "source": "OzonOps inspect", "mode": "read-only",
               "store": store, "sku": sku, "asOf": options["--as-of"],
               "status": "ok" if tasks else "no_data", "tasks": tasks,
               "complete": True}, stdout)
        return 0
    except (OSError, ValueError, TypeError, RecursionError, subprocess.SubprocessError):
        _dump({"command": command, "status": "unavailable", "complete": False,
               "tasks": []}, stdout)
        stderr.write("OzonOps read failed; no complete task result is available.\n")
        return 1
