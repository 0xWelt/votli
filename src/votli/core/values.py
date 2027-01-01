"""Exchange objects, exact unsigned decimals and millisecond timestamps."""

import re
from decimal import Decimal


type Row = dict[str, object]


def number(value: object) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,18}(?:\.[0-9]{1,18})?', value):
        raise ValueError('需要非负十进制数，整数和小数各至多 18 位')
    return Decimal(value)


def positive(value: object) -> Decimal:
    n = number(value)
    if not n:
        raise ValueError('数值必须大于零')
    return n


def epoch_ms(value: object) -> int:
    raw = str(value)
    if len(raw) != 13 or not raw.isascii() or not raw.isdigit():
        raise ValueError('Expected an exchange timestamp in milliseconds')
    return int(raw)
