"""Validate read envelopes before discarding metadata or authorizing a plan."""


def read_failed(response):
    # Check each envelope separately. Inner success must not hide outer failure.
    for _ in range(5):
        if (type(response) is not dict or {'error', 'errors', '_raw'} & response.keys()
                or response.get('complete', True) is not True
                or response.get('partial', False) is not False
                or response.get('ok', True) is not True
                or response.get('success', True) is not True
                or response.get('isError', False) is not False):
            return True
        response = response.get('result')
        if type(response) is not dict:
            return False
    return True
