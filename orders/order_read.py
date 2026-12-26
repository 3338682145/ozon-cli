"""Posting-oriented reads with line-aware product filters."""
from .implementation import (scalar, envelope, selected, unique, window, page, result,
                             integer, stamp, blocked)


def _handle(command, options, row, data):
    from .validation import validate
    if not all(isinstance(x,dict) for x in (options,row,data)):
        raise ValueError('options/row/data 必须为对象')
    o=dict(options); o.update(row)
    validate(command,o)
    scalar(o,'store',True)
    if o.get('apply'):
        return blocked('read_or_preview_only_no_apply')
    if o.get('as_of'):
        stamp(o['as_of'])
    verb=command.split()[1]
    rows,meta,gaps=envelope(data,'orders',o)
    rows=selected(rows,{k:v for k,v in o.items() if k not in ('sku','offer_id','product_id')},
                  ('scheme','posting','status'))
    identifiers={k:o[k] for k in ('sku','offer_id','product_id') if o.get(k) is not None}
    if identifiers:
        matched=[]
        for p in rows:
            lines=p.get('items',[])
            candidates=[i for i in lines if all(i.get(k)==v for k,v in identifiers.items())]
            if candidates:
                p['matched_line_ids']=[i.get('line_id') for i in candidates]
                matched.append(p)
            elif all(any(i.get(k)==v for i in lines) for k,v in identifiers.items()):
                gaps.append('identifiers_point_to_different_lines')
        rows=matched
        if not rows:
            gaps.append('product_line_not_found')
    rows,w,g=window(rows,o,allow_in_process=verb in {'list','export'}); gaps+=g
    if verb=='unfulfilled':
        rows=[p for p in rows if p.get('status') in {'awaiting_packaging','awaiting_deliver','unfulfilled'}]
    rows,g=unique(rows,('store','scheme','posting')); gaps+=g
    if verb=='show' and not rows:
        gaps.append('posting_not_found')
    for p in rows:
        if not isinstance(p.get('items'),list) or not p['items']:
            gaps.append('item_quantities_unknown')
        else:
            for i in p['items']:
                try:
                    integer(i.get('quantity'),'quantity',1)
                except ValueError:
                    gaps.append('item_quantities_unknown')
        if not p.get('promised_at'):
            gaps.append('deadline_unknown')
    rows,paging,g=page(rows,o); gaps+=g
    return result(meta,gaps,records=rows,window=w,pagination=paging,
                  buyer_data='redacted',item_scope='Full posting preserved; matched_line_ids identifies selected product lines.')


def handle(command, options, row, data):
    if not all(isinstance(x, dict) for x in (options, row, data)):
        raise ValueError('options/row/data 必须为对象')
    o = {**options, **row}
    if o.get('archive_kind') == 'posting-window':
        from .posting_window import handle as posting_window
        return posting_window(command, options, row, data)
    if any(k in o for k in ('archive_store', 'basis', 'pad_days', 'statement')):
        raise ValueError('窗口专用参数仅适用于 order export --archive-kind posting-window')
    if not any(k in source for source in (options, row) for k in ('archive_kind', 'snapshot')):
        return _handle(command, options, row, data)
    from .posting_archive import load
    local_data, metadata, archive_gaps = load(command, options, row, data)
    out = _handle(command, options, row, local_data)
    out['source'] = {**out.get('source', {}), **metadata}
    out['missing_reasons'] = sorted(set(out.get('missing_reasons', []) + archive_gaps))
    if out['status'] in {'ok', 'partial'}:
        out['status'] = 'partial'  # raw.json has neither observation nor page evidence.
    if 'pagination' in out:
        out['pagination']['source_complete'] = False
        out['pagination']['total_basis'] = 'local_archive_only; platform_total_unknown'
    out['writes_performed'] = 0
    return out
