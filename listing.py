"""Single-product listing plans; transport writes belong exclusively to guard."""
from __future__ import annotations

from decimal import Decimal
import ipaddress
import json
import os
import re
import stat
from urllib.parse import urlsplit

from read_status import read_failed
from text_rules import has_control

READS = {'listing status', 'image list'}
WRITES = {'listing create', 'listing update', 'listing archive',
          'listing restore', 'image main', 'image reorder', 'image replace'}
INFO = 'ProductAPI_GetProductInfoList'
ATTRIBUTES = 'ProductAPI_GetProductAttributesV4'
TASK = 'ProductAPI_GetImportProductsInfo'
PICTURES = 'ProductAPI_ProductInfoPicturesV2'
IMPORT = 'ProductAPI_ImportProductsV3'
PIC_IMPORT = 'ProductImportPicturesV2'
ARCHIVE = 'ProductAPI_ProductArchive'
RESTORE = 'ProductAPI_ProductUnarchive'
DETAIL_FIELDS = ('depth', 'height', 'width', 'dimension_unit',
                 'weight', 'weight_unit', 'attributes')


def _fail():
    raise ValueError('Listing request rejected') from None


def _require(g, op):
    import contracts
    contracts.require(op, g.describe(op))


def _call(g, op, params):
    _require(g, op)
    result = g.call(op, params)
    if read_failed(result):
        _fail()
    return result


def _text(value, maximum=512):
    if (type(value) is not str or not value.strip() or value != value.strip()
            or len(value) > maximum or has_control(value)):
        _fail()
    return value


def _integer(value):
    if type(value) is int:
        value = str(value)
    if type(value) is not str or not re.fullmatch(r'[1-9][0-9]{0,18}', value):
        _fail()
    result = int(value)
    if result > 2**63 - 1:
        _fail()
    return result


def _decimal(value, positive=False):
    if type(value) is not str or not re.fullmatch(r'(0|[1-9][0-9]{0,11})(\.[0-9]{1,4})?', value):
        _fail()
    result = Decimal(value)
    if positive and result <= 0:
        _fail()
    return value


