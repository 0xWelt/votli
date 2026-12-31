"""Classic account and order queries. Expose only selected scalar fields."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.common import number
from votli.cex.fees import rates, schedule
from votli.cex.kucoin.client import Client
from votli.cex.rest import decimal_string, fields, one, recent_limit, row, rows, text
from votli.cex.runtime import UnsupportedError


if TYPE_CHECKING:
    from votli.cex.common import Row

ORDER = 'id symbol type side price size dealSize positionSide marginMode clientOid isActive cancelExist status reduceOnly leverage stop stopPriceType stopPrice triggerStopUpPrice triggerStopDownPrice createdAt updatedAt'
POSITION = 'symbol positionSide currentQty isOpen crossMode avgEntryPrice markPrice unrealisedPnl liquidationPrice leverage realLeverage posMargin currentTimestamp'
FILL = 'symbol tradeId orderId side price size fee feeCurrency feeRate liquidity tradeTime createdAt positionSide'


async def permissions() -> Row:
    data = row(await Client(spot=True).get('/api/v1/user/api-key'))
    flags = text(data.get('permission')).split(',')
    return {
        'authenticated': True,
        'canTrade': 'Futures' in flags,
        'canTradeSpot': 'Spot' in flags,
        'canRead': 'General' in flags,
    }


async def fees(symbol: str, *, spot: bool) -> Row:
    reply = await Client(spot=spot).get(
        '/api/v1/trade-fees', **({'symbols': symbol} if spot else {'symbol': symbol})
    )
    data = one(rows(reply)) if spot else row(reply)
    if data.get('symbol') != symbol:
        raise ValueError('Fee symbol mismatch')
    return schedule(symbol, [rates(data.get('makerFeeRate'), data.get('takerFeeRate'))])


async def max_size(req: m.GetMaxOrderSize) -> Row:
    item = row(
        await Client().get(
            '/api/v2/getMaxOpenSize', symbol=req.symbol, price=req.price, leverage=req.leverage
        )
    )
    if item.get('symbol') != req.symbol:
        raise ValueError('KuCoin opening size mismatch')
    return {
        'price': req.price,
        'leverage': req.leverage,
        **{
            key: format(number(decimal_string(item.get(key))), 'f')
            for key in ('maxBuyOpenSize', 'maxSellOpenSize')
        },
    }


async def positions(api: Client, symbol: str) -> list[Row]:
    items = rows(await api.get('/api/v2/position', symbol=symbol))
    if any(i.get('symbol') != symbol for i in items):
        raise ValueError('KuCoin position mismatch')
    return items


async def detail(api: Client, symbol: str, oid: str | None, client: str | None = None) -> Row:
    reply = (
        await api.get('/api/v1/orders/' + oid)
        if oid
        else await api.get('/api/v1/orders/byClientOid', clientOid=text(client))
    )
    item = row(reply)
    if (
        item.get('symbol') != symbol
        or (oid and item.get('id') != oid)
        or (client and item.get('clientOid') != client)
    ):
        raise ValueError('KuCoin order mismatch')
    return item


async def query(api: Client, req: m.ReadRequest, *, settle: str = 'USDT') -> Row:
    if isinstance(req, m.GetBalance):
        item = row(await api.get('/api/v1/account-overview', currency=settle))
        if item.get('currency') != settle:
            raise ValueError('Unexpected settlement currency')
        return {
            'data': [
                fields(
                    item,
                    'currency accountEquity unrealisedPNL marginBalance positionMargin orderMargin frozenFunds availableBalance',
                )
            ]
        }
    if isinstance(req, m.GetPositions):
        return {'data': [fields(i, POSITION) for i in await positions(api, req.symbol)]}
    if isinstance(req, m.GetOrder):
        return {'data': [fields(await detail(api, req.symbol, req.order_id, req.client_id), ORDER)]}
    if not isinstance(req, (m.GetFills, m.GetOpenOrders, m.GetOpenAlgoOrders)):
        raise UnsupportedError(req.operation)
    limit = recent_limit(req.limit, 100)
    params: Row = {'symbol': req.symbol, 'currentPage': 1, 'pageSize': limit}
    if isinstance(req, m.GetOpenOrders):
        params['status'] = 'active'
    path = (
        'orders'
        if isinstance(req, m.GetOpenOrders)
        else 'stopOrders'
        if isinstance(req, m.GetOpenAlgoOrders)
        else 'fills'
    )
    page = row(await api.get('/api/v1/' + path, **params))
    items = rows(page.get('items'))
    if len(items) > limit or any(i.get('symbol') != req.symbol for i in items):
        raise ValueError('Unexpected KuCoin activity')
    return {
        'data': [fields(i, FILL if path == 'fills' else ORDER) for i in items],
        'scope': path,
        'possiblyTruncated': len(items) == limit or page.get('totalNum', len(items)) != len(items),
    }
