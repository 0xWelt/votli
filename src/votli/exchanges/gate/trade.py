"""Native hedge-mode orders. Only submit the single requested REST operation."""

from dataclasses import replace
from typing import TYPE_CHECKING
from uuid import uuid4

from votli.core.errors import UnsupportedError
from votli.core.rest import Call, decimal_string, one, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.gate import market, read
from votli.exchanges.gate.client import DELIVERY, ORIGIN, Client, prefix
from votli.products.derivatives import models as dm
from votli.products.derivatives.orders import Leg, Orders
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from decimal import Decimal


def signed(value: object) -> Decimal:
    raw = decimal_string(value)
    return -number(raw[1:]) if raw.startswith('-') else number(raw)


def order(req: dm.PlaceOrder | dm.PlaceBatchOrders, leg: Leg) -> Row:
    params: Row = {
        'contract': req.symbol,
        'text': leg.client_id,
        'price': leg.price or '0',
        'tif': 'poc' if req.post_only else req.tif if leg.price else 'ioc',
        'size': ('-' if req.side == 'sell' else '') + text(leg.quantity),
        'reduce_only': req.action == 'close',
    }
    if prefix(req.symbol) == DELIVERY:
        quantity = signed(params['size'])
        if quantity % 1:
            raise ValueError('Expected whole delivery contracts')
        params['size'] = int(quantity)
    if leg.tp:
        params['tpsl_tp_trigger_price'] = leg.tp
    if leg.sl:
        params['tpsl_sl_trigger_price'] = leg.sl
    return params


def trigger_size(symbol: str, quantity: str) -> Row:
    if prefix(symbol) == DELIVERY:
        value = signed(quantity)
        if value % 1 or not value:
            raise ValueError('Expected whole delivery contracts')
        return {'size': int(value)}
    return {'amount': quantity}


def plan(req: dm.PlaceAlgoOrder, leg: Leg) -> Row:
    long = req.position_side == 'long'
    basis = req.tp_type if leg.tp else req.sl_type
    return {
        'order_type': f'plan-close-{req.position_side}-position',
        'initial': {
            'contract': req.symbol,
            **trigger_size(req.symbol, ('-' if long else '') + text(leg.quantity)),
            'price': req.tp_limit or req.sl_limit or '0',
            'tif': 'gtc' if req.has_limits else 'ioc',
            'reduce_only': True,
        },
        'trigger': {
            'strategy_type': 0,
            'price_type': 1 if basis == 'mark' else 0,
            'price': leg.tp or leg.sl,
            'rule': 1 if bool(leg.tp) == long else 2,
        },
    }


def reject(code: object) -> Ack:
    if code in (
        'INVALID_PARAM_VALUE',
        'INVALID_ARGUMENT',
        'MISSING_REQUIRED_PARAM',
        'INVALID_KEY',
        'READ_ONLY',
        'INVALID_SIGNATURE',
        'FORBIDDEN',
        'CONTRACT_NOT_FOUND',
        'RISK_LIMIT_EXCEEDED',
        'INSUFFICIENT_AVAILABLE',
        'ORDER_NOT_FOUND',
        'ORDER_FINISHED',
        'TOO_MANY_ORDERS',
        'POSITION_EMPTY',
        'ORDER_NOT_OWNED',
    ):
        return Ack('rejected', code=str(code))
    return Ack()


def direction(req: dm.Directional, current: Row, leg: Leg) -> None:
    if current.get('pos_margin_mode') != req.margin_mode:
        raise ValueError('Gate margin mode mismatch')
    size = signed(current.get('size'))
    if size and (size > 0) != (req.position_side == 'long'):
        raise ValueError('Unexpected Gate position direction')
    if (
        isinstance(req, dm.PlaceAlgoOrder)
        or (isinstance(req, dm.PlaceOrder) and req.action == 'close')
    ) and positive(leg.quantity) > abs(size):
        raise ValueError('Insufficient Gate position')


def amend_order(order: Row, leg: Leg) -> Row:
    positive(order.get('price'))
    result: Row = {}
    if leg.price:
        result['price'] = leg.price
    if leg.quantity:
        old = signed(order.get('size'))
        left = abs(signed(order.get('left')))
        new = positive(leg.quantity)
        if not old or order.get('is_close') is not False or not 0 < left <= abs(old):
            raise ValueError('Expected a live Gate limit order with an explicit size')
        if new <= abs(old) - left:
            raise ValueError('This size would cancel the remaining order')
        if order.get('is_reduce_only') is not False and new > abs(old):
            raise ValueError('Increasing reduce-only size may cancel other orders')
        result['size'] = ('-' if old < 0 else '') + leg.quantity
    return result


