"""独立离线审计入口；不调用 core、安全层、网络或业务适配器。"""
import argparse
import json
from pathlib import Path
import sys

from . import audit, write_reports


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='校验冻结的 347 条人工复核与 149 命令探针，生成保守的替代审计。',
        epilog='仅消费本地 evidence；不执行探针。样本不证明整脚本等价或生产通过。')
    parser.add_argument('--out', required=True, type=Path,
                        help='本地报告输出目录，不得位于 evidence 或本包内')
    parser.add_argument('--project-root', type=Path, default=Path(__file__).resolve().parent.parent,
                        help='含 evidence/ 的项目根，默认本包父目录')
    args = parser.parse_args(argv)
    try:
        reports = audit(args.project_root)
        write_reports(reports, args.out, project_root=args.project_root)
    except (OSError, ValueError) as exc:
        print(json.dumps({'status': 'failed', 'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({'status': 'partial', 'out': str(args.out.resolve()),
                      'reviewed_files': reports['summary.json']['reviewed_files'],
                      'pending_records': reports['summary.json']['pending_records'],
                      'commands': reports['summary.json']['commands'],
                      'production': '未验证',
                      'files': ['reviewed347.csv', 'all.csv', 'summary.json']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
