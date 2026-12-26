"""Explicit single-store Seller read collectors; no business writes."""
from .seller_orders_v2 import COMMAND_SET, collect

__all__ = ['COMMAND_SET', 'collect']
