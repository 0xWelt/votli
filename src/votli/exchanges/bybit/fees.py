"""Bybit V5 account rates, scoped to a symbol and category."""

from typing import TYPE_CHECKING

from votli.core.rest import one, rows
from votli.exchanges.bybit.client import Client, category
from votli.products.fees import rates, schedule


if TYPE_CHECKING:
    from votli.core.values import Row


async def fees(symbol: str, *, spot: bool) -> Row:
    kind = 'spot' if spot else category(symbol)
    option = kind == 'option'
    key = 'baseCoin' if option else 'symbol'
    expected = symbol.partition('-')[0] if option else symbol
    result = await Client().get('account/fee-rate', category=kind, **{key: expected})
    item = one(rows(result.get('list')))
    if result.get('category') != kind or item.get(key) != expected:
        raise ValueError('Unexpected Bybit fee schedule')
    return schedule(
        symbol,
        [
            rates(
                item.get('makerFeeRate'),
                item.get('takerFeeRate'),
                rpiMaker=item.get('rpiMakerFeeRate'),
            )
        ],
        scope='underlying' if option else 'instrument',
    )
