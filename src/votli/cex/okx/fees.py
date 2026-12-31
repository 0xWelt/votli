"""OKX fee groups have the opposite sign from most venue commissions."""

from typing import TYPE_CHECKING

from votli.cex.fees import rates, schedule
from votli.cex.okx import client as api
from votli.cex.okx.order import instrument_type
from votli.cex.rest import credential, identifier, rows, text


if TYPE_CHECKING:
    from votli.cex.common import Row


async def fees(symbol: str, *, spot: bool) -> Row:
    kind = 'SPOT' if spot else instrument_type(symbol)
    params = {'instId': symbol} if spot else {'instFamily': symbol.rsplit('-', 1)[0]}
    if kind == 'OPTION':
        params = {'instFamily': symbol.rsplit('-', 3)[0]}
    item = api.one(await api.get(api.FEES, api.Auth(*credential('okx')), instType=kind, **params))
    if item.get('instType') != kind:
        raise ValueError('Unexpected OKX fee product')
    groups = [
        rates(g.get('maker'), g.get('taker'), rpiMaker=g.get('rpiMaker'))
        | {'groupId': identifier(text(g.get('groupId')))}
        for g in rows(item.get('feeGroup'))
    ]
    if len({r['groupId'] for r in groups}) != len(groups):
        raise ValueError('Duplicate fee group')
    return schedule(symbol, groups, positive='rebate', scope='instrument' if spot else 'family')
