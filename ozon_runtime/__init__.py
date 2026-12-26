"""Explicit, dependency-free runtime path configuration."""

import json
import os
import stat

__all__ = ["get_path", "PathConfigError"]

_KEYS = frozenset({
    "OZON_CLI_MCP_BIN", "OZON_CLI_MCP_ROOT", "OZON_DATA_HOME",
    "OZON_DATA_SCRIPT", "OZON_FINANCE_PROFIT_FILE", "OZON_AGENT_ROOT",
})
_MAX_BYTES = 16384
_ERROR = "Invalid runtime path configuration"


class PathConfigError(ValueError):
    """Redacted configuration failure with a machine-readable reason."""

    def __init__(self, reason="invalid"):
        super().__init__(_ERROR)
        self.reason = reason


def _path(value):
    if not isinstance(value, str) or not value or not os.path.isabs(value):
        raise ValueError(_ERROR)
    if any(char in value for char in ("\x00", "$", "~")):
        raise ValueError(_ERROR)
    return value


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_ERROR)
        result[key] = value
    return result


def _constant(_value):
    raise ValueError(_ERROR)


def _check_file(info):
    if (not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            or info.st_size > _MAX_BYTES):
        raise ValueError(_ERROR)


def _config(filename):
    filename = _path(filename)
    before = os.lstat(filename)
    _check_file(before)
    # Refuse a substituted symlink and avoid blocking on a substituted FIFO.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(filename, flags)
    try:
        opened = os.fstat(fd)
        _check_file(opened)
        if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
            raise ValueError(_ERROR)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            payload = stream.read(_MAX_BYTES + 1)
        if len(payload) > _MAX_BYTES:
            raise ValueError(_ERROR)
        after = os.fstat(fd)
        _check_file(after)
        if (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError(_ERROR)
    finally:
        os.close(fd)
    values = json.loads(payload.decode("utf-8"), object_pairs_hook=_object,
                        parse_constant=_constant)
    if not isinstance(values, dict) or not values.keys() <= _KEYS:
        raise ValueError(_ERROR)
    for value in values.values():
        _path(value)
    return values


def get_path(key, default=None) -> str | None:
    """Resolve an allowed absolute path: environment, explicit JSON, default.

    All failures are redacted. No file is searched for and nothing is cached.
    """
    try:
        if not isinstance(key, str) or key not in _KEYS:
            raise ValueError(_ERROR)
        if key in os.environ:
            value = os.environ[key]
            try:
                return _path(value)
            except ValueError:
                reason = "invalid"
                if value == "":
                    reason = "empty"
                elif isinstance(value, str) and not os.path.isabs(value):
                    reason = "relative"
                raise PathConfigError(reason) from None
        if "OZON_CLI_CONFIG" in os.environ:
            values = _config(os.environ["OZON_CLI_CONFIG"])
            if key in values:
                return values[key]
        if default is None:
            return None
        return _path(os.fspath(default))
    except PathConfigError:
        raise
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError,
            OverflowError, AttributeError):
        raise PathConfigError() from None
