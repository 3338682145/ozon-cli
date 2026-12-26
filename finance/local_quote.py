"""Explicit opt-in CLI reuse of the pinned ozon-agent quote engine; no formulas."""
import json
from pathlib import Path
import subprocess
import sys

from ozon_runtime import get_path

from . import implementation as impl
from .local_profit import _output, _path_error_reason

PINS = {
    'engine/base.py': '7bb26c4c327fc3b0c6e7d8de492b2c2eb0c1d878066d4963dce2c269c9af6fc0',
    'engine/profit_breakdown.py': 'f3b8e353e229386c333acb9aec47e1473957e1b160720990869f40e71193e07a',
    'engine/profit_calculator.py': '0e0e69df6996a909559a86ddd962c593cf58d2d63b214b46dec29bb8f1438ce7',
    'config/profit-breakdown.json': '8a125571cac26d70efa335bb8cc045b5b826a54051ae50175a29d52b84068ab5',
}
NUMBERS = ('seller_price', 'purchase_cost', 'headfreight_rub', 'customs_rub',
           'logistics_rub', 'commission_pct', 'acquiring_pct', 'premium_pct',
           'tax_pct', 'withdrawal_pct', 'returns_value', 'buyer_ratio', 'ads_value')
ENUMS = {'scheme': 'fbs', 'cost_currency': 'RUB', 'tax_basis': 'customer',
         'withdrawal_basis': 'seller', 'buyer_mode': 'ratio',
         'ads_mode': 'amount', 'returns_mode': 'amount'}

# The worker is code belonging to this CLI, not a script loaded from the user root.
# All external source bytes are hashed once and compiled from that same buffer.
WORKER = r'''
import sys, json, hashlib, types, builtins, io, contextlib, os, copy, math
from pathlib import Path

def main():
    payload = json.load(sys.stdin)
    root = Path(payload['root'])
    contents = {}
    for rel, expected in payload['pins'].items():
        try:
            with (root / rel).open('rb') as f:
                content = f.read(16 * 1024 * 1024 + 1)
        except OSError:
            raise RuntimeError('engine_file_unavailable') from None
        if len(content) > 16 * 1024 * 1024 or hashlib.sha256(content).hexdigest() != expected:
            raise RuntimeError('engine_sha256_mismatch')
        contents[rel] = content
    config = json.loads(contents['config/profit-breakdown.json'])
    original_import = builtins.__import__
    def restricted_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level:
            if not globals or globals.get('__package__') != 'engine':
                raise ImportError('relative import denied')
        elif name.split('.')[0] not in sys.stdlib_module_names and name != 'engine' and name not in (
                'engine.base', 'engine.profit_breakdown', 'engine.profit_calculator'):
            raise ImportError('nonstdlib import denied')
        if name.startswith('engine.') and name not in (
                'engine.base', 'engine.profit_breakdown', 'engine.profit_calculator'):
            raise ImportError('engine import denied')
        return original_import(name, globals, locals, fromlist, level)
    builtins.__import__ = restricted_import
    def audit(event, args):
        if event == 'open':
            mode = args[1]
            flags = args[2] if len(args) > 2 else 0
            if (isinstance(mode, str) and any(c in mode for c in 'wax+')) or (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
                raise PermissionError('worker writes denied')
        if event.startswith(('socket.', 'subprocess.', 'ctypes.', 'sqlite3.', 'dbm.')) or event in (
                'os.system', 'os.fork', 'os.forkpty', 'os.posix_spawn', 'os.exec',
                'os.remove', 'os.rename', 'os.rmdir', 'os.mkdir', 'os.link', 'os.symlink',
                'os.truncate', 'os.chmod', 'os.chown', 'os.putenv'):
            raise PermissionError('worker side effects denied')
    sys.addaudithook(audit)
    engine = types.ModuleType('engine')
    engine.__path__ = []
    engine.__package__ = 'engine'
    sys.modules['engine'] = engine
    def load_config(*args, **kwargs):
        return copy.deepcopy(config)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        for leaf in ('base', 'profit_breakdown', 'profit_calculator'):
            name = 'engine.' + leaf
            rel = 'engine/' + leaf + '.py'
            module = types.ModuleType(name)
            module.__file__ = str(root / rel)
            module.__package__ = 'engine'
            sys.modules[name] = module
            setattr(engine, leaf, module)
            exec(compile(contents[rel], module.__file__, 'exec'), module.__dict__)
            if leaf == 'base':
                module.load_config = load_config
                module.BaseEngine.load_config = load_config
        value = engine.profit_calculator.quote(payload['form'])
    def normalize(v):
        if isinstance(v, float):
            if not math.isfinite(v):
                raise ValueError('nonfinite output')
            return repr(v)
        if isinstance(v, dict):
            return {str(k): normalize(x) for k, x in v.items()}
        if isinstance(v, (tuple, list)):
            return [normalize(x) for x in v]
        if v is None or isinstance(v, (str, int, bool)):
            return v
        raise ValueError('nonjson output')
    print(json.dumps({'status': 'ok', 'result': normalize(value)}, allow_nan=False))
try:
    main()
except BaseException as exc:
    reason = str(exc) if isinstance(exc, RuntimeError) and str(exc) in ('engine_file_unavailable', 'engine_sha256_mismatch') else 'engine_execution_failed'
    print(json.dumps({'status': 'partial', 'reason': reason}))
'''


