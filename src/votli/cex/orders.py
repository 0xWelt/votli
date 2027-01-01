"""Shared validation and lifecycle for native orders. One intent, one write."""

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar
from uuid import uuid4

from votli.auth.terminal import require_terminal
from votli.cex.expiry import active
from votli.cex.products import trade_prefix
from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.events import emit, receipt_exit
from votli.core.values import Row, positive
from votli.products.derivatives import models as dm
from votli.products.derivatives.models import side


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from decimal import Decimal

type Write = (
    dm.PlaceOrder
    | dm.PlaceBatchOrders
    | dm.AmendOrder
    | dm.PlaceBatchAlgoOrders
    | dm.AmendBatchOrders
    | dm.CancelOrder
    | dm.PlaceAlgoOrder
    | dm.CancelAlgoOrder
)


def amount(value: object) -> str:
    return format(positive(value), 'f')


@dataclass(frozen=True)
class Leg:
    quantity: str | None = None
    price: str | None = None
    tp: str | None = None
    sl: str | None = None
    order_id: str | None = None
    client_id: str | None = None

    def reference(self, *, algo: bool) -> Row:
        if self.client_id and self.order_id:
            return {'previousOrdId': self.order_id, 'clOrdId': self.client_id}
        if self.order_id:
            return {'algoId' if algo else 'ordId': self.order_id}
        if self.client_id:
            return {'algoClOrdId' if algo else 'clOrdId': self.client_id}
        return {}

    def check_prices(
        self,
        position: str,
        last: Decimal,
        mark: Decimal,
        *,
        tp_type: str | None = None,
        sl_type: str | None = None,
    ) -> None:
        for level, kind, up in (
            (self.tp, tp_type, position == 'long'),
            (self.sl, sl_type, position == 'short'),
        ):
            if level is None:
                continue
            price = positive(level)
            reference = mark if kind == 'mark' else last
            if (up and price <= reference) or (not up and price >= reference):
                raise ValueError('Invalid take-profit or stop-loss direction')

    def check_size(
        self, spec: dm.Instrument, *, market: bool, close: bool, reference: Decimal
    ) -> None:
        for price in (self.price, self.tp, self.sl):
            if price is not None and positive(price) % spec.price_tick:
                raise ValueError('Price does not match tick size')
        if self.quantity is None:
            return
        qty = positive(self.quantity)
        minimum = spec.market_min if market else spec.minimum
        maximum = spec.market_max if market else spec.limit_max
        step = spec.market_step if market else spec.step
        # Some venues disclose neither order ceiling in their public instrument data.
        if maximum is None and (spec.limit_max is not None or spec.market_max is not None):
            raise ValueError('Order type has no verified size rules')
        if (
            not minimum
            or not step
            or qty < minimum
            or (maximum is not None and qty > maximum)
            or qty % step
        ):
            raise ValueError('Quantity outside native bounds or step')
        notional = qty * (spec.contract_size or 1) * (1 if spec.inverse else reference)
        if not close and spec.min_notional and notional < spec.min_notional:
            raise ValueError('Below native minimum notional')


