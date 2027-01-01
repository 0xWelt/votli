"""Single-book YES dollar quotes for the native Predictions V2 write routes."""

import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar, Literal, Self
from uuid import uuid4

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.rest import Call, fields, identifier, row, text
from votli.core.values import number, positive
from votli.exchanges.kalshi import client, market, read
from votli.exchanges.kalshi.auth import Session


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.native import Send


HOST = 'external-api.kalshi.com'
ROUTE = client.PATH + '/portfolio/events/orders'
TIMES = {'gtc': 'good_till_canceled', 'ioc': 'immediate_or_cancel', 'fok': 'fill_or_kill'}
CLIENT_ID = r'^[A-Za-z0-9_:+=/-]{1,64}$'


class Common(m.Write, m.Symbol, read.Account):
    unit: Literal['contract']
    expiration: int | None = Field(
        default=None,
        ge=0,
        lt=2**63,
        description='Unix seconds. Zero removes expiration on amend only.',
    )


class Terms(Common):
    side: Literal['bid', 'ask'] = Field(description='Bid buys YES, ask sells YES')
    price: str = Field(description='YES price in dollars on either side')
    quantity: str = Field(description='Total contracts including prior fills when amending')
    client_id: str | None = Field(default=None, pattern=CLIENT_ID)


class Policy(Common):
    time_in_force: Literal['gtc', 'ioc', 'fok'] = 'gtc'
    self_trade_prevention: Literal['taker_at_cross', 'maker'] = Field(
        description='taker_at_cross stops the incoming order, maker cancels the resting order'
    )
    post_only: bool = False
    reduce_only: bool = False
    cancel_on_pause: bool = False


class PlaceOrder(Terms, Policy):
    """Send a single native bid or ask on the YES book."""


class AmendOrder(Terms):
    """Amend one resting order with a new max total and YES price."""

    order_id: str
    new_client_id: str | None = Field(default=None, pattern=CLIENT_ID)


class CancelOrder(read.Account, m.Symbol, m.Write):
    """Cancel a single order or an explicit list on the same market and exchange shard."""

    execution: ClassVar[m.Execution] = 'single_or_batch'
    order_id: str | None = None
    order_ids: tuple[str, ...] | None = Field(
        default=None, min_length=2, description='Space-separated native order IDs.'
    )

    @model_validator(mode='after')
    def selected(self) -> Self:
        if (self.order_id is None) == (self.order_ids is None) or (
            self.order_ids and len(set(self.order_ids)) != len(self.order_ids)
        ):
            raise ValueError('Choose either one order or distinct order IDs')
        return self

    def targets(self) -> list[CancelOrder]:
        return [
            CancelOrder(order_id=identifier(oid), symbol=self.symbol, subaccount=self.subaccount)
            for oid in self.order_ids or ()
        ]


class DecreaseOrder(read.GetOrder, m.Write):
    """Reduce the remaining quantity of one resting event order. Keep price and side."""

    unit: Literal['contract']
    reduce_by: str | None = Field(
        default=None, description='Number of remaining contracts to remove.'
    )
    reduce_to: str | None = Field(
        default=None,
        description='New number of remaining contracts. Zero requests removal of all remaining size.',
    )

    def change(self) -> Row:
        if (self.reduce_by is None) == (self.reduce_to is None):
            raise ValueError('Choose a reduction or a target')
        count = positive(self.reduce_by) if self.reduce_by is not None else number(self.reduce_to)
        if count % Decimal('0.01'):
            raise ValueError('Use at most two fractional digits')
        return {'reduce_by' if self.reduce_by is not None else 'reduce_to': format(count, '.2f')}

    def expected(self, old: Row) -> Decimal:
        remaining = positive(old.get('remaining_count_fp'))
        target = (
            remaining - positive(self.reduce_by)
            if self.reduce_by is not None
            else number(self.reduce_to)
        )
        if not 0 <= target < remaining:
            raise ValueError('Decrease must remove some or all remaining contracts')
        return target


Action = PlaceOrder | AmendOrder | CancelOrder | DecreaseOrder


