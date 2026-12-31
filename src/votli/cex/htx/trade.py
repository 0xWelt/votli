"""One V5 futures order with optional native trigger prices."""

import secrets

from votli import models as m
from votli.cex.common import Row, number, positive, side
from votli.cex.htx import market, read
from votli.cex.htx.client import Client
from votli.cex.orders import Ack, Leg, Orders
from votli.cex.rest import decimal_string, one, row, rows
from votli.cex.runtime import UnsupportedError, order_id


def payload(req: m.PlaceOrder, leg: Leg) -> Row:
    data: Row = {
        'contract_code': req.symbol,
        'side': req.side,
        'margin_mode': req.margin_mode,
        'position_side': 'both' if req.one_way else req.position_side,
        'type': 'post_only' if req.post_only else req.order_type,
        'client_order_id': leg.client_id,
        'volume': leg.quantity,
    }
    if leg.price:
        data['price'] = leg.price
        if not req.post_only:
            data['time_in_force'] = req.tif
    if req.one_way:
        data['reduce_only'] = int(req.action == 'close')
    for name, trigger, source, price in (
        ('tp', leg.tp, req.tp_type, req.tp_limit),
        ('sl', leg.sl, req.sl_type, req.sl_limit),
    ):
        if trigger:
            data['price_protect'] = False
            data[name + '_trigger_price'] = trigger
            data[name + '_trigger_price_type'] = 'market' if source == 'mark' else 'last'
            data[name + '_type'] = 'limit' if price else 'market'
            if price:
                data[name + '_order_price'] = price
    return data


def protection(req: m.PlaceAlgoOrder, leg: Leg) -> Row:
    family = 'tp' if leg.tp else 'sl'
    price = req.tp_limit or req.sl_limit
    data: Row = {
        'type': family,
        'algo_client_order_id': leg.client_id,
        'contract_code': req.symbol,
        'position_side': 'both' if req.one_way else req.position_side,
        'side': side(req.position_side, opening=False),
        'margin_mode': req.margin_mode,
        'volume': leg.quantity,
        family + '_type': 'limit' if price else 'market',
        family + '_trigger_price': leg.tp or leg.sl,
        # Unlike attached stops on /trade/order, /algo/order spells this source "mark".
        family + '_trigger_price_type': req.tp_type or req.sl_type or 'last',
    }
    if price:
        data[family + '_order_price'] = price
    return data


async def submit_strategy(api: Client, data: Row) -> Ack:
    status, reply = await api.request('/v5/algo/order', data)
    code = reply.get('code')
    if status != 200 or type(code) is not int or code != 200:
        if status < 500 and type(code) is int and code in (1066, 1067):
            return Ack('rejected', code=str(code))
        return Ack()
    item = one(rows(reply.get('data')))
    if (
        str(item.get('algo_client_order_id')) != data['algo_client_order_id']
        or item.get('contract_code', data['contract_code']) != data['contract_code']
        or item.get('type', data['type']) != data['type']
        or item.get('code', 200) != 200
    ):
        return Ack()
    return Ack('accepted', order_id(decimal_string(item.get('algo_id'))), '200')


async def check_position(api: Client, req: m.PlaceOrder | m.PlaceAlgoOrder) -> None:
    items = await read.scoped(api, 'trade/position/opens', req.symbol)
    expected = 'buy' if req.position_side == 'long' else 'sell'
    selected = [i for i in items if i.get('margin_mode') == req.margin_mode]
    target = 'both' if req.one_way else req.position_side
    if req.action == 'open':
        if any(
            i.get('position_side') != 'both'
            or (number(decimal_string(i.get('volume'))) and i.get('direction') != expected)
            for i in selected
        ):
            raise ValueError('Conflicting HTX net position')
        return
    pos = one([i for i in selected if i.get('position_side') == target])
    if pos.get('direction') != expected or positive(req.quantity) > number(
        decimal_string(pos.get('available'))
    ):
        raise ValueError('Insufficient HTX position')


