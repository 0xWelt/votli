"""Bitget Classic authenticated fee lookup."""

from typing import TYPE_CHECKING

from votli.core.rest import Call, row
from votli.exchanges.bitget.client import Client, get
from votli.products.fees import rates, schedule


if TYPE_CHECKING:
    from votli.core.values import Row


async def fees(symbol: str, *, spot: bool) -> Row:
    result = row(
        await get(
            Call(
                '/api/v2/common/trade-rate',
                {'symbol': symbol, 'businessType': 'spot' if spot else 'mix'},
            ),
            Client(),
        )
    )
    if result.get('symbol', symbol) != symbol:
        raise ValueError('Unexpected Bitget fee symbol')
    return schedule(symbol, [rates(result.get('makerFeeRate'), result.get('takerFeeRate'))])
