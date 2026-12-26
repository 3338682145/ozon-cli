"""逐命令 JSONL 输出；退出 1 表示至少一个离线验收缺口。"""
from . import run

if __name__ == '__main__':
    raise SystemExit(run())