def follow(req: Action, oid: str | None) -> str:
    op = 'get-order --order-id ' + identifier(oid) if oid else 'get-order-history'
    return f'vt --venue kalshi --product prediction trade {op} --symbol {req.symbol} --subaccount {req.subaccount}'


def params(req: Terms) -> Row:
    count = positive(req.quantity)
    price = positive(req.price)
    if count % Decimal('0.01') or price % Decimal('0.0001'):
        raise ValueError('Counts and prices support two and four fractional digits')
    order: Row = {
        'ticker': req.symbol,
        'side': req.side,
        'count': format(count, '.2f'),
        'price': format(price, '.4f'),
    }
    if req.expiration is not None:
        if req.expiration != 0 and req.expiration <= time.time():
            raise ValueError('Expired timestamp')
        order['expiration_time'] = req.expiration
    if isinstance(req, PlaceOrder):
        if (
            req.time_in_force != 'gtc' and (req.post_only or req.expiration is not None)
        ) or req.expiration == 0:
            raise ValueError('Post-only and expiry require GTC')
        if req.reduce_only and req.time_in_force != 'ioc':
            raise ValueError('Reduce-only requires IOC')
        order.update(
            subaccount=req.subaccount,
            client_order_id=req.client_id or str(uuid4()),
            time_in_force=TIMES[req.time_in_force],
            self_trade_prevention_type=req.self_trade_prevention,
            post_only=req.post_only,
            reduce_only=req.reduce_only,
            cancel_order_on_pause=req.cancel_on_pause,
        )
    elif isinstance(req, AmendOrder):
        if req.client_id:
            order['client_order_id'] = req.client_id
        if req.new_client_id:
            order['updated_client_order_id'] = req.new_client_id
    return order


def check(spec: market.Instrument, req: Terms) -> None:
    price = positive(req.price)
    if spec.state != 'active' or price >= positive(spec.notional_value_dollars):
        raise ValueError('Market or price unavailable')
    expiry = datetime.fromisoformat(spec.close_time)
    if expiry.tzinfo is None or expiry <= datetime.now(UTC):
        raise ValueError('Market closed')
    if not any(
        v.maximum is not None
        and v.minimum <= price <= v.maximum
        and not (price - v.minimum) % v.tick
        for v in spec.price_ranges
    ):
        raise ValueError('Price is off tick')


async def prepare(req: Action) -> Row:
    symbol = client.ticker(req.symbol)
    oid = None if isinstance(req, PlaceOrder) else identifier(text(req.order_id))
    order: Row
    if isinstance(req, CancelOrder):
        order = {'orderId': oid}
    elif isinstance(req, DecreaseOrder):
        order = req.change()
    else:
        order = params(req)
    plan: Row = {
        'instId': symbol,
        'subaccount': req.subaccount,
        'quantityUnit': 'contract',
        'priceBasis': 'YES',
        'order': order,
        'lookup': follow(req, oid),
        'instrumentChecked': False,
    }
    if oid:
        plan['orderId'] = oid
    if not (req.submit or req.check):
        return plan
    spec = market.instrument(await market.resolve(symbol))
    if spec.exchange_index is None:
        raise ValueError('Missing exchange shard')
    if isinstance(req, DecreaseOrder):
        order['exchange_index'] = spec.exchange_index
    if isinstance(req, Terms):
        check(spec, req)
        order['exchange_index'] = spec.exchange_index
    return plan | {'exchangeIndex': spec.exchange_index, 'instrumentChecked': True}


async def resting(
    session: Session, req: CancelOrder | AmendOrder | DecreaseOrder, plan: Row
) -> Row:
    target = read.GetOrder(
        symbol=req.symbol, order_id=text(req.order_id), subaccount=req.subaccount
    )
    record = await read.lookup(session, target)
    if (
        record.get('state') != 'resting'
        or type(record.get('exchange_index')) is not int
        or record.get('exchange_index') != plan['exchangeIndex']
    ):
        raise ValueError('Order unavailable on this shard')
    if isinstance(req, AmendOrder) and (
        req.side != record.get('book_side')
        or positive(req.quantity) < number(record.get('fill_count_fp'))
        or (req.client_id and record.get('client_order_id') != req.client_id)
    ):
        raise ValueError('Amendment does not match order')
    return record


