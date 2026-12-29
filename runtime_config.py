"""Local runtime paths. Only a trusted development launcher may set overrides.

Managed releases keep their fingerprinted executables and bundled Ops/Seller
sources. A malformed override is an error, never a reason to try another DB.
"""
import os
from pathlib import Path


def managed_root(module=__file__):
    root = Path(module).resolve().parent
    if root.parent.name == 'releases' or (root / 'release.json').exists():
        return root
    return None


def _absolute(value):
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts or any(not c.isprintable() for c in value):
        raise ValueError('Expected an absolute runtime path')
    return path


def _path(key, default):
    if key in os.environ and not managed_root():
        return _absolute(os.environ[key])
    return default


def mcp_root():
    return Path.home() / 'work/ozon-mcp'


def mcp_bin():
    return _path('OZON_MCP_BIN', mcp_root() / '.venv/bin/ozon-mcp')


def managed_data_bin():
    return Path.home() / 'work/ozon-runtime/data/bin/ozondata'


def data_bin(candidate=False):
    if candidate:
        return _path('OZON_DATA_CANDIDATE_BIN', Path.home() / 'Data/ozon-replay/cli-candidate/bin/ozondata')
    return _path('OZON_DATA_BIN', managed_data_bin())


def data_home(candidate=False):
    if candidate:
        return _path('OZON_DATA_CANDIDATE_DB', data_bin(True).parent.parent)
    return _path('OZON_DATA_DB', Path.home() / 'Data/Ozon/databases/ozondata')


def sku_table(module):
    root = managed_root(module)
    if root:
        return root / 'deps/ops/operations/sku.md'
    return _path('OZON_SKU_TABLE', Path.home() / 'Workspace/OzonOps/operations/sku.md')


def ops_paths():
    root = managed_root()
    engine = (root / 'deps/ops/engine.py' if root else
              _path('OZON_OPS_ENGINE', Path.home() / 'Workspace/OzonOps/engine.py'))
    return engine, _path('OZON_OPS_DB', Path.home() / '.local/share/OzonOps/tasks.sqlite3')


def seller_python():
    return Path.home() / '.ozon-seller/venv/bin/python'


def seller_root():
    root = managed_root()
    return root / 'deps/seller' if root else Path.home() / '.agents/skills/ozon-seller'


def seller_path():
    if managed_root():
        return '/usr/bin:/bin'
    paths = os.environ.get('OZON_SELLER_PATH', '/usr/bin:/bin').split(os.pathsep)
    return os.pathsep.join(str(_absolute(p)) for p in paths)
