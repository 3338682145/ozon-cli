"""Preserve no-change rows while the low-level journal handles only write intents."""
from .guard import WRITE_COMMANDS, run as _run


def run(command, options, rows, plans, state_dir):
    if command not in WRITE_COMMANDS or not isinstance(rows, list) or not isinstance(plans, list):
        return _run(command, options, rows, plans, state_dir)
    if len(rows) != len(plans) or not plans or any(not isinstance(p, dict) for p in plans):
        return _run(command, options, rows, plans, state_dir)
    kept = [i for i, p in enumerate(plans) if p.get('status') != 'skipped']
    if len(kept) == len(plans):
        return _run(command, options, rows, plans, state_dir)
    if not kept:
        # No authorization is issued and no request exists. P/unknown commands still
        # pass through classification above rather than obtaining a new execute path.
        return {'status': 'skipped', 'items': plans, 'send_count': 0,
                'reason': 'no_write_intents', 'source': 'offline_safety',
                'simulation_only': True, 'production_verified': False}
    result = _run(command, options, [rows[i] for i in kept], [plans[i] for i in kept], state_dir)
    if result.get('status') in ('preview', 'ok', 'pending', 'failed', 'blocked') and len(result.get('items', [])) == len(kept):
        items = list(plans)
        for original, item in zip(kept, result['items']):
            item = dict(item)
            if 'row_index' in item:
                item['row_index'] = original
            items[original] = item
        result = dict(result, items=items)
    return result