def legs(req: Write, new_id: Callable[[], str]) -> list[Leg]:
    if isinstance(req, dm.CancelOrder):
        if not req.order_ids or len(set(req.order_ids)) != len(req.order_ids):
            raise ValueError('Expected distinct order IDs')
        return [Leg(order_id=value) for value in req.order_ids]
    if isinstance(req, dm.CancelAlgoOrder):
        return [Leg(order_id=req.algo_id)]
    if isinstance(req, (dm.PlaceBatchAlgoOrders, dm.AmendBatchOrders)):
        changes = req.stops() if isinstance(req, dm.PlaceBatchAlgoOrders) else req.changes()
        return [legs(change, new_id)[0] for change in changes]
    if isinstance(req, dm.AmendOrder):
        if req.quantity is None and req.price is None:
            raise ValueError('Specify price or new total quantity')
        return [
            Leg(
                quantity=amount(req.quantity) if req.quantity is not None else None,
                price=amount(req.price) if req.price is not None else None,
                order_id=req.order_id,
            )
        ]
    if isinstance(req, dm.PlaceBatchOrders):
        if len(req.order) < 2 or any(len(v) not in (2, 4) for v in req.order):
            raise ValueError('Expected at least two PRICE QUANTITY [TP SL] rows')
        return [
            Leg(
                quantity=amount(v[1]),
                price=amount(v[0]),
                tp=amount(v[2]) if len(v) == 4 else None,
                sl=amount(v[3]) if len(v) == 4 else None,
                client_id=new_id(),
            )
            for v in req.order
        ]
    algo = isinstance(req, dm.PlaceAlgoOrder)
    if algo and (
        (req.tp is None and req.sl is None)
        or (req.tp is None and req.tp_type)
        or (req.sl is None and req.sl_type)
    ):
        raise ValueError('Expected a price for each stop')
    return [
        Leg(
            quantity=amount(req.quantity),
            price=amount(req.price)
            if isinstance(req, dm.PlaceOrder) and req.price is not None
            else None,
            tp=amount(req.tp) if req.tp is not None else None,
            sl=amount(req.sl) if req.sl is not None else None,
            order_id=req.algo_id if isinstance(req, dm.AmendAlgoOrder) else None,
            client_id=None if isinstance(req, dm.AmendAlgoOrder) else new_id(),
        )
    ]


@dataclass(frozen=True)
class Ack:
    status: str = 'unknown'
    order_id: str | None = None
    code: str | None = None
    amend_id: str | None = None


def report_orders(
    items: list[Leg],
    acks: list[Ack],
    *,
    venue: str,
    product: str,
    action: str,
    symbol: str,
    algo: bool = False,
    client_lookup: bool = True,
    lookup_suffix: str = '',
) -> int:
    if len(acks) != len(items):
        acks = [Ack()] * len(items)
    ids = [a.order_id for a in acks if a.order_id]
    if len(set(ids)) != len(ids):
        acks = [Ack()] * len(items)
    states = {ack.status for ack in acks}
    status = 'unknown' if 'unknown' in states else acks[0].status if len(states) == 1 else 'partial'
    results = []
    for leg, ack in zip(items, acks, strict=True):
        ref = leg.reference(algo=algo)
        if product == 'spot' and leg.order_id and leg.client_id:
            ref['originalLookup'] = (
                f'{trade_prefix(venue, product)} get-order --symbol {symbol} --order-id {leg.order_id}'
            )
        if ack.order_id:
            ref['algoId' if algo else 'ordId'] = ack.order_id
        if ack.code is not None:
            ref['code'] = ack.code
        if ack.status in ('accepted', 'unknown'):
            prefix = trade_prefix(venue, product) + ' '
            which = 'algo-' if algo else ''
            oid = ack.order_id or (None if leg.client_id else leg.order_id)
            if oid or (leg.client_id and client_lookup):
                option = 'id' if algo else 'order-id'
                flag = option if oid else 'client-id'
                ref['lookup'] = (
                    f'{prefix}get-{which}order --symbol {symbol} --{which}{flag} {oid or leg.client_id}{lookup_suffix}'
                )
            else:
                ref['lookup'] = f'{prefix}get-open-{which}orders --symbol {symbol}'
                if not client_lookup:
                    ref['fillsLookup'] = f'{prefix}get-fills --symbol {symbol}'
        results.append(ref | {'status': ack.status})
    emit(
        venue=venue,
        action=action,
        instId=symbol,
        status=status,
        results=results,
        warning='Check order status, fills, positions and protection before further action. Never automatically retry.',
    )
    return receipt_exit(status)


