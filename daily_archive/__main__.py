"""Local adapter demonstration, not a production CLI replacement."""
import argparse
import json
from . import adapt


def main():
    parser = argparse.ArgumentParser(description='cockpit 本地适配示例；不联网')
    parser.add_argument('--command', choices=('ops daily', 'ops weekly'), default='ops daily')
    for name in ('snapshot', 'store', 'archive-store', 'from', 'to'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--tz', default='UTC')
    for name in ('as-of', 'observed-at', 'sku'):
        parser.add_argument('--' + name)
    args = vars(parser.parse_args())
    command = args.pop('command')
    args['archive_kind'] = 'cockpit'
    try:
        data = adapt(command, args)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
