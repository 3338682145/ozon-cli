"""Calendar-date windows for read-only commands (inclusive endpoints).

``days`` includes the reference day; ``complete_days`` ends yesterday.
``as_of`` is an absolute replay cutoff, never later than the supplied clock.
Unrelated command options are deliberately ignored.
"""
from datetime import date, datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
_STAMP = re.compile(
    r'[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}'
    r'(?:\.[0-9]{1,6})?(?:[Zz]|[+-][0-9]{2}:[0-9]{2})')


def _fail():
    raise ValueError('Invalid date window options')


def _now():
    return datetime.now(timezone.utc)


def _date(value):
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        _fail()
    try:
        return date.fromisoformat(value)
    except ValueError:
        _fail()


def _count(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,3}', value):
        value = int(value)
    if type(value) is not int or not 1 <= value <= 366:
        _fail()
    return value


def _aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        _fail()
    return value


def _cutoff(value):
    if not isinstance(value, str) or not _STAMP.fullmatch(value):
        _fail()
    # Validate before parsing: datetime may normalize 24:00:00 or offsets
    # such as +01:60. Only representable RFC3339 clock fields are supported
    # (leap seconds are rejected rather than silently normalized).
    if (int(value[11:13]) > 23 or int(value[14:16]) > 59
            or int(value[17:19]) > 59):
        _fail()
    if value[-1] not in 'Zz':
        if int(value[-5:-3]) > 23 or int(value[-2:]) > 59:
            _fail()
    try:
        return _aware(datetime.fromisoformat(value[:10] + 'T' + value[11:].replace('z', 'Z').replace('Z', '+00:00')))
    except ValueError:
        _fail()


def window(options, now=None):
    """Return a bounded UTC interval and its local inclusive calendar dates.

    ``now`` must be an aware datetime when supplied; it is the sole test clock.
    Both legacy ``unfinished`` and ``today_partial`` describe a cutoff-day end.
    All validation failures raise ValueError without echoing option values.
    """
    if not isinstance(options, dict):
        _fail()
    selectors = sum(key in options for key in ('days', 'complete_days'))
    explicit = 'from' in options or 'to' in options
    if selectors > 1 or (selectors and explicit):
        _fail()
    if ('from' in options) != ('to' in options):
        _fail()
    name = options.get('tz', 'Europe/Moscow')
    if not isinstance(name, str) or not name:
        _fail()
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        _fail()
    clock = _aware(_now() if now is None else now).astimezone(timezone.utc)
    cutoff = _cutoff(options['as_of']) if 'as_of' in options else clock
    if cutoff.astimezone(timezone.utc) > clock:
        _fail()
    reference = cutoff.astimezone(zone)
    today = reference.date()
    try:
        if explicit:
            first, last = _date(options['from']), _date(options['to'])
        elif 'complete_days' in options:
            count = _count(options['complete_days'])
            last = today - timedelta(days=1)
            first = last - timedelta(days=count - 1)
        else:
            count = _count(options.get('days', 7))
            first, last = today - timedelta(days=count - 1), today
        if first > last or last > today or (last - first).days >= 366:
            _fail()
        start = datetime.combine(first, time.min, zone)
        end = reference if last == today else datetime.combine(last, time.max, zone)
        # Convert before comparing: local datetime comparisons can hide DST folds.
        start_utc, end_utc = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if start_utc > end_utc or end_utc > cutoff.astimezone(timezone.utc):
            _fail()
    except (ValueError, OverflowError):
        _fail()

    def utc(value):
        return value.isoformat().replace('+00:00', 'Z')

    partial = last == today
    return {'from': first.isoformat(), 'to': last.isoformat(), 'timezone': name,
            'since': utc(start_utc), 'until': utc(end_utc), 'inclusive_dates': True,
            'unfinished': partial, 'today_partial': partial}
