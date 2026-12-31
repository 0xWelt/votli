"""Gate wallet schedules. Futures rates are per settlement currency."""

from typing import TYPE_CHECKING

from votli.cex.fees import rates, schedule
from votli.cex.gate.client import Client, get
from votli.cex.rest import Call, row


if TYPE_CHECKING:
    from votli.cex.common import Row


async def fees(symbol: str, *, spot: bool) -> Row:
    query: Row = {'currency_pair': symbol} if spot else {'settle': 'usdt'}
    item = row(await get(Call('/api/v4/wallet/fee', query), Client()))
    prefix = '' if spot else 'futures_'
    entry = rates(
        item.get(prefix + 'maker_fee'),
        item.get(prefix + 'taker_fee'),
        rpiMaker=item.get(prefix + 'rpi_maker_fee'),
    )
    if not spot:
        return schedule(symbol, [entry], scope='settlement', settlement='USDT')
    if type(item.get('gt_discount')) is bool:
        entry['gtDiscountEnabled'] = item['gt_discount']
    return schedule(symbol, [entry])
