"""Match Kraken TWAP children by strategy_id on cursor-paged ClosedOrders."""

import re
from functools import cached_property
from typing import TYPE_CHECKING

from votli.core.rest import fields, one, row, rows, signed_metric, text
from votli.core.values import positive
from votli.exchanges.kraken import market, read
from votli.exchanges.kraken.client import Client, failure
from votli.products.spot import models as cash
from votli.products.strategies import Support, Twap, next_cursor, progress
from votli.products.strategy_orders import Execution


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives.models import Instrument as Contract
    from votli.products.spot.models import Instrument as Cash
    from votli.products.strategies import GetStrategies, GetStrategy, PlaceTwapOrder


def strategy_id(value: object) -> str:
    if not re.fullmatch('AS[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{6}', text(value)):
        raise ValueError('Expected one Kraken strategy ID')
    return text(value)


async def pair(symbol: str) -> tuple[str, str]:
    item = one(await market.catalog(symbol))
    if (
        item.get('altname') != symbol
        or item.get('aclass_base') != 'currency'
        or item.get('aclass_quote') != 'currency'
    ):
        raise ValueError('Kraken pair mismatch')
    base, quote = text(item.get('wsname')).split('/')
    return text(item.get('nativeKey')), '/'.join('BTC' if a == 'XBT' else a for a in (base, quote))


async def parent(api: Client, sid: str, asset: str) -> Row:
    data = await api.get('QueryStrategies', strategy_ids=sid)
    return summary(row(row(data.get('strategies')).get(sid)), sid, asset)


def summary(item: Row, sid: str, asset: str) -> Row:
    details = row(item.get('details'))
    if (
        item.get('strategy_id') != sid
        or details.get('symbol') != asset
        or details.get('asset_class') != 'forex'
        or details.get('strategy_type') != 'twap'
        or details.get('side') not in ('buy', 'sell')
    ):
        raise ValueError('Unexpected Kraken strategy')
    return {
        'strategyId': sid,
        'state': text(item.get('status')),
        'type': 'twap',
        **fields(details, 'side starttm expiretm ordertype price avg_price total_cost'),
        'fee': signed_metric(details.get('total_fee')),
        'feeAsset': asset.split('/')[1],
        **progress(details.get('volume'), details.get('filled_volume')),
    }


