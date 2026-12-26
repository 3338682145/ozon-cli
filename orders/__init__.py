"""Offline snapshots and single-action ERP plans. No network or credentials."""
import hashlib
import json
from .implementation import COMMANDS
from .validation import handle as _handle
from .order_read import handle as _order_read


def _digest(value):
    raw=json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def handle(command, options, row, data):
    if command in {'order list','order show','order unfulfilled','order export'}:
        return _order_read(command,options,row,data)
    out=_handle(command,options,row,data)
    if COMMANDS[command]['mode']=='W' and out['status']=='preview':
        request=out['request']
        payload=request['payload']
        impact=out['impact']
        impact['store']=request['store']
        impact['merchant_id']=request['merchant_id']
        impact['request_sha256']=_digest(request)
        impact['dependency_sha256']=_digest({k:data.get(k) for k in
            ('erp_adapter','erp_products','erp_uploads','erp_inbounds')})
        impact['members']=payload.get('items', [{'erp_id':payload.get('erp_id'),
            'owner_sku_code':payload.get('owner_sku_code'), 'sha256':payload.get('sha256')}])
        impact['units']={'quantity':'pieces','size_bytes':'bytes'}
        impact['production_verified']=False
    return out


__all__ = ['COMMANDS', 'handle']