class HTXOrders(Orders):
    venue = 'htx'
    instrument = staticmethod(market.instrument)
    ticker = staticmethod(market.ticker)
    api: Client
    data: Row

    @staticmethod
    def new_id() -> str:
        return str(secrets.randbelow(9223372036854775807) + 1)

    def preview(self, terms: Row) -> Row:
        plan = super().preview(terms)
        if isinstance(self.req, m.PlaceOrder):
            plan.update(nativeOrder=payload(self.req, self.items[0]), orderCeilingChecked=False)
        if isinstance(self.req, m.PlaceAlgoOrder):
            plan.update(nativeOrder=protection(self.req, self.items[0]), orderCeilingChecked=False)
        if isinstance(self.req, m.CancelAlgoOrder):
            plan['scope'] = read.kind(self.req)
        return plan

    async def prepare(self) -> None:
        self.api = Client()
        req = self.req
        if await read.active_mode(self.api) != req.position_mode:
            raise ValueError('HTX position mode mismatch')
        if isinstance(req, m.PlaceOrder):
            if req.one_way or req.action == 'close':
                await check_position(self.api, req)
            self.data = payload(req, self.items[0])
        elif isinstance(req, m.PlaceAlgoOrder):
            await check_position(self.api, req)
            self.data = protection(req, self.items[0])
            self.lookup_suffix = ' --algo-type ' + str(self.data['type'])
        elif isinstance(req, m.CancelAlgoOrder):
            strategy = await read.strategy(self.api, req)
            if strategy.get('state') != 'active' or strategy.get('position_side') not in (
                ('both',) if req.one_way else ('long', 'short')
            ):
                raise ValueError('Expected an active HTX strategy in the selected position mode')
            self.lookup_suffix = (
                ' --trailing'
                if req.trailing
                else ' --trigger'
                if req.trigger
                else f' --algo-type {req.algo_type}'
            )
            self.data = {'contract_code': req.symbol, 'algo_id': req.algo_id}
        elif isinstance(req, m.CancelOrder):
            oid = req.order_ids[0]
            item = await read.detail(self.api, req.symbol, oid)
            if item.get('state') not in ('new', 'partially_filled') or item.get(
                'position_side'
            ) not in (('both',) if req.one_way else ('long', 'short')):
                raise ValueError('Expected a matching open order')
            self.data = {'contract_code': req.symbol, 'order_id': oid}
        else:
            raise UnsupportedError(req.operation)

    async def cancel_strategy(self, algo_id: str) -> Ack:
        status, reply = await self.api.request('/v5/algo/cancel_orders', [self.data])
        if status != 200 or type(reply.get('code')) is not int or reply.get('code') != 200:
            return Ack()
        item = one(rows(reply.get('data')))
        if (
            type(item.get('code')) is not int
            or item.get('code') != 200
            or str(item.get('algo_id')) != algo_id
            or item.get('contract_code', self.symbol) != self.symbol
        ):
            return Ack()
        return Ack('accepted', algo_id, '200')

    async def send(self) -> list[Ack]:
        if isinstance(self.req, m.CancelAlgoOrder):
            return [await self.cancel_strategy(self.req.algo_id)]
        if isinstance(self.req, m.PlaceAlgoOrder):
            return [await submit_strategy(self.api, self.data)]
        cancel = isinstance(self.req, m.CancelOrder)
        path = '/v5/trade/cancel_order' if cancel else '/v5/trade/order'
        status, reply = await self.api.request(path, self.data)
        if status != 200 or reply.get('code') != 200:
            if status < 500 and reply.get('code') in (1066, 1067):
                return [Ack('rejected', code=str(reply['code']))]
            return [Ack()]
        item = row(reply.get('data'))
        oid = order_id(decimal_string(item.get('order_id')))
        leg = self.items[0]
        if (
            (cancel and leg.order_id != oid)
            or (not cancel and str(item.get('client_order_id')) != leg.client_id)
            or item.get('contract_code', self.symbol) != self.symbol
        ):
            return [Ack()]
        return [Ack('accepted', oid, '200')]
