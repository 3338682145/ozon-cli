"""Private, single-endpoint HTTPS transport; no fallback, proxies or logging."""
from __future__ import annotations

import http.client
import json
import os
import ssl
import time

from . import AdapterError, _MAX, _read_params, _seller_failure

_TIMEOUT = 15
_HOST = 'api-seller.ozon.ru'
_PATH = '/v1/finance/accrual/by-day'


def read_accrual(params):
    """Caller must first approve store identity and live MCP describe metadata."""
    _read_params('GetFinanceAccrualByDay', params)
    client = os.environ.get('OZON_CLIENT_ID')
    key = os.environ.get('OZON_API_KEY')
    if not client or not key:
        raise AdapterError('credentials_missing')
    connection = None
    try:
        deadline = time.monotonic() + _TIMEOUT
        connection = http.client.HTTPSConnection(
            _HOST, port=443, timeout=_TIMEOUT, context=ssl.create_default_context())

        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise AdapterError('accrual_timeout')
            if connection.sock is not None:
                connection.sock.settimeout(seconds)
            return seconds

        # Explicit connect makes the remaining deadline apply to sending as well.
        connection.connect()
        remaining()
        connection.request('POST', _PATH,
                           body=json.dumps(params, ensure_ascii=True, allow_nan=False,
                                           separators=(',', ':')).encode('ascii'),
                           headers={'Client-Id': client, 'Api-Key': key,
                                    'Content-Type': 'application/json',
                                    'Accept': 'application/json',
                                    'Accept-Encoding': 'identity'})
        remaining()
        response = connection.getresponse()
        remaining()
        # Never follow Location or retry any status, including 429 and 5xx.
        if not 200 <= response.status < 300:
            raise AdapterError('accrual_http_failed')
        if response.getheader('Content-Encoding', 'identity').lower() not in {'', 'identity'}:
            raise AdapterError('accrual_encoding_unsupported')
        length = response.getheader('Content-Length')
        if length is not None:
            if not length.isascii() or not length.isdigit():
                raise AdapterError('accrual_response_invalid')
            if int(length) > _MAX:
                raise AdapterError('accrual_response_too_large')
        chunks = []
        size = 0
        while True:
            remaining()
            chunk = response.read1(min(65536, _MAX + 1 - size))
            remaining()
            if not chunk:
                break
            size += len(chunk)
            if size > _MAX:
                raise AdapterError('accrual_response_too_large')
            chunks.append(chunk)
        if length is not None and size != int(length):
            raise AdapterError('accrual_response_invalid')

        def reject_constant(value):
            raise ValueError('nonfinite JSON')

        # Decimal JSON tokens remain exact strings, including trailing zeros;
        # integers remain arbitrary-precision integers, never binary floats.
        result = json.loads(b''.join(chunks).decode('utf-8'), parse_float=str,
                            parse_constant=reject_constant)
        if not isinstance(result, dict) or _seller_failure(result):
            raise AdapterError('accrual_response_invalid')
        return result
    except AdapterError:
        raise
    except Exception:
        raise AdapterError('accrual_transport_failed') from None
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
