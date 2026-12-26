"""Bounded local readback polling; never sends, including after a timeout."""
import math
import time

from .guard import recover as _snapshot


def _seconds(value, name, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f'{name} 必须为秒数')
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{name} 必须为秒数') from exc
    if not math.isfinite(number) or number > 3600 or (number <= 0 if positive else number < 0):
        raise ValueError(f'{name} 必须在 {"(0" if positive else "[0"},3600] 秒内')
    return number


def recover(state_dir, batch_id=None, *, timeout=0, interval=1):
    """Poll the synthetic readback journal with monotonic bounded backoff.

    Default timeout=0 is a single snapshot. Polling evidence cannot prove production
    effects. Timeout is pending, not failure. No platform/client object is accepted.
    """
    timeout = _seconds(timeout, 'timeout')
    interval = _seconds(interval, 'interval', positive=True)
    start = time.monotonic()
    deadline = start + timeout
    delay = interval
    polls = 0
    while True:
        result = _snapshot(state_dir, batch_id)
        polls += 1
        result['polling'] = {'attempts': polls, 'timeout_seconds': timeout,
                             'interval_seconds': interval,
                             'elapsed_seconds': max(0, time.monotonic() - start),
                             'source': 'local_synthetic_readback'}
        if result['status'] != 'pending':
            result['polling']['timed_out'] = False
            return result
        left = deadline - time.monotonic()
        if left <= 0:
            result['polling']['timed_out'] = True
            result['reason'] = 'readback_timeout_not_failure'
            return result
        time.sleep(min(delay, left))
        delay = min(delay * 2, 30.0)
