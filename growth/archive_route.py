"""Explicit, local-only archive routing; no arbitrary module names or URLs."""
import importlib
from pathlib import Path
import stat

KINDS = {'wordstat': 'market_archive', 'seerfar': 'market_archive',
         'wts': 'market_archive', 'cockpit': 'daily_archive',
         'workbook': 'workbook_archive', 'ozon-market': 'search_archive'}
COMMAND_KINDS = {'market search': {'wordstat', 'seerfar', 'wts', 'ozon-market'},
                 'market product': {'wordstat', 'seerfar', 'wts'},
                 'ops daily': {'cockpit', 'workbook'},
                 'ops weekly': {'cockpit', 'workbook'}}
KEYS = ('archive_kind', 'archive_store', 'observed_at')


def adapt(command, merged, data):
    """Return None for ordinary snapshots, otherwise the adapter data dictionary.

    Validate before importing. The selected package owns reading and sanitizing
    archive content; growth never interprets paths or URLs inside that content.
    """
    if not any(key in merged for key in KEYS):
        return None
    kind = merged.get('archive_kind')
    if not isinstance(kind, str) or kind not in COMMAND_KINDS.get(command, set()):
        raise ValueError('archive-kind 与命令不匹配；仅支持 market search/product 和 ops daily/weekly')
    if any(key in merged for key in ('fixture', 'input', 'live', 'collect')) or data:
        raise ValueError('归档禁止与 fixture/input/live/collect 或其他数据混合')
    if kind == 'ozon-market' and merged.get('source') != 'ozon-market':
        raise ValueError('archive-kind ozon-market 必须搭配 source ozon-market')
    snapshot = merged.get('snapshot')
    if not isinstance(snapshot, str) or not snapshot.strip():
        raise ValueError('archive-kind 必须搭配 snapshot JSON 路径')
    for key in ('archive_store', 'observed_at'):
        if key in merged and (not isinstance(merged[key], str) or not merged[key].strip()):
            raise ValueError(key + ': 必须是非空单值字符串')
    if 'observed_at' in merged:
        from .implementation import _stamp
        _stamp(merged['observed_at'])
    path = Path(snapshot)
    try:
        # Reject symlinked ancestors as well as a symlinked final component.
        if any(part.is_symlink() for part in (path, *path.parents)):
            raise ValueError('snapshot 禁止符号链接')
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 20_000_000:
            raise ValueError('snapshot 必须为至多20MB的普通本地JSON文件')
    except OSError:
        raise ValueError('snapshot 不可读取') from None
    try:
        module = importlib.import_module(KINDS[kind])
    except ImportError:
        raise ValueError('归档适配包不可用') from None
    # Pass a fresh flat dictionary; do not mutate the CLI's original options.
    local = module.adapt(command, dict(merged))
    if not isinstance(local, dict):
        raise ValueError('归档适配结果必须是标准 growth data 对象')
    return local
