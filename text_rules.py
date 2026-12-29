"""Consistent text boundaries for listing data, approved plans and wire values."""
import re

# C0 except LF, DEL, C1, Unicode line/paragraph separators and lone surrogates.
_CONTROL = re.compile(r'[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]')


def has_control(value, *, allow_lf=False):
    return (not allow_lf and '\n' in value) or _CONTROL.search(value) is not None
