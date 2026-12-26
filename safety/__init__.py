"""Offline-only approval, at-most-once intent journal and recovery.

No network transport, adapter discovery, credential loading or production path exists.
"""
from .runner import run
from .guard import issue_confirmation, review_plan, inspect_state
from .recovery import recover

__all__ = ['run', 'issue_confirmation', 'review_plan', 'recover', 'inspect_state']