class KrakenStrategy(Execution):
    venue = 'kraken'
    support = Support(types=('twap',), children='cursor')

    twap = Twap(seconds=(60, 2592000), types=('limit', 'market'))

    def verify_parent(self, req: PlaceTwapOrder, current: Row) -> None:
        super().verify_parent(req, current)
        if current.get('ordertype') != req.order_type or (
            req.price is not None and positive(current.get('price')) != positive(req.price)
        ):
            raise ValueError('Kraken execution price mismatch')

    def payload(self, req: PlaceTwapOrder) -> Row:
        return {
            'strategy_type': 'twap',
            'asset_class': 'forex',
            'symbol': req.symbol,
            'side': req.side,
            'volume': req.quantity,
            'ordertype': req.order_type,
            'expiretm': '+' + str(req.duration),
            **({'price': req.price} if req.price is not None else {}),
        }

    async def check(self, req: PlaceTwapOrder, spec: Contract | Cash) -> Row:
        if not isinstance(spec, cash.Instrument):
            raise TypeError('Expected standard Kraken spot')
        order = cash.PlaceOrder(
            symbol=req.symbol,
            side=req.side,
            order_type=req.order_type,
            quantity=req.quantity,
            unit='base',
            price=req.price,
        )
        spec.validate_order(order)
        self._asset = '/'.join('BTC' if a == 'XBT' else a for a in (spec.base, spec.quote))
        if req.price is None and spec.min_notional is not None:
            key, _ = await pair(req.symbol)
            ticker = await market.ticker(req.symbol, key)
            if positive(req.quantity) * positive(ticker.get('lastPrice')) < spec.min_notional:
                raise ValueError('Below Kraken minimum order value')
        return {'priceTick': str(spec.price_tick), 'quantityStep': format(spec.step, 'f')}

    async def authorize(self, req: PlaceTwapOrder, payload: Row) -> None:
        if self.payload(req) != payload:
            raise ValueError('Changed Kraken execution request')
        status, reply = await self.client.request('AddStrategy', **payload, validate=True)
        if (
            status != 200
            or reply.get('error') != []
            or row(reply.get('result')).get('strategy_id') != ''
        ):
            raise ValueError('Kraken strategy validation failed')

    async def create(self, payload: Row) -> Row:
        status, reply = await self.client.request('AddStrategy', **payload)
        if status != 200 or reply.get('error') != []:
            ack = failure(status, reply.get('error'))
            return (
                {'status': 'unknown'}
                if reply.get('result')
                else {'status': ack.status, 'code': ack.code}
            )
        return {
            'status': 'accepted',
            'strategyId': strategy_id(row(reply.get('result')).get('strategy_id')),
        }

    active_states = ('pending', 'open')
    final_states = ('cancelled', 'expired', 'closed')
    validate_id = staticmethod(strategy_id)

    @cached_property
    def client(self) -> Client:
        return Client()

    _asset: str | None = None

    async def current(self, req: GetStrategy) -> Row:
        if self._asset is None:
            _, self._asset = await pair(req.symbol)
        return await parent(self.client, strategy_id(req.strategy_id), self._asset)

    async def stop(self, sid: str) -> Row:
        status, reply = await self.client.request('CancelStrategy', strategy_id=sid)
        if status != 200 or reply.get('error') != []:
            ack = failure(status, reply.get('error'))
            return (
                {'status': 'unknown'}
                if reply.get('result')
                else {'status': ack.status, 'code': ack.code}
            )
        if row(reply.get('result')).get('strategy_id') != sid:
            raise ValueError('Mismatched Kraken stop')
        return {'status': 'accepted', 'strategyId': sid}

    async def candidates(self, req: GetStrategies) -> tuple[list[Row], str | None]:
        _, asset = await pair(req.symbol)
        items = []
        if req.cursor is None:
            pending = await self.client.get('GetOpenStrategies', strategy_type=req.strategy_type)
            for sid, raw in row(pending.get('open')).items():
                item = row(raw)
                if row(item.get('details')).get('symbol') == asset:
                    items.append(summary(item, strategy_id(sid), asset))
        page = await self.client.get(
            'GetClosedStrategies',
            asset_class='forex',
            strategy_type=req.strategy_type,
            limit=100,
            **({'cursor': req.cursor} if req.cursor else {}),
        )
        items.extend(
            summary(item, strategy_id(item.get('strategy_id')), asset)
            for item in rows(page.get('closed'))
            if row(item.get('details')).get('symbol') == asset
        )
        return items, next_cursor(req, page.get('next_cursor'))

    async def inspect(self, req: GetStrategy) -> Row:
        sid = strategy_id(req.strategy_id)
        key, asset = await pair(req.symbol)
        api = self.client
        result = await parent(api, sid, asset)
        page = await api.get(
            'ClosedOrders', with_cursor=True, **({'cursor': req.cursor} if req.cursor else {})
        )
        children = []
        for oid, raw in row(page.get('closed')).items():
            order = row(raw)
            if order.get('strategy_id') != sid:
                continue
            info = read.parse(order, req.symbol, key, read.txid(oid))
            if (
                order.get('strategy_type') != 'twap'
                or info.get('side') != result['side']
                or info.get('quantityUnit') != 'base'
            ):
                raise ValueError('Kraken strategy child mismatch')
            children.append(
                {
                    'orderId': oid,
                    'state': info['nativeStatus'],
                    **progress(info.get('sz'), info.get('accFillSz')),
                }
            )
        cursor = row(page.get('cursor', {})).get('next')
        return result | {
            'children': children,
            'nextCursor': next_cursor(req, cursor),
            'childScope': 'closed_orders_page',
        }