def _form(opts):
    if impl._scalar(opts, 'engine', True) != 'ozon-agent':
        raise ValueError('price simulate supports explicit --engine ozon-agent only')
    store, sku = impl._scalar(opts, 'store', True), impl._scalar(opts, 'sku', True)
    forbidden = ('scenarios', 'currency', 'scheme', 'costs', 'rates', 'ad_spend',
                 'return_rate', 'offer_id', 'product_id', 'posting', 'type', 'batch',
                 'from', 'to', 'as_of', 'cursor')
    if any(opts.get(k) is not None for k in forbidden):
        raise ValueError('ozon-agent form cannot be mixed with scenario, scope or historical parameters')
    envelope = impl._file(opts, 'form')
    if not isinstance(envelope, dict) or set(envelope) != {'store', 'sku', 'source', 'form'}:
        raise ValueError('form envelope requires exactly store, sku, source, form')
    if envelope['store'] != store or envelope['sku'] != sku:
        raise ValueError('form store/sku mismatch (string identifiers required)')
    if not isinstance(envelope['source'], str) or not envelope['source'].strip():
        raise ValueError('form source is required')
    form = envelope['form']
    if not isinstance(form, dict) or set(form) != set(NUMBERS) | set(ENUMS):
        raise ValueError('form has missing or unknown fields')
    for key in NUMBERS:
        if not isinstance(form[key], str):
            raise ValueError('form amounts must be decimal strings')
        amount = impl._money(form[key], key)
        if amount < 0 or (key == 'seller_price' and amount == 0):
            raise ValueError('invalid form amount: ' + key)
        if key.endswith('_pct') and amount > 100:
            raise ValueError('percentage exceeds 100')
        if key == 'buyer_ratio' and amount > 1:
            raise ValueError('buyer_ratio must be 0..1')
        if not amount.is_zero() and (amount.adjusted() > 100 or amount.adjusted() < -100):
            raise ValueError('form numeric magnitude out of range')
        if len(form[key]) > 256:
            raise ValueError('form number too long')
    for key, expected in ENUMS.items():
        if form[key] != expected:
            raise ValueError('unsupported form ' + key)
    return envelope


def simulate(opts):
    envelope = _form(opts)
    out = impl._base(opts)
    out.update(maturity='estimate', result=None, calculation_source='ozon-agent',
               source={'kind': 'local_existing_engine', 'form_source': envelope['source'],
                       'platform_verified': False}, sku=envelope['sku'], engine_sha256=dict(PINS),
               numeric_rule='legacy engine floats serialized by repr; no additional rounding',
               collection_performed=False, writes_performed=0,
               qualification='forecast only, not actual accounts or advertising increment')
    try:
        root = get_path('OZON_AGENT_ROOT', default=None)
    except ValueError as exc:
        out.update(status='partial', missing_reasons=[_path_error_reason(exc)])
        return out
    if not root or not Path(root).is_absolute():
        out.update(status='partial', missing_reasons=['engine_path_unavailable' if not root else 'engine_path_not_absolute'])
        return out
    payload = {'root': root, 'pins': PINS, 'form': envelope['form']}
    try:
        completed = subprocess.run([sys.executable, '-IB', '-c', WORKER],
                                   input=json.dumps(payload), capture_output=True, text=True,
                                   cwd='/', env={}, timeout=15, check=False)
        response = json.loads(completed.stdout)
        if completed.returncode or not isinstance(response, dict):
            raise ValueError('invalid worker response')
        if response.get('status') != 'ok':
            reason = response.get('reason')
            if reason not in ('engine_file_unavailable', 'engine_sha256_mismatch', 'engine_execution_failed'):
                reason = 'engine_execution_failed'
            out.update(status='partial', missing_reasons=[reason])
            return out
        value = _output(response['result'])
        if not isinstance(value, dict) or not all(k in value for k in (
                'profit', 'margin', 'payout', 'seller_price', 'breakdown', 'scenarios')):
            raise ValueError('quote output schema unavailable')
        if not isinstance(value['scenarios'], (list, dict)) or len(value['scenarios']) != 5:
            raise ValueError('five quote scenarios required')
        out.update(result=value)
        for key in ('profit', 'margin', 'payout', 'seller_price', 'breakdown', 'scenarios'):
            out[key] = value[key]
    except subprocess.TimeoutExpired:
        out.update(status='partial', missing_reasons=['engine_timeout'])
    except (OSError, ValueError, KeyError, TypeError):
        out.update(status='partial', missing_reasons=['engine_execution_failed'])
    return out
