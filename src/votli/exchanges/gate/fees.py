"""Gate wallet schedules. Futures rates are per settlement currency."""

from typing import TYPE_CHECKING

from votli.core.rest import Call, row
from votli.exchanges.gate.client import Client, get
from votli.products.fees import rates, schedule


if TYPE_CHECKING:
    from votli.core.values import Row


async def fees(symbol: str, *, spot: bool) -> Row:
    settle = 'btc' if symbol == 'BTC_USD' else 'usdt'
    query: Row = {'currency_pair': symbol} if spot else {'settle': settle}
    item = row(await get(Call('/api/v4/wallet/fee', query), Client()))
    prefix = '' if spot else 'futures_'
    entry = rates(
        item.get(prefix + 'maker_fee'),
        item.get(prefix + 'taker_fee'),
        rpiMaker=item.get(prefix + 'rpi_maker_fee'),
    )
    if not spot:
        return schedule(symbol, [entry], scope='settlement', settlement=settle.upper())
    if type(item.get('gt_discount')) is bool:
        entry['gtDiscountEnabled'] = item['gt_discount']
    return schedule(symbol, [entry])


async def delivery_fees(symbol: str, *, spot: bool) -> Row:
    if spot:
        raise ValueError('Expected a delivery contract')
    data = row(await get(Call('/api/v4/wallet/fee', {'settle': 'usdt'}), Client()))
    if data.get('settle', 'usdt') not in ('usdt', 'USDT'):
        raise ValueError('Unexpected Gate settlement')
    return schedule(
        symbol,
        [rates(data.get('delivery_maker_fee'), data.get('delivery_taker_fee'))],
        scope='settlement',
        settlement='USDT',
    )
