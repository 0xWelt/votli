"""MEXC native orders. Resolve existing leverage or position IDs before a single write."""

from dataclasses import replace

from votli import models as m
from votli.cex.common import Row, number, positive
from votli.cex.mexc import market, plans, read, stops
from votli.cex.mexc.client import Client
from votli.cex.mexc.settings import active_mode, current, levels
from votli.cex.orders import Ack, Leg, Orders
from votli.cex.rest import decimal_string, one, row, rows, text
from votli.cex.runtime import UnsupportedError, emit, order_id


def order(req: m.PlaceOrder | m.PlaceBatchOrders, leg: Leg) -> Row:
    kind = (
        5
        if isinstance(req, m.PlaceOrder) and req.order_type == 'market'
        else 2
        if req.post_only
        else {'gtc': 1, 'ioc': 3, 'fok': 4}[req.tif]
    )
    data: Row = {
        'symbol': req.symbol,
        'vol': leg.quantity,
        'price': leg.price or '0',
        'side': {
            ('buy', 'long'): 1,
            ('buy', 'short'): 2,
            ('sell', 'short'): 3,
            ('sell', 'long'): 4,
        }[(req.side, req.position_side)],
        'type': kind,
        'openType': 1 if req.margin_mode == 'isolated' else 2,
        'positionMode': 2 if req.one_way else 1,
        'externalOid': leg.client_id,
    }
    if req.one_way:
        data['reduceOnly'] = req.action == 'close'
    if leg.tp and isinstance(req, m.PlaceOrder):
        data.update(takeProfitPrice=leg.tp, profitTrend=2 if req.tp_type == 'mark' else 1)
    if leg.sl and isinstance(req, m.PlaceOrder):
        data.update(stopLossPrice=leg.sl, lossTrend=2 if req.sl_type == 'mark' else 1)
    return data


def rejection(raw: Row, status: int) -> Ack:
    code = raw.get('code')
    if (
        status < 500
        and raw.get('success') is False
        and code
        in (
            2001,
            2002,
            2003,
            2004,
            2005,
            2006,
            2007,
            2008,
            2009,
            2011,
            2015,
            2021,
            2022,
            2028,
            2029,
            2030,
        )
    ):
        return Ack('rejected', code=str(code))
    return Ack()


def cancel_results(items: list[Leg], raw: object) -> list[Ack]:
    entries = rows(raw)
    indexed = {order_id(str(r.get('orderId'))): r.get('errorCode') for r in entries}
    if len(indexed) != len(entries) or not indexed.keys() <= {i.order_id for i in items}:
        return []
    results = []
    for leg in items:
        code = indexed.get(text(leg.order_id))
        if type(code) is int and code == 0:
            results.append(Ack('accepted', leg.order_id, '0'))
        elif code in (2040, 2041):
            results.append(Ack('rejected', code=str(code)))
        else:
            results.append(Ack())
    return results


async def opening_leverage(api: Client, req: m.PlaceOrder | m.PlaceBatchOrders) -> int:
    direction = 1 if req.position_side == 'long' else 2
    kind = 1 if req.margin_mode == 'isolated' else 2
    leverage = current(await levels(api, req.symbol), direction, kind)
    if req.one_way:
        for pos in await read.positions(api, req.symbol):
            if pos.get('positionType') != direction and number(decimal_string(pos.get('holdVol'))):
                raise ValueError('Opposing MEXC net position')
    return leverage


