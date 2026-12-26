"""Local safety administration, never a production execution entry point."""
import argparse
import json
import os
import stat

from . import inspect_state, issue_confirmation, recover, review_plan


def main(argv=None):
    parser = argparse.ArgumentParser(description='离线安全计划复核、管道签发与只读恢复；不支持真实发送')
    parser.add_argument('--state-dir', required=True, help='本地私有状态目录')
    sub = parser.add_subparsers(dest='operation', required=True)
    review = sub.add_parser('review', help='复核已登记计划的脱敏摘要')
    review.add_argument('--plan', required=True)
    issue = sub.add_parser('issue', help='人工复核后向私有管道签发 30 分钟单次凭证')
    issue.add_argument('--plan', required=True)
    issue.add_argument('--reviewed-digest', required=True)
    issue.add_argument('--reviewer', required=True, help='人工复核人标签，仅保存摘要')
    issue.add_argument('--credential-fd', required=True, type=int, help='调用方创建的私有管道/socket 写入 FD；禁止标准输出或普通文件')
    recovery = sub.add_parser('recover', help='本地模拟只读查证；绝不重发')
    recovery.add_argument('--batch-id')
    recovery.add_argument('--timeout', default='0', help='总等待秒数，0 单次快照，最大 3600')
    recovery.add_argument('--interval', default='1', help='正数秒；指数退避，上限 30 秒并受总时限约束')
    sub.add_parser('inspect', help='逐项意图、回执和传输计数（脱敏）')
    args = parser.parse_args(argv)
    try:
        if args.operation == 'review':
            result = review_plan(args.plan, args.state_dir)
        elif args.operation == 'issue':
            fd = args.credential_fd
            if fd < 3:
                raise ValueError('credential-fd 必须是非标准流的私有管道')
            mode = os.fstat(fd).st_mode
            if not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
                raise ValueError('凭证只允许经私有管道/socket 传递')
            with os.fdopen(os.dup(fd), 'w', encoding='ascii') as stream:
                result = issue_confirmation(args.plan, args.state_dir,
                    reviewed_digest=args.reviewed_digest, reviewer=args.reviewer,
                    credential_stream=stream)
        elif args.operation == 'recover':
            result = recover(args.state_dir, args.batch_id, timeout=args.timeout, interval=args.interval)
        else:
            result = inspect_state(args.state_dir)
    except (ValueError, OSError):
        # Do not interpolate paths, stdin, tokens or request bodies in diagnostics.
        print(json.dumps({'status': 'failed', 'reason': 'invalid_local_safety_input'}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return {'ok': 0, 'preview': 0, 'blocked': 3, 'pending': 5, 'failed': 6}.get(result['status'], 4)


if __name__ == '__main__':
    raise SystemExit(main())
