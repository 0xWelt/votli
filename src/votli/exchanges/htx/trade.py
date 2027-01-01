"""V5 futures orders with optional native trigger prices."""

import secrets

from votli.core.errors import UnsupportedError
from votli.core.rest import decimal_string, one, row, rows
from votli.core.values import Row, number, positive
from votli.exchanges.htx import market, read
from votli.exchanges.htx.client import Client
from votli.products.derivatives import models as dm
from votli.products.derivatives.models import side
from votli.products.derivatives.orders import Leg, Orders
from votli.products.receipts import Ack, order_id


def payload(req: dm.PlaceOrder | dm.PlaceBatchOrders, leg: Leg) -> Row:
    single = req if isinstance(req, dm.PlaceOrder) else None
    kind = single.order_type if single else 'limit'
    data: Row = {
        'contract_code': req.symbol,
        'side': req.side,
        'margin_mode': req.margin_mode,
        'position_side': 'both' if req.one_way else req.position_side,
        'type': 'post_only' if req.post_only else kind,
        'client_order_id': leg.client_id,
        'volume': leg.quantity,
    }
    if leg.price:
        data['price'] = leg.price
        if not req.post_only:
            data['time_in_force'] = req.tif
    if req.one_way:
        data['reduce_only'] = int(req.action == 'close') if single else False
    for name, trigger, source, price in (
        ('tp', leg.tp, single.tp_type if single else 'last', single.tp_limit if single else None),
        ('sl', leg.sl, single.sl_type if single else 'last', single.sl_limit if single else None),
    ):
        if trigger:
            data['price_protect'] = False
            data[name + '_trigger_price'] = trigger
            data[name + '_trigger_price_type'] = 'market' if source == 'mark' else 'last'
            data[name + '_type'] = 'limit' if price else 'market'
            if price:
                data[name + '_order_price'] = price
    return data


def protection(req: dm.PlaceAlgoOrder, leg: Leg) -> Row:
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


async def check_position(
    api: Client, req: dm.PlaceOrder | dm.PlaceAlgoOrder | dm.PlaceBatchOrders
) -> None:
    items = await read.scoped(api, 'trade/position/opens', req.symbol)
    expected = 'buy' if req.position_side == 'long' else 'sell'
    selected = [i for i in items if i.get('margin_mode') == req.margin_mode]
    target = 'both' if req.one_way else req.position_side
    if isinstance(req, dm.PlaceBatchOrders) or req.action == 'open':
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


def reject(status: int, code: object) -> Ack:
    if status < 500 and type(code) is int and code in (1052, 1066, 1067):
        return Ack('rejected', code=str(code))
    return Ack()


def receipt(item: Row, symbol: str, client: str | None, oid: str | None = None) -> Ack:
    if item.get('contract_code', symbol) != symbol:
        return Ack()
    code = item.get('code', 200)
    if type(code) is not int or code != 200:
        return Ack() if item.get('order_id') else reject(200, code)
    actual = order_id(decimal_string(item.get('order_id')))
    if (oid and actual != oid) or (
        not oid and decimal_string(item.get('client_order_id')) != client
    ):
        return Ack()
    return Ack('accepted', actual, '200')