class MEXCOrders(Orders):
    venue = 'mexc'
    instrument = staticmethod(market.instrument)
    ticker = staticmethod(market.ticker)
    api: Client
    payload: object

    def __init__(self, req: m.WriteRequest):
        super().__init__(req)
        if isinstance(req, m.PlaceAlgoOrder):
            # Position plans do not accept an external order ID.
            self.items[0] = replace(self.items[0], client_id=None)

    def preview(self, terms: Row) -> Row:
        plan = super().preview(terms)
        if isinstance(self.req, m.PlaceAlgoOrder):
            plan['scope'] = 'tp_sl'
            plan['nativeOrder'] = stops.prices(self.req, self.items[0])
        if isinstance(self.req, m.CancelAlgoOrder):
            plan['scope'] = (
                'trailing' if self.req.trailing else 'trigger' if self.req.trigger else 'tp_sl'
            )
        if isinstance(self.req, m.PlaceOrder):
            plan['nativeOrder'] = order(self.req, self.items[0])
            if self.req.action == 'open':
                plan['leverageSource'] = 'existing_position_settings'
        return plan

    async def prepare(self) -> None:
        api = self.api = Client()
        req = self.req
        if await active_mode(api) != req.position_mode:
            raise ValueError('MEXC position mode mismatch')
        if isinstance(req, m.PlaceOrder):
            self.payload = await self.placing(req)
            emit(venue=self.venue, action=req.operation, change=self.payload, instId=self.symbol)
            return
        if isinstance(req, m.PlaceAlgoOrder):
            self.payload = await stops.prepare(
                api, req, self.items[0], await read.positions(api, self.symbol)
            )
            emit(venue=self.venue, action=req.operation, instId=self.symbol, change=self.payload)
            return
        if isinstance(req, m.CancelAlgoOrder):
            await self.cancel_strategy(api, req)
            return
        if not isinstance(req, (m.CancelOrder, m.AmendOrder)):
            raise UnsupportedError(req.operation)
        for leg in self.items:
            item = await read.detail(api, self.symbol, leg.order_id)
            if item.get('state') != 2 or item.get('positionMode') != (2 if req.one_way else 1):
                raise ValueError('Expected an active MEXC order in the requested mode')
        if isinstance(req, m.CancelOrder):
            self.payload = [int(oid) for oid in req.order_ids]
        else:
            if item.get('orderType') != 1 or positive(req.quantity) <= number(
                decimal_string(item.get('dealVol'))
            ):
                raise ValueError('Invalid limit order amendment')
            self.payload = {'orderId': int(req.order_id), 'price': req.price, 'vol': req.quantity}

    async def cancel_strategy(self, api: Client, req: m.CancelAlgoOrder) -> None:
        if req.trailing:
            self.lookup_suffix = ' --trailing'
            result = await plans.trailing(api, self.symbol, algo_id=req.algo_id, pending=True)
            entry = one(rows(result['data']))
            if type(entry.get('positionMode')) is not int or entry.get('positionMode') != (
                2 if req.one_way else 1
            ):
                raise ValueError('Unexpected trailing position mode')
            self.payload = {'symbol': self.symbol, 'trackOrderId': int(req.algo_id)}
        elif req.trigger:
            self.lookup_suffix = ' --trigger'
            self.payload = await plans.cancel(
                api, self.symbol, req.algo_id, 2 if req.one_way else 1
            )
        else:
            await stops.detail(api, self.symbol, req.algo_id, pending=True)
            self.payload = [{'symbol': self.symbol, 'stopPlanOrderId': int(req.algo_id)}]

    async def placing(self, req: m.PlaceOrder) -> Row:
        data = order(req, self.items[0])
        if req.action == 'open':
            data['leverage'] = await opening_leverage(self.api, req)
        else:
            pos = await self.closing_position(req)
            data['positionId'] = int(order_id(str(pos.get('positionId'))))
        return data

    async def closing_position(self, req: m.PlaceOrder) -> Row:
        direction = 1 if req.position_side == 'long' else 2
        kind = 1 if req.margin_mode == 'isolated' else 2
        items = await read.positions(self.api, self.symbol)
        pos = one(
            [i for i in items if i.get('positionType') == direction and i.get('openType') == kind]
        )
        if any(type(pos.get(k)) is not int for k in ('state', 'positionType', 'openType')):
            raise ValueError('Invalid MEXC position state')
        available = positive(decimal_string(pos.get('holdVol'))) - number(
            decimal_string(pos.get('frozenVol'))
        )
        if pos.get('state') != 1 or positive(req.quantity) > available:
            raise ValueError('Insufficient MEXC position')
        return pos

    async def send(self) -> list[Ack]:
        req = self.req
        paths: dict[type[m.Request], str] = {
            m.PlaceOrder: 'order/create',
            m.CancelOrder: 'order/cancel',
            m.AmendOrder: 'order/change_limit_order',
            m.CancelAlgoOrder: 'stoporder/cancel',
            m.PlaceAlgoOrder: 'stoporder/place',
            m.AmendAlgoOrder: 'stoporder/change_plan_price',
        }
        path = (
            'trackorder/cancel'
            if isinstance(req, m.CancelAlgoOrder) and req.trailing
            else 'planorder/cancel'
            if isinstance(req, m.CancelAlgoOrder) and req.trigger
            else paths[type(req)]
        )
        status, raw = await self.api.contract(path, self.payload)
        data = row(raw)
        if (
            status != 200
            or data.get('success') is not True
            or type(data.get('code')) is not int
            or data.get('code') != 0
        ):
            return [rejection(data, status)] * len(self.items)
        if isinstance(req, (m.AmendAlgoOrder, m.CancelAlgoOrder)):
            return [Ack('accepted', req.algo_id, '0')] if data.get('data') is None else []
        if isinstance(req, m.CancelOrder):
            return cancel_results(self.items, data.get('data'))
        if isinstance(req, m.AmendOrder):
            return (
                [Ack('accepted', req.order_id, '0')]
                if str(data.get('data')) == req.order_id
                else []
            )
        if isinstance(req, m.PlaceAlgoOrder):
            return [stops.placement(data.get('data'), self.symbol)]
        return self.order_receipt(row(data.get('data')))

    def order_receipt(self, item: Row) -> list[Ack]:
        if (
            item.get('externalOid', self.items[0].client_id) != self.items[0].client_id
            or item.get('symbol', self.symbol) != self.symbol
        ):
            return []
        return [Ack('accepted', order_id(str(item.get('orderId'))), '0')]