def _url(value):
    _text(value, 4096)
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if (parts.scheme != 'https' or not host or parts.username is not None
                or parts.password is not None or parts.port not in (None, 443)
                or parts.fragment or '\\' in value or '%' in parts.netloc
                or any(c.isspace() for c in value)
                or not re.fullmatch(r'[a-zA-Z0-9.-]+', host)
                or len(host) > 253 or '.' not in host
                or host.endswith(('.', '.localhost', '.local', '.internal', '.test', '.invalid', '.example'))
                or any(not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?', x) for x in host.split('.'))
                or not re.fullmatch(r'[A-Za-z]{2,63}', host.split('.')[-1])):
            _fail()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return value
        _fail()
    except Exception:
        _fail()


def _images(value):
    values = [value] if type(value) is str else value
    if type(values) is not list or not 1 <= len(values) <= 30:
        _fail()
    result = [_url(x) for x in values]
    if len(set(result)) != len(result):
        _fail()
    return result


def _opts(opts, allowed, required):
    if type(opts) is not dict or not set(opts) <= set(allowed) or not set(required) <= set(opts):
        _fail()


def _product(g, *, offer=None, product_id=None, absent=False):
    key, value = ('offer_id', offer) if offer is not None else ('product_id', str(product_id))
    result = _call(g, INFO, {key: [value]})
    items = result.get('items')
    if type(items) is not list:
        _fail()
    if absent and items == []:
        return None
    if len(items) != 1 or type(items[0]) is not dict:
        _fail()
    item = items[0]
    _text(item.get('offer_id'))
    ident = _integer(item.get('id'))
    if (offer is not None and item['offer_id'] != offer) or (product_id is not None and ident != product_id):
        _fail()
    return item


def _details(g, ident, offer):
    result = _call(g, ATTRIBUTES, {'filter': {'product_id': [str(ident)]}, 'limit': 1})
    items = result.get('result')
    if type(items) is not list or len(items) != 1 or type(items[0]) is not dict:
        _fail()
    item = items[0]
    if _integer(item.get('id')) != ident or item.get('offer_id') != offer:
        _fail()
    # Only this endpoint owns these fields; never overwrite info-list evidence.
    details = {key: item[key] for key in DETAIL_FIELDS if key in item}
    # Normalize only line endings, on the same attribute on both sides.
    if type(details.get('attributes')) is list:
        for attr in details['attributes']:
            if type(attr) is dict and attr.get('id') == 4191:
                for value in attr.get('values', []):
                    if type(value) is dict and type(value.get('value')) is str:
                        value['value'] = value['value'].replace('\r\n', '\n')
    return details


def _attributes_match(actual, expected):
    if type(actual) is not list:
        return False
    for wanted in expected:
        matches = [attr for attr in actual if type(attr) is dict
                   and type(attr.get('id')) is int and attr['id'] == wanted['id']]
        if len(matches) != 1 or type(matches[0].get('values')) is not list:
            return False
        remaining = list(matches[0]['values'])
        if len(remaining) != len(wanted['values']):
            return False
        for value in wanted['values']:
            for index, candidate in enumerate(remaining):
                if type(candidate) is dict and all(
                        key in candidate and type(candidate[key]) is type(val)
                        and candidate[key] == val for key, val in value.items()):
                    remaining.pop(index)
                    break
            else:
                return False
    return True


def _photos(g, ident, *, replace=False):
    result = _call(g, PICTURES, {'product_id': [str(ident)]})
    items = result.get('items')
    if type(items) is not list or len(items) != 1 or type(items[0]) is not dict:
        _fail()
    item = items[0]
    errors = item.get('errors')
    if _integer(item.get('product_id')) != ident:
        _fail()
    if errors not in (None, []) and (not replace or type(errors) is not list
            or any(type(e) is not dict or not e for e in errors)):
        _fail()
    primary, photos, color = item.get('primary_photo'), item.get('photo'), item.get('color_photo')
    if type(primary) is not list or len(primary) > 1 or type(photos) is not list or type(color) is not list or len(color) > 1:
        _fail()
    if not primary and not errors:
        _fail()
    main = _url(primary[0]) if primary else None
    checked = [_url(x) for x in photos]
    if len(checked) != len(set(checked)):
        _fail()
    all_images = ([main] if main else []) + [x for x in checked if x != main]
    if len(all_images) > 30:
        _fail()
    result = {'images': all_images, 'color_image': _url(color[0]) if color else ''}
    if errors:
        import hashlib
        # Bind the full failed snapshot without exposing temporary URLs or remote messages.
        result['error_count'] = len(errors)
        if any(e.get('code', e.get('message')) != 'pics_http_error' for e in errors):
            _fail()
        result['errors_sha256'] = hashlib.sha256(json.dumps(errors, sort_keys=True).encode()).hexdigest()
    return result


def _attribute_text(ident, value):
    if ident == 4191 and type(value) is str:
        value = value.replace('\r\n', '\n')
        _text(value.replace('\n', ' '), 4096)
        return value
    return _text(value, 4096)


def _attributes(path):
    _text(path, 4096)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            _fail()
        raw = stream.read(262145)
    if len(raw) > 262144:
        _fail()
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                _fail()
            result[key] = value
        return result
    attrs = json.loads(raw, object_pairs_hook=unique)
    if type(attrs) is not list or len(attrs) > 100:
        _fail()
    seen = set()
    for attr in attrs:
        if type(attr) is not dict or not set(attr) <= {'id', 'complex_id', 'values'} or not {'id', 'values'} <= set(attr):
            _fail()
        ident = _integer(attr['id'])
        if type(attr['id']) is not int or ident in seen:
            _fail()
        seen.add(ident)
        if 'complex_id' in attr and (type(attr['complex_id']) is not int or attr['complex_id'] < 0):
            _fail()
        values = attr['values']
        if type(values) is not list or not 1 <= len(values) <= 100:
            _fail()
        for value in values:
            if type(value) is not dict or not value or not set(value) <= {'dictionary_value_id', 'value'}:
                _fail()
            if 'value' in value:
                value['value'] = _attribute_text(ident, value['value'])
            if 'dictionary_value_id' in value and (type(value['dictionary_value_id']) is not int or value['dictionary_value_id'] < 0):
                _fail()
    return attrs


def read(g, command, opts):
    try:
        if command == 'listing status':
            _opts(opts, {'task_id'}, {'task_id'})
            return _call(g, TASK, {'task_id': _integer(opts['task_id'])})
        if command == 'image list':
            _opts(opts, {'offer'}, {'offer'})
            item = _product(g, offer=_text(opts['offer']))
            return {'offer_id': item['offer_id'], 'product_id': item['id'], **_photos(g, _integer(item['id']))}
        _fail()
    except Exception:
        _fail()


def prepare(g, command, opts):
    try:
        return _prepare(g, command, opts)
    except Exception:
        _fail()


def _prepare(g, command, opts):
    if command not in WRITES:
        _fail()
    if command in {'listing create', 'listing update'}:
        required = {'offer', 'name', 'price', 'currency', 'category_id', 'type_id',
                    'weight', 'width', 'height', 'depth', 'vat', 'image'}
        _opts(opts, required | {'attributes_file'}, required)
        offer = _text(opts['offer'])
        images = _images(opts['image'])
        item = {'offer_id': offer, 'name': _text(opts['name']),
                'price': _decimal(opts['price'], True), 'currency_code': opts['currency'],
                'vat': _decimal(opts['vat']), 'dimension_unit': 'mm', 'weight_unit': 'g',
                'images': images[1:], 'primary_image': images[0]}
        if opts['currency'] not in ('RUB', 'CNY', 'BYN', 'KZT', 'EUR', 'USD') or Decimal(item['vat']) not in {Decimal(x) for x in ('0', '0.05', '0.07', '0.1', '0.2', '0.22')}:
            _fail()
        for source, dest in [('category_id', 'description_category_id'), ('type_id', 'type_id'),
                             ('weight', 'weight'), ('width', 'width'), ('height', 'height'), ('depth', 'depth')]:
            item[dest] = _integer(opts[source])
        if 'attributes_file' in opts:
            item['attributes'] = _attributes(opts['attributes_file'])
        current = _product(g, offer=offer, absent=command == 'listing create')
        if command == 'listing create' and current is not None:
            _fail()
        before = None if current is None else {k: current[k] for k in ('id', 'offer_id')}
        # Bind the actual overwritten values, using each endpoint's evidence.
        if current is not None:
            ident = _integer(current['id'])
            details = _details(g, ident, offer)
            photos = _photos(g, ident)
            for key in item:
                if key in ('images', 'primary_image'):
                    continue
                source = details if key in DETAIL_FIELDS else current
                if key not in source:
                    _fail()
                before[key] = source[key]
            before.update(photos)
        op, params, expected = IMPORT, {'items': [item]}, item
    elif command in {'listing archive', 'listing restore'}:
        _opts(opts, {'product_id'}, {'product_id'})
        ident = _integer(opts['product_id'])
        current = _product(g, product_id=ident)
        offer = current['offer_id']
        if type(current.get('is_archived')) is not bool:
            _fail()
        before = {k: current[k] for k in ('id', 'offer_id', 'is_archived')}
        op = ARCHIVE if command == 'listing archive' else RESTORE
        params = {'product_id': [ident]}
        expected = {'is_archived': command == 'listing archive'}
    else:
        _opts(opts, {'offer', 'image'}, {'offer', 'image'})
        offer = _text(opts['offer'])
        images = _images(opts['image'])
        current = _product(g, offer=offer)
        photos = _photos(g, _integer(current['id']), replace=command == 'image replace')
        if command == 'image main':
            if len(images) != 1 or images[0] not in photos['images']:
                _fail()
            images += [x for x in photos['images'] if x != images[0]]
        elif command == 'image reorder' and set(images) != set(photos['images']):
            _fail()
        before = {'id': current['id'], 'offer_id': offer, **photos}
        expected = {'images': images, 'color_image': photos['color_image']}
        item = {'offer_id': offer, 'primary_image': images[0], 'images': images[1:]}
        if photos['color_image']:
            item['color_image'] = photos['color_image']
        op, params = PIC_IMPORT, {'items': [item]}
    _require(g, op)
    return {'op': op, 'params': params, 'target': 'listing:offer:' + offer,
            'before': before, 'expected': expected, 'command': command, 'offer': offer}


def _imported_id(g, task_id, offer, before, wait):
    """Only a pending, unambiguous single-offer task permits another read."""
    ident = _integer(before['id']) if before is not None else None
    delays = (1, 2, 4) if wait is not None else ()
    for delay in (0, *delays):
        if delay:
            wait(delay)
        response = _call(g, TASK, {'task_id': task_id})
        task = response.get('result')
        if (type(task) is not dict or type(task.get('items')) is not list
                or len(task['items']) != 1 or type(task['items'][0]) is not dict
                or type(task.get('total', 1)) is not int or task.get('total', 1) != 1):
            _fail()
        item = task['items'][0]
        for source in (response, task, item):
            if 'task_id' in source and _integer(source['task_id']) != task_id:
                _fail()
        # The task item requires an empty errors array, unlike an envelope.
        if (item.get('offer_id') != offer or item.get('errors') != []
                or read_failed({k: v for k, v in item.items() if k != 'errors'})):
            _fail()
        # A new card may not yet have an ID. Once observed it must stay bound.
        if item.get('status') == 'pending' and ident is None and 'product_id' not in item:
            continue
        product_id = _integer(item.get('product_id'))
        if ident is not None and product_id != ident:
            _fail()
        ident = product_id
        if item.get('status') == 'imported':
            return ident
        if item.get('status') != 'pending':
            _fail()
    _fail()


def verify(g, plan, receipt, *, wait=None):
    """Verify once by default. Guard may opt into bounded task reads after submission."""
    try:
        if type(plan) is not dict or read_failed(receipt):
            return False
        command, offer, before = plan['command'], plan['offer'], plan['before']
        if command not in WRITES or plan['target'] != 'listing:offer:' + offer:
            return False
        expected = plan['expected']
        if command in {'listing create', 'listing update'} or command.startswith('image '):
            pictures = command.startswith('image ')
            task_id = _integer(receipt['task_id'] if pictures else receipt['result']['task_id'])
            other = receipt.get('result') if pictures else receipt
            if type(other) is dict and 'task_id' in other and _integer(other['task_id']) != task_id:
                return False
            if (command == 'listing create') != (before is None):
                return False
            ident = _imported_id(g, task_id, offer, before, wait)
            current = _product(g, offer=offer)
            if _integer(current['id']) != ident:
                return False
            if pictures:
                return _photos(g, ident) == expected
            details = _details(g, ident, offer)
            current = {key: value for key, value in current.items() if key not in DETAIL_FIELDS}
            current.update(details)
            for key, value in expected.items():
                if key in ('images', 'primary_image'):
                    continue
                if key not in current:
                    return False
                if key == 'attributes':
                    if not _attributes_match(current[key], value):
                        return False
                elif key in ('price', 'vat'):
                    if Decimal(str(current[key])) != Decimal(value):
                        return False
                elif current[key] != value or type(current[key]) is not type(value):
                    return False
            photos = _photos(g, ident)
            return photos['images'] == [expected['primary_image']] + expected['images']
        if command in {'listing archive', 'listing restore'}:
            if receipt.get('result') is not True:
                return False
            current = _product(g, product_id=_integer(before['id']))
            return current['offer_id'] == offer and current.get('is_archived') is expected['is_archived']
        return False
    except Exception:
        return False
