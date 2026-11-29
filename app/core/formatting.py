'''价格显示精度：按品种价格量级选择小数位，避免统一 4 位导致小币种被截断。'''
from __future__ import annotations
from decimal import Decimal, ROUND_HALF_UP
import math


def round_percent(value, from_fraction: 'bool' = False) -> 'float':
    number = Decimal(str(float(value or 0.0)))
    if from_fraction:
        number *= Decimal('100')
    return float(number.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP))


def price_decimals(value) -> 'int':
    try:
        price = abs(float(value))
    except (TypeError, ValueError):
        return 4
    if price >= 10000:
        return 1
    if price >= 1000:
        return 2
    if price >= 100:
        return 3
    if price >= 1:
        return 4
    if price >= 0.01:
        return 5
    if price >= 0.0001:
        return 6
    return 8


def format_price(value, decimals: 'int | None' = None) -> 'str':
    if value is None:
        return '—'
    try:
        number = float(value)
    except (TypeError, ValueError):
        return '—'
    if not math.isfinite(number):
        return '—'
    digits = price_decimals(number) if decimals is None else max(0, int(decimals))
    return f'{number:,.{digits}f}'
