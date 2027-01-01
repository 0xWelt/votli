"""Expose the signed native rates, never a synthesized all-in fee."""

from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.values import number


if TYPE_CHECKING:
    from votli.core.values import Row


def rate(value: object) -> str:
    if isinstance(value, Decimal) and not -18 <= value.adjusted() <= 17:
        raise ValueError('Unexpected fee precision')
    raw = format(value, 'f') if isinstance(value, Decimal) else str(value)
    number(raw.removeprefix('-'))
    return raw


def rates(maker: object, taker: object, **other: object) -> Row:
    return {
        'maker': rate(maker),
        'taker': rate(taker),
        **{key: rate(v) for key, v in other.items() if v is not None and v != ''},
    }


def schedule(
    symbol: str | None,
    entries: list[Row],
    *,
    positive: str = 'charge',
    scope: str = 'instrument',
    **details: object,
) -> Row:
    if not entries:
        raise ValueError('No account fee rates returned')
    return {
        **({'instId': symbol} if symbol is not None else {}),
        'scope': scope,
        'rateUnit': 'fraction',
        'positiveMeans': positive,
        'data': entries,
        **details,
    }