class Orders[T: dm.WriteRequest | dm.AmendBatchOrders | dm.PlaceBatchAlgoOrders = dm.WriteRequest](
    ABC
):
    product: ClassVar[str] = 'usdt_perpetual'
    expires_at: int | None = None
    lookup_suffix: str = ''
    client_lookup: ClassVar[bool] = True
    venue: ClassVar[str]
    instrument: ClassVar[Callable[[str], Awaitable[dm.Instrument]]]
    ticker: ClassVar[Callable[[str], Awaitable[Row]]]

    def __init__(self, req: T):
        if isinstance(req, dm.PlaceLadder):
            raise UnsupportedError('Native ladder unavailable')
        self.req = req
        self.symbol = req.symbol
        self.algo = isinstance(
            req, (dm.PlaceAlgoOrder, dm.PlaceBatchAlgoOrders, dm.CancelAlgoOrder)
        )
        self.items = legs(req, self.new_id)
        if isinstance(req, (dm.PlaceBatchOrders, dm.PlaceBatchAlgoOrders)):
            clients = {leg.client_id for leg in self.items}
            if not all(clients) or len(clients) != len(self.items):
                raise ValueError('Expected distinct client IDs for batch entries')
        for item in self.items:
            if item.price and isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders)):
                price = positive(item.price)
                item.check_prices(req.position_side, price, price)

    @staticmethod
    def new_id() -> str:
        return uuid4().hex

    def preview(self, terms: Row) -> Row:
        req = self.req
        orders = []
        for leg in self.items:
            entry = leg.reference(algo=self.algo) | {'instId': self.symbol}
            if isinstance(req, dm.CancelAlgoOrder) and req.trailing:
                entry['ordType'] = 'trail'
            if isinstance(req, dm.Directional):
                entry.update(
                    posSide=req.position_side,
                    tdMode=req.margin_mode,
                    side=side(req.position_side, opening=req.action in ('open', 'batch')),
                )
            if isinstance(req, dm.PlaceAlgoOrder):
                entry['ordType'] = 'oco' if leg.tp and leg.sl else 'conditional'
                if leg.tp:
                    entry['tpTriggerPxType'] = req.tp_type or 'last'
                if leg.sl:
                    entry['slTriggerPxType'] = req.sl_type or 'last'
            elif isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders)):
                entry['ordType'] = 'limit' if leg.price else 'market'
            for name, value in [
                ('sz', leg.quantity),
                ('px', leg.price),
                ('tpTriggerPx', leg.tp),
                ('slTriggerPx', leg.sl),
            ]:
                if value is not None:
                    entry[name] = value
            if isinstance(req, m.FixedProtection):
                entry.update(
                    {
                        key: value
                        for key, value in (
                            ('tpTriggerPxType', req.tp_type),
                            ('slTriggerPxType', req.sl_type),
                            ('tpOrdPx', req.tp_limit),
                            ('slOrdPx', req.sl_limit),
                        )
                        if value is not None
                    }
                )
            orders.append(entry)
        result: Row = {
            'venue': self.venue,
            'action': req.action,
            'instId': self.symbol,
            'status': 'preview',
            'environment': 'live' if req.submit else 'public' if req.check else 'offline',
            'productChecked': bool(terms),
            'terms': terms,
            'count': len(orders),
            'warning': 'Verify fills and protection separately. Acknowledgement is not a fill.',
        }
        self.add_warning(result)
        result['order' if len(orders) == 1 else 'orders'] = (
            orders[0] if len(orders) == 1 else orders
        )
        return result

    def add_warning(self, result: Row) -> None:
        req = self.req
        if isinstance(req, dm.PlaceBatchAlgoOrders):
            result.update(
                protectionVerified=False,
                linked=False,
                warning='Independent reduce-only conditions. No sibling cancellation. Verify each order separately.',
            )
        if isinstance(req, dm.AmendBatchOrders):
            result['warning'] = (
                'New totals include prior fills. Amendments can lose queue priority and succeed independently.'
            )
        if req.action in ('open', 'batch'):
            protection = [
                'tp_sl' if i.tp and i.sl else 'tp' if i.tp else 'sl' if i.sl else 'none'
                for i in self.items
            ]
            result['attachedProtection'] = protection
            if 'none' in protection:
                result['warning'] = 'Unprotected entry. Verify fills and remaining risk.'

    async def check(self) -> Row:
        spec = await type(self).instrument(self.symbol)
        tick = await type(self).ticker(self.symbol)
        return self.check_terms(spec, tick)

    def check_stops(self, req: dm.PlaceBatchAlgoOrders, spec: dm.Instrument, tick: Row) -> Row:
        last = positive(tick.get('lastPrice'))
        mark = positive(tick.get('markPrice'))
        for change, item in zip(req.stops(), self.items, strict=True):
            item.check_size(spec, market=not change.has_limits, close=True, reference=last)
            item.check_prices(
                req.position_side, last, mark, tp_type=change.tp_type, sl_type=change.sl_type
            )
            for price in (change.tp_limit, change.sl_limit):
                if price is not None and positive(price) % spec.price_tick:
                    raise ValueError('Off-grid conditional limit price')
        return {'instrument': spec.model_dump(mode='json'), 'ticker': tick}

    def check_terms(self, spec: dm.Instrument, tick: Row) -> Row:
        self.expires_at = spec.expires_at
        if isinstance(self.req, dm.PlaceBatchAlgoOrders):
            return self.check_stops(self.req, spec, tick)
        last = positive(tick.get('lastPrice'))
        mark = positive(tick.get('markPrice'))
        req = self.req
        if isinstance(req, (dm.PlaceOrder, dm.PlaceAlgoOrder)):
            for limit in (req.tp_limit, req.sl_limit):
                if limit is not None:
                    if positive(limit) % spec.price_tick:
                        raise ValueError('Protection execution price does not match tick size')
                    if spec.limit_max is not None and positive(req.quantity) > spec.limit_max:
                        raise ValueError('Protection exceeds limit order maximum')
        for leg in self.items:
            price = positive(leg.price) if leg.price else last
            leg.check_size(
                spec,
                market=not req.limit_only
                if isinstance(req, dm.PlaceAlgoOrder)
                else not leg.price and not isinstance(req, (dm.AmendOrder, dm.AmendBatchOrders)),
                close=req.action not in ('open', 'batch'),
                reference=price,
            )
            if isinstance(req, dm.PlaceAlgoOrder) or (
                isinstance(req, dm.PlaceOrder) and req.order_type == 'market'
            ):
                leg.check_prices(
                    req.position_side, last, mark, tp_type=req.tp_type, sl_type=req.sl_type
                )
        return {'instrument': spec.model_dump(mode='json'), 'ticker': tick}

    @abstractmethod
    async def prepare(self) -> None: ...

    @abstractmethod
    async def send(self) -> list[Ack]: ...

    def report(self, acks: list[Ack]) -> int:
        return report_orders(
            self.items,
            acks,
            venue=self.venue,
            product=self.product,
            action=self.req.action,
            symbol=self.symbol,
            algo=self.algo,
            client_lookup=self.client_lookup,
            lookup_suffix=self.lookup_suffix,
        )

    async def run(self) -> int:
        if not self.req.submit:
            emit(**self.preview(await self.check() if self.req.check else {}))
            return 0
        try:
            require_terminal()
            emit(**self.preview(await self.check()))
            await self.prepare()
            if self.expires_at is not None:
                active(self.expires_at)
            require_terminal()
        except (
            ValueError,
            RejectedError,
            OSError,
            KeyboardInterrupt,
            EOFError,
            asyncio.CancelledError,
        ):
            emit(
                venue=self.venue,
                action=self.req.action,
                instId=self.symbol,
                status='not_sent',
                results=[i.reference(algo=self.algo) | {'status': 'not_sent'} for i in self.items],
            )
            raise
        try:
            acks = await self.send()
        except asyncio.CancelledError:
            self.report([])
            raise
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            ArithmeticError,
            OSError,
            KeyboardInterrupt,
            EOFError,
        ):
            acks = []
        return self.report(acks)
