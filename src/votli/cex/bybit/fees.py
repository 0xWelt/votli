"""Bybit V5 account rates, scoped to a symbol and category."""

from typing import TYPE_CHECKING

from votli.cex.bybit.client import Client, category
from votli.cex.fees import rates, schedule
from votli.cex.rest import one, rows


if TYPE_CHECKING:
    from votli.cex.common import Row


async def fees(symbol: str, *, spot: bool) -> Row:
    kind = 'spot' if spot else category(symbol)
    result = await Client().get('account/fee-rate', category=kind, symbol=symbol)
    item = one(rows(result.get('list')))
    if result.get('category') != kind or item.get('symbol') != symbol:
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
    )