async def batch(api: Client, symbol: str, entries: list[Row]) -> list[Ack]:
    ids = [read.client_id(decimal_string(i['client_order_id'])) for i in entries]
    expected = set(ids)
    status, reply = await api.request('/v5/trade/batch_orders', entries)
    code = reply.get('code')
    if status != 200 or type(code) is not int or code != 200:
        return [Ack() if reply.get('data') else reject(status, code)] * len(ids)
    results: dict[str, Ack] = {}
    for item in rows(reply.get('data')):
        client = decimal_string(item.get('client_order_id'))
        if client not in expected or client in results:
            raise ValueError('Inconsistent HTX batch receipt')
        results[client] = receipt(item, symbol, client) if 'code' in item else Ack()
    return [results.get(client, Ack()) for client in ids]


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
        if isinstance(self.req, dm.PlaceOrder):
            plan.update(nativeOrder=payload(self.req, self.items[0]), orderCeilingChecked=False)
        if isinstance(self.req, dm.PlaceBatchOrders):
            plan.update(
                nativeOrders=[payload(self.req, leg) for leg in self.items],
                orderCeilingChecked=False,
                batchLimitChecked=False,
            )
        if isinstance(self.req, dm.PlaceAlgoOrder):
            plan.update(nativeOrder=protection(self.req, self.items[0]), orderCeilingChecked=False)
        if isinstance(self.req, dm.CancelAlgoOrder):
            plan['scope'] = read.kind(self.req)
        return plan

    async def prepare(self) -> None:
        self.api = Client()
        req = self.req
        if await read.active_mode(self.api) != req.position_mode:
            raise ValueError('HTX position mode mismatch')
        if isinstance(req, dm.PlaceBatchOrders):
            if req.one_way:
                await check_position(self.api, req)
            self.entries = [payload(req, leg) for leg in self.items]
        elif isinstance(req, dm.PlaceOrder):
            if req.one_way or req.action == 'close':
                await check_position(self.api, req)
            self.data = payload(req, self.items[0])
        elif isinstance(req, dm.PlaceAlgoOrder):
            await check_position(self.api, req)
            self.data = protection(req, self.items[0])
            self.lookup_suffix = ' --algo-type ' + str(self.data['type'])
        elif isinstance(req, dm.CancelAlgoOrder):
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
        elif isinstance(req, dm.CancelOrder):
            for oid in req.order_ids:
                item = await read.detail(self.api, req.symbol, oid)
                if item.get('state') not in ('new', 'partially_filled') or item.get(
                    'position_side'
                ) not in (('both',) if req.one_way else ('long', 'short')):
                    raise ValueError('Expected a matching open order')
            self.data = {
                'contract_code': req.symbol,
                'order_id': req.order_ids[0] if len(req.order_ids) == 1 else list(req.order_ids),
            }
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

    async def cancel_many(self, ids: tuple[str, ...]) -> list[Ack]:
        status, reply = await self.api.request('/v5/trade/cancel_batch_orders', self.data)
        if status != 200 or type(reply.get('code')) is not int or reply.get('code') != 200:
            return []
        results: dict[str, Ack] = {}
        for item in rows(reply.get('data')):
            oid = order_id(decimal_string(item.get('order_id')))
            if (
                oid not in ids
                or oid in results
                or item.get('contract_code', self.symbol) != self.symbol
            ):
                return []
            code = item.get('code')
            results[oid] = (
                Ack('accepted', oid, '200')
                if type(code) is int and code == 200
                else reject(status, code)
            )
        return [results.get(oid, Ack()) for oid in ids]

    async def send(self) -> list[Ack]:
        if isinstance(self.req, dm.CancelOrder) and len(self.req.order_ids) > 1:
            return await self.cancel_many(self.req.order_ids)
        if isinstance(self.req, dm.PlaceBatchOrders):
            return await batch(self.api, self.symbol, self.entries)
        if isinstance(self.req, dm.CancelAlgoOrder):
            return [await self.cancel_strategy(self.req.algo_id)]
        if isinstance(self.req, dm.PlaceAlgoOrder):
            return [await submit_strategy(self.api, self.data)]
        cancel = isinstance(self.req, dm.CancelOrder)
        path = '/v5/trade/cancel_order' if cancel else '/v5/trade/order'
        status, reply = await self.api.request(path, self.data)
        code = reply.get('code')
        if status != 200 or type(code) is not int or code != 200:
            return [Ack() if reply.get('data') else reject(status, code)]
        leg = self.items[0]
        return [receipt(row(reply.get('data')), self.symbol, leg.client_id, leg.order_id)]