def amend_plan(req: dm.AmendAlgoOrder, item: Row, leg: Leg) -> Row:
    original = row(item.get('initial'))
    trigger = row(item.get('trigger'))
    updated = plan(req, leg)
    new_trigger = row(updated['trigger'])
    quantity = original.get('amount', original.get('size'))
    old = signed(str(quantity))
    if (
        item.get('order_type') != updated['order_type']
        or trigger.get('strategy_type') != 0
        or trigger.get('rule') != new_trigger['rule']
        or not old
        or (old > 0) != (req.position_side == 'short')
        or original.get('is_reduce_only', original.get('reduce_only')) is not True
        or number(original.get('price'))
        or original.get('tif') != 'ioc'
    ):
        raise ValueError('Incompatible Gate trigger order')
    return {
        'order_id': int(req.algo_id),
        'amount': row(updated['initial'])['amount'],
        'trigger_price': new_trigger['price'],
        'price_type': new_trigger['price_type'],
    }


def batch_result(
    req: dm.PlaceBatchOrders | dm.CancelOrder, legs: list[Leg], data: object
) -> list[Ack]:
    entries = rows(data)
    if len(entries) != len(legs):
        return []
    if isinstance(req, dm.CancelOrder):
        indexed = {read.order_id(item): item for item in entries}
        if set(indexed) != set(req.order_ids):
            return []
        entries = [indexed[k] for k in req.order_ids]
    # Gate documents placement results in request order. Failed legs may lack text.
    replies = []
    for entry, leg in zip(entries, legs, strict=True):
        ok = entry.get('succeeded')
        if entry.get('contract', req.symbol) != req.symbol or (
            leg.client_id and entry.get('text', leg.client_id) != leg.client_id
        ):
            return []
        if ok is False:
            replies.append(Ack('rejected', code=reject(entry.get('label')).code))
        elif ok is True and not entry.get('label'):
            if leg.client_id and (
                entry.get('text') != leg.client_id or entry.get('contract') != req.symbol
            ):
                return []
            replies.append(Ack('accepted', read.order_id(entry)))
        else:
            return []
    return replies


def changed(symbol: str, legs: list[Leg], changes: list[Row], results: list[Row]) -> list[Ack]:
    indexed = {read.order_id(r): r for r in results}
    if len(indexed) != len(results) or not indexed.keys() <= {i.order_id for i in legs}:
        return []
    replies = []
    for leg, change in zip(legs, changes, strict=True):
        item = indexed.get(text(leg.order_id), {})
        if item.get('succeeded') is False and item.get('contract', symbol) == symbol:
            replies.append(reject(item.get('label')))
        elif (
            item.get('succeeded') is True
            and not item.get('label')
            and item.get('contract') == symbol
            and item.get('status') in ('open', 'finished')
            and all(
                k not in change or signed(change[k]) == signed(item.get(k))
                for k in ('price', 'size')
            )
        ):
            replies.append(Ack('accepted', leg.order_id))
        else:
            replies.append(Ack())
    return replies


