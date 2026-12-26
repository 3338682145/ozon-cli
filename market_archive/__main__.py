"""Local normalization demo; does not invoke business CLI or network."""
import argparse
import json
from . import adapt


def main():
    parser = argparse.ArgumentParser(description='只读第三方市场JSON归档标准化；不联网')
    parser.add_argument('--archive-kind', required=True, choices=('wordstat', 'seerfar', 'wts'))
    parser.add_argument('--source', required=True, choices=('wordstat', 'seerfar', 'wts'))
    parser.add_argument('--snapshot', required=True)
    parser.add_argument('--store', required=True)
    parser.add_argument('--archive-store')
    parser.add_argument('--query')
    parser.add_argument('--target-sku')
    parser.add_argument('--region')
    parser.add_argument('--observed-at')
    parser.add_argument('--as-of')
    options = vars(parser.parse_args())
    command = 'market product' if options['archive_kind'] == 'wts' else 'market search'
    try:
        data = adapt(command, options)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
