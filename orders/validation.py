"""Pre-dispatch validation and conservative cross-line cohort coverage checks."""
from . import implementation as impl


def validate(command, o):
    required = {
        'order show':('scheme','posting'), 'order list':('scheme',),
        'order unfulfilled':('scheme',), 'order export':('scheme',),
        'order preview':('posting','action'),
        'return rates':('cohort','as_of'),
        'case show':('kind','case_id'), 'case list':('kind',), 'case deadlines':('kind',),
        'case draft':('case_id','action','evidence'), 'case preview':('case_id','action','evidence'),
        'certificate coverage':('hs_code','material'), 'certificate status':('hs_code','material'),
        'certificate preview':('hs_code','material','action'),
        'purchase snapshot':('source','batch'), 'purchase compare':('source','batch'),
        'purchase reconcile':('source','batch'),
        'erp lookup':('owner_sku_code',), 'erp reconcile':('owner_sku_code',),
        'erp upload':('file',), 'erp create':('draft',), 'erp submit':('erp_id',),
        'erp reject':('erp_id','reason'), 'erp edit':('erp_id','specification'),
        'erp resubmit':('erp_id',), 'erp inbound-draft':(),
    }
    if command not in impl.COMMANDS:
        raise ValueError('orders 未注册命令')
    for k in required.get(command, ()):
        if (k == 'scheme' and command in {'order list', 'order export'}
                and o.get('archive_kind') == 'posting-detail'):
            continue  # Each archived posting carries its own fbo/fbs schema.
        impl.scalar(o,k,True)
    for name in impl.COMMANDS[command]['options']:
        k = name.replace('-','_')
        if k in o:
            impl.scalar(o,k)
    for k in ('limit','max_pages'):
        if k in o:
            impl.integer(o[k],k,1)
    if 'cursor' in o:
        impl.integer(o['cursor'],'cursor')
    if 'scheme' in o and o['scheme'] not in {'fbo','fbs'}:
        raise ValueError('scheme 仅 fbo/fbs')
    if command == 'return rates':
        if bool(o.get('settle_days') is not None) == bool(o.get('settle_source')):
            raise ValueError('settle_days 与 settle_source 必须且只能指定一个')
        if 'settle_days' in o:
            impl.integer(o['settle_days'],'settle_days')
    # Validate file options even if dependency snapshot is unavailable.
    for k in ('draft','actual','items','evidence'):
        if o.get(k) and not (k == 'evidence' and command in {'case draft','case preview'}):
            impl.file_json(o,k)
    if command == 'erp inbound-draft':
        impl.file_json(o, impl.inbound_plan_option(o))
    if command == 'erp upload':
        from pathlib import Path
        p = Path(o['file'])
        if p.is_symlink() or not p.is_file():
            raise ValueError('file 必须为本地普通文件')


def cohort_coverage(output, o, data):
    """Unlinkable returns must not silently become a zero-return estimate."""
    posts, _, _ = impl.envelope(data,'orders',o)
    returns, _, _ = impl.envelope(data,'returns',o)
    posts = [p for p in posts if p.get('store')==o['store'] and p.get('cohort')==o['cohort'] and
             (not o.get('scheme') or p.get('scheme')==o['scheme'])]
    ids = {p.get('posting') for p in posts}
    links = {(p.get('posting'), i.get('line_id'),i.get('sku')) for p in posts for i in p.get('items',[])}
    gaps=[]
    for r in returns:
        if r.get('store') != o['store'] or r.get('posting') not in ids:
            continue
        if r.get('category') not in {'pre_shipping_cancel','delivery_failed','refused','uncollected','post_delivery_return'}:
            gaps.append('return_category_unknown')
        if not r.get('return_id') or not r.get('line_id') or not r.get('sku'):
            gaps.append('return_identity_incomplete')
        elif (r.get('posting'),r.get('line_id'),r.get('sku')) not in links:
            gaps.append('return_line_unmatched')
    # Same posting identifiers across schemes require an explicit scheme link.
    schemes={}
    for p in posts:
        schemes.setdefault(p.get('posting'),set()).add(p.get('scheme'))
    if any(len(s)>1 for s in schemes.values()):
        gaps.append('posting_scheme_ambiguous')
    if gaps:
        output['status']='partial'
        output['missing_reasons']=sorted(set(output['missing_reasons']+gaps))
        for group in output['groups']:
            group['missing_reasons']=sorted(set(group['missing_reasons']+gaps))
            group['rates']={k:None for k in group['rates']}
    output['counts_basis']='Known observed quantities only; incomplete counts are lower bounds, not zero imputation.'
    return output


def handle(command, options, row, data):
    if not all(isinstance(x,dict) for x in (options,row,data)):
        raise ValueError('options/row/data 必须为对象')
    o=dict(options); o.update(row)
    validate(command,o)
    out=impl.handle(command,options,row,data)
    if command=='return rates' and out['status'] in {'ok','partial'}:
        out=cohort_coverage(out,o,data)
    return out
