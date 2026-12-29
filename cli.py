"""Ozon CLI entry point (Python 3.11+, standard library)."""
from __future__ import annotations

import os
import sys

from cli_args import MAX_BYTES, UsageError, machine_args
from cli_dispatch import dispatch


def main(argv=None, *, stdin=None, stdout=None, stderr=None, environ=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    environ = os.environ if environ is None else environ
    try:
        if len(argv) > 20_100 or sum(len(arg) for arg in argv) > MAX_BYTES:
            raise UsageError("Arguments exceed resource limits.")
        try:
            machine_argv = machine_args(argv)
        except UsageError:
            # The adapter rejects this sentinel before invoking main, keeping
            # malformed machine controls inside the structured usage contract.
            machine_argv = ["--machine"]
        if machine_argv is not None:
            import machine
            code = machine.run(main, machine_argv, stdin, stdout, stderr, environ)
            if type(code) is not int:
                raise RuntimeError("Invalid machine exit code")
            return code
        return dispatch(argv, stdin, stdout, stderr, environ)
    except UsageError as exc:
        stderr.write(str(exc) + "\n")
        return 2
    except ValueError:
        stderr.write("Invalid request parameters; no complete result is available.\n")
        return 2
    except (BrokenPipeError, KeyboardInterrupt):
        return 1
    except Exception:
        stderr.write("Request failed safely; no complete result is available.\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
