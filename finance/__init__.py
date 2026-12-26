"""Offline finance and normalized-snapshot inspection commands (Python 3.12)."""
from .implementation import configure_adapters
from .interface import handle

_COMMON = ['store', 'sku', 'offer-id', 'product-id', 'posting', 'type', 'currency',
           'from', 'to', 'tz', 'as-of', 'limit', 'max-pages', 'cursor', 'batch']
COMMANDS = {}

def _register(command, ident, extra, example):
    COMMANDS[command] = {'id': ident, 'mode': 'R',
        'help': '只读本地归一化快照；不联网、不写平台。' + example + '；结构及缺口见 finance/README.md',
        'options': list(dict.fromkeys(_COMMON + extra))}

for _verb in ('transactions', 'accruals', 'settlement', 'cashflow', 'balance', 'export'):
    _register('finance ' + _verb, 'J01', [],
              '示例：finance ' + _verb + ' --store demo --currency RUB')
_register('finance reconcile', 'J02', ['basis', 'statement', 'archive-kind', 'archive-store'],
          '示例：finance reconcile --store demo --basis basis.json --statement statement.json；原始物流归档：--archive-kind logistics --archive-store demo --from 2026-12-01 --to 2026-12-02（见 finance/LOGISTICS.md）')
_register('finance profit', 'J03', ['level', 'costs', 'fx-source', 'scheme', 'engine'],
          '示例：finance profit --store demo --level sku --sku 001 --costs costs.json --fx-source fx.json；可选 --engine ozon-finance-profit，契约见 finance/J03.md')
_register('price simulate', 'J04', ['scenarios', 'scheme', 'costs', 'rates', 'ad-spend', 'return-rate', 'engine', 'form'],
          '示例：price simulate --store demo --scenarios scenarios.json --currency RUB --scheme fbs --costs costs.json --rates rates.json；或 --engine ozon-agent --store demo --sku 001 --form finance/examples/quote.json（互斥，见 finance/J04.md）')
for _verb in ('sku', 'ads', 'promotion', 'change', 'batch'):
    _register('inspect ' + _verb, 'I06', ['include', 'campaign-id', 'action-id', 'plan', 'costs'],
              '示例：inspect ' + _verb + ' --store demo --sku 001 --include products,history')

del _verb
__all__ = ['COMMANDS', 'handle', 'configure_adapters']