async def authorize(req: Action, plan: Row) -> Send:
    session = Session()
    old: Row = {}
    if isinstance(req, PlaceOrder):
        call = Call(ROUTE, method='POST', payload=plan['order'])
    else:
        old = await resting(session, req, plan)
        path = ROUTE + '/' + text(req.order_id)
        query: Row = {'subaccount': req.subaccount}
        if isinstance(req, CancelOrder):
            query.update(market_ticker=req.symbol, exchange_index=plan['exchangeIndex'])
            call = Call(path, query, 'DELETE')
        elif isinstance(req, DecreaseOrder):
            req.expected(old)
            call = Call(path + '/decrease', query, 'POST', plan['order'])
        else:
            call = Call(path + '/amend', query, 'POST', plan['order'])

    async def send() -> Row:
        code, raw = await call.send('https://' + HOST, session.sign)
        return receipt(req, code, row(raw), plan, old)

    return send


def failure(code: int, data: Row) -> Row:
    error = data.get('error')
    raw = row(error).get('code') if isinstance(error, dict) else None
    if not isinstance(raw, str) or not re.fullmatch('[a-zA-Z_]{1,80}', raw) or data.get('order_id'):
        return {}
    if raw in ('order_in_progress', 'order_already_exists') or code in (408, 429) or code >= 500:
        return {'status': 'unknown', 'exchangeCode': raw}
    if code in (400, 401, 403, 404, 409, 422):
        return {'status': 'rejected', 'exchangeCode': raw}
    return {}


def placement(req: PlaceOrder, item: Row) -> Row:
    filled = number(item.get('fill_count'))
    remaining = number(item.get('remaining_count'))
    total = positive(req.quantity)
    if (
        filled + remaining > total
        or (req.time_in_force != 'gtc' and remaining)
        or (req.time_in_force == 'fok' and filled != total)
    ):
        raise ValueError('Inconsistent immediate quantities')
    return {
        'status': 'partial' if 0 < filled < total else 'accepted',
        'unfilledNotResting': format(total - filled - remaining, 'f'),
    }


def receipt(req: Action, code: int, data: Row, plan: Row, old: Row) -> Row:
    if data.get('error') or code != (201 if isinstance(req, PlaceOrder) else 200):
        return failure(code, data)
    oid = identifier(text(data.get('order_id')))
    if (not isinstance(req, PlaceOrder) and oid != req.order_id) or type(
        data.get('ts_ms')
    ) is not int:
        return {}
    params = row(plan['order'])
    expected = (
        params.get('updated_client_order_id')
        or params.get('client_order_id')
        or old.get('client_order_id')
    )
    if data.get('client_order_id') and data['client_order_id'] != expected:
        return {}
    result = fields(
        data, 'fill_count remaining_count reduced_by average_fill_price average_fee_paid ts_ms'
    ) | {
        'status': 'accepted',
        'orderId': oid,
        'clientId': expected,
        'lookup': follow(req, oid),
        'quantityUnit': 'contract',
    }
    if isinstance(req, PlaceOrder):
        return result | placement(req, data)
    if isinstance(req, DecreaseOrder):
        target = req.expected(old)
        left = number(data.get('remaining_count'))
        if (
            left > target
            or left % Decimal('0.01')
            or data.get('fill_count') is not None
            or data.get('reduced_by') is not None
        ):
            return {}
        result.update(
            previousRemaining=old['remaining_count_fp'], expectedRemaining=format(target, '.2f')
        )
        if left < target:
            result.update(
                status='partial',
                warning='Less remains than expected. Verify concurrent fills and the original order.',
            )
    elif isinstance(req, CancelOrder):
        reduced = positive(data.get('reduced_by'))
        prior = positive(old.get('remaining_count_fp'))
        if reduced > prior:
            raise ValueError('Excess canceled size')
        if reduced < prior:
            result['status'] = 'partial'
    else:
        added = number(data['fill_count']) if data.get('fill_count') is not None else 0
        left = number(data['remaining_count']) if data.get('remaining_count') is not None else 0
        if added + left + number(old.get('fill_count_fp')) > positive(req.quantity):
            raise ValueError('Inconsistent amended size')
    return result
