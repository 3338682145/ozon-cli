import json
import subprocess
import sys

from .pilot import rehearsal


def main():
    try:
        with rehearsal() as job:
            print(json.dumps([job.run(), job.run()], indent=2))
    except (OSError, ValueError, subprocess.SubprocessError):
        print('Offline rehearsal failed. Check OZON_DATA_BIN and the importer contract.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