class GateOrders(Orders[dm.WriteRequest | dm.AmendBatchOrders]):
    venue = 'gate'
    instrument = staticmethod(market.instrument)
    ticker = staticmethod(market.ticker)
    api: Client
    call: Call

    @staticmethod
    def new_id() -> str:
        return 't-' + uuid4().hex[:24]

    def __init__(self, req: dm.WriteRequest | dm.AmendBatchOrders):
        super().__init__(req)
        if isinstance(req, dm.CancelAlgoOrder) and req.trailing:
            self.lookup_suffix = ' --trailing'
        if isinstance(req, dm.PlaceAlgoOrder):
            # Gate price-triggered orders have no queryable client reference.
            self.items = [replace(self.items[0], client_id=None)]

    async def prepare(self) -> None:
        req = self.req
        self.api = Client(inverse=self.symbol == 'BTC_USD', delivery=self.product == 'usdt_futures')
        mode = await read.account(self.api)
        if mode.get('position_mode') != ('single' if req.one_way else 'dual') or mode.get(
            'in_dual_mode', not req.one_way
        ) is not (not req.one_way):
            raise UnsupportedError('Gate position mode mismatch', capability='position_mode')
        if isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders, dm.PlaceAlgoOrder)):
            positions = await read.positions(self.api, self.symbol, one_way=req.one_way)
            expected = 'single' if req.one_way else 'dual_' + req.position_side
            current = one([p for p in positions if p.get('mode') == expected])
            direction(req, current, self.items[0])
        if isinstance(req, dm.CancelAlgoOrder) and req.trailing:
            await self.prepare_trail(req)
            return
        targets = []
        for item in self.items:
            if item.order_id is not None:
                detail = await read.detail(
                    self.api, self.symbol, algo=self.algo, ident=item.order_id
                )
                if detail['status'] != 'open':
                    raise ValueError('Gate order no longer open')
                if isinstance(req, dm.CancelAlgoOrder) and req.trigger and detail.get('order_type'):
                    raise ValueError('Not an independent Gate trigger')
                targets.append(detail)
        if isinstance(req, (dm.AmendOrder, dm.AmendBatchOrders)) and req.one_way:
            await self.check_net_changes(targets)
        self.call = self.request(targets)

    async def check_net_changes(self, targets: list[Row]) -> None:
        entries = [item for item in targets if item.get('is_reduce_only') is not True]
        if entries:
            position = one(await read.positions(self.api, self.symbol, one_way=True))
            size = signed(position.get('size'))
            if size and any(size * signed(target.get('size')) <= 0 for target in entries):
                raise ValueError('Gate net order direction mismatch')

    async def prepare_trail(self, req: dm.CancelAlgoOrder) -> None:
        raw = await self.api.get('autoorder/v1/trail/detail', id=req.algo_id)
        trail = read.trail_detail(raw, self.symbol, req.algo_id)
        if trail.get('status') != 'open' or trail.get('position_mode') != (
            'single' if req.one_way else 'dual'
        ):
            raise ValueError('Unexpected Gate trailing stop')
        self.call = Call(
            prefix(self.symbol) + 'autoorder/v1/trail/stop',
            method='POST',
            payload={'id': int(req.algo_id)},
        )

    def amend_call(self, req: dm.AmendOrder | dm.AmendBatchOrders, targets: list[Row]) -> Call:
        if isinstance(req, dm.AmendOrder):
            return Call(
                prefix(self.symbol) + 'orders/' + req.order_id,
                method='PUT',
                payload=amend_order(targets[0], self.items[0]),
            )
        changes = [
            {'order_id': int(text(i.order_id))} | amend_order(target, i)
            for i, target in zip(self.items, targets, strict=True)
        ]
        return Call(prefix(self.symbol) + 'batch_amend_orders', method='POST', payload=changes)

    def request(self, targets: list[Row]) -> Call:
        req = self.req
        leg = self.items[0]
        if isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders)):
            batch = isinstance(req, dm.PlaceBatchOrders)
            data = [order(req, i) for i in self.items]
            return Call(
                prefix(self.symbol) + ('batch_orders' if batch else 'orders'),
                method='POST',
                payload=data if batch else data[0],
            )
        if isinstance(req, dm.PlaceAlgoOrder):
            if isinstance(req, dm.AmendAlgoOrder):
                return Call(
                    prefix(self.symbol) + 'price_orders/amend/' + req.algo_id,
                    method='PUT',
                    payload=amend_plan(req, targets[0], leg),
                )
            return Call(prefix(self.symbol) + 'price_orders', method='POST', payload=plan(req, leg))
        if isinstance(req, (dm.AmendOrder, dm.AmendBatchOrders)):
            return self.amend_call(req, targets)
        if isinstance(req, dm.CancelOrder) and len(self.items) > 1:
            return Call(
                prefix(self.symbol) + 'batch_cancel_orders',
                method='POST',
                payload=list(req.order_ids),
            )
        return Call(
            prefix(self.symbol)
            + ('price_orders/' if self.algo else 'orders/')
            + text(leg.order_id),
            method='DELETE',
        )

    async def send(self) -> list[Ack]:
        status, raw = await self.call.send(ORIGIN, self.api.sign)
        if status not in (200, 201):
            ack = reject(row(raw).get('label')) if 400 <= status < 500 else Ack()
            return [ack] * len(self.items)
        req = self.req
        if isinstance(req, dm.AmendBatchOrders):
            return changed(self.symbol, self.items, rows(self.call.payload), rows(raw))
        if isinstance(req, (dm.PlaceBatchOrders, dm.CancelOrder)) and len(self.items) > 1:
            return batch_result(req, self.items, raw)
        if isinstance(req, dm.CancelAlgoOrder) and req.trailing:
            trail = read.trail_detail(raw, self.symbol, req.algo_id)
            if (
                status != 200
                or trail.get('status') != 'finished'
                or trail.get('status_code') != 'cancelled'
            ):
                return []
            return [Ack('accepted', req.algo_id)]
        return self.order_ack(row(raw))

    def order_ack(self, data: Row) -> list[Ack]:
        req = self.req
        leg = self.items[0]
        oid = read.order_id(data)
        if (
            (leg.order_id and leg.order_id != oid)
            or (leg.client_id and data.get('text') != leg.client_id)
            or data.get('label')
        ):
            return []
        if isinstance(req, dm.PlaceOrder) and req.action == 'close':
            size = signed(data.get('size'))
            if data.get('is_reduce_only') is not True or size != signed(order(req, leg)['size']):
                raise ValueError('Unconfirmed Gate reduction')
        if not isinstance(req, dm.PlaceAlgoOrder):
            read.scoped(data, self.symbol, algo=self.algo)
            if data.get('status') not in ('open', 'finished'):
                return []
        if isinstance(req, (dm.CancelOrder, dm.CancelAlgoOrder)) and (
            data.get('status') != 'finished' or data.get('finish_as') != 'cancelled'
        ):
            return []
        return [Ack('accepted', oid)]
