"""OKX public pricing endpoints."""

from typing import TYPE_CHECKING
from urllib.parse import urlencode

from votli.cex.candles import arrays
from votli.cex.okx import client as api


if TYPE_CHECKING:
    from votli.cex.common import Row


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    name = symbol.removesuffix('-SWAP') if index else symbol
    if index:
        item = api.one(await api.get(api.INDEX, instId=name))
    else:
        item = api.one(await api.get(api.MARK, instType='SWAP', instId=name))
        if item.get('instType') != 'SWAP':
            raise ValueError('Unexpected OKX mark price instrument type')
    if item.get('instId') != name:
        raise ValueError('Unexpected OKX price instrument')
    return item.get('idxPx' if index else 'markPx'), item.get('ts')


INTERVALS = {
    '1m': '1m',
    '5m': '5m',
    '15m': '15m',
    '30m': '30m',
    '1h': '1H',
    '4h': '4H',
    '1d': '1Dutc',
    '1w': '1Wutc',
}


async def candles(symbol: str, interval: str, limit: int) -> list[Row]:
    query = urlencode({'instId': symbol, 'bar': INTERVALS[interval], 'limit': limit})
    data = await api.transport('/api/v5/market/candles?' + query, None)
    if api.code(data.get('code')) != '0':
        raise ValueError('OKX candle request failed')
    return arrays(data.get('data'), quote_at=7, confirm=True)
