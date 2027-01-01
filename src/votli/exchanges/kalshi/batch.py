"""Kalshi batch requests use the unscoped write bucket and report per-order outcomes."""

import time
from typing import TYPE_CHECKING, ClassVar

from pydantic import Field

from votli.core.rest import Call, row, rows, text
from votli.core.values import Row, number
from votli.exchanges.kalshi import client, market, read, trade
from votli.exchanges.kalshi.auth import Session
from votli.products.native import batch_result


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.products.native import Send


ROUTE = trade.ROUTE + '/batched'


def positive_int(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError('Invalid Kalshi budget')
    return value


async def budget(session: Session, method: str, count: int) -> None:
    prices = await client.get('/account/endpoint_costs')
    default = positive_int(prices.get('default_cost'))
    rates = [
        positive_int(entry.get('cost'))
        for entry in rows(prices.get('endpoint_costs'))
        if entry.get('method') == method and entry.get('path') == ROUTE
    ]
    if len(rates) > 1:
        raise ValueError('Conflicting Kalshi endpoint costs')
    cost = rates[0] if rates else default
    write = row((await session.get('/account/limits')).get('write'))
    maximum = max(20, positive_int(write.get('refill_rate')) // default)
    if count > maximum or cost * count > positive_int(write.get('bucket_capacity')):
        raise ValueError('Batch exceeds account tier or write capacity')


async def prepare_cancel(req: trade.CancelOrder) -> Row:
    symbol = client.ticker(req.symbol)
    targets = req.targets()
    plan: Row = {
        'instId': symbol,
        'subaccount': req.subaccount,
        'quantityUnit': 'contract',
        'orderIds': req.order_ids,
        'instrumentChecked': False,
        'lookups': [trade.follow(i, i.order_id) for i in targets],
        'warning': 'Check fills and reduced amounts for each ID after cancellation. The batch can partially succeed.',
    }
    if req.check or req.submit:
        spec = market.instrument(await market.resolve(symbol))
        if spec.exchange_index is None:
            raise ValueError('Missing exchange shard')
        plan.update(instrumentChecked=True, exchangeIndex=spec.exchange_index)
    return plan


def rejection(item: Row) -> Row:
    code = text(row(item.get('error')).get('code'))
    if code in {
        'invalid_order',
        'invalid_parameters',
        'invalid_price',
        'invalid_order_size',
        'insufficient_balance',
        'too_many_open_orders',
        'exceeded_order_group_contracts_limit',
        'EXPIRED_TIMESTAMP',
        'not_found',
        'market_not_found',
        'order_group_not_found',
        'insufficient_shard_balance',
        'fill_or_kill_insufficient_resting_volume',
        'market_inactive',
        'trading_is_paused',
        'exchange_is_paused',
        'DECREASE_POSITION_ONLY',
        'TRADING_BLOCKED',
        'permission_denied',
        'subaccount_is_restricted_by_API_key',
        'too_many_orders_in_batch',
        'subaccount_out_of_range',
        'missing_parameters',
    }:
        return {'status': 'rejected', 'exchangeCode': code}
    return {}


def entries(code: int, reply: object, count: int, expected: int) -> list[object]:
    data = row(reply)
    if code != expected:
        if code in (400, 401, 403) and 'orders' not in data and rejection(data):
            return [data] * count
        raise ValueError('Unverified batch status')
    items = data.get('orders')
    if data.get('error') or not isinstance(items, list) or len(items) != count:
        raise ValueError('Incomplete batch')
    return items


def cancel_result(target: trade.CancelOrder, old: Row, item: Row, *, whole: bool) -> Row:
    if whole:
        return rejection(item)
    if item.get('order_id') != target.order_id or (
        item.get('client_order_id') is not None
        and item['client_order_id'] != old.get('client_order_id')
    ):
        return {}
    if item.get('error') is not None:
        return (
            rejection(item)
            if not number(item.get('reduced_by')) and item.get('ts_ms') is None
            else {}
        )
    return trade.receipt(target, 200, item, {'order': {}}, old)


async def cancel(req: trade.CancelOrder, plan: Row) -> Send:
    session = Session()
    targets = req.targets()
    await budget(session, 'DELETE', len(targets))
    records = [await trade.resting(session, target, plan) for target in targets]
    body = [
        {
            'order_id': target.order_id,
            'market_ticker': target.symbol,
            'subaccount': req.subaccount,
            'exchange_index': plan['exchangeIndex'],
        }
        for target in targets
    ]
    call = Call(ROUTE, method='DELETE', payload={'orders': body})

    async def send() -> Row:
        code, reply = await call.send('https://' + trade.HOST, session.sign)
        items = entries(code, reply, len(targets), 200)
        results = []
        for target, old, item in zip(targets, records, items, strict=True):
            result: Row = {'orderId': target.order_id, 'status': 'unknown'}
            try:
                result.update(cancel_result(target, old, row(item), whole=code != 200))
            except ValueError:
                pass
            results.append(result)
        return batch_result(results)

    return send


class PlaceBatchOrders(trade.Policy):
    """Place native event bids and asks in order on one market and subaccount."""

    execution: ClassVar[m.Execution] = 'native_batch'
    order: tuple[tuple[str, ...], ...] = Field(
        min_length=2,
        description='Repeat SIDE YES_PRICE COUNT [CLIENT_ID]. Use bid or ask on both sides of the YES book.',
    )

    def legs(self) -> list[trade.PlaceOrder]:
        shared = self.model_dump(exclude={'order', 'submit', 'check'})
        result = []
        for fields in self.order:
            if len(fields) not in (3, 4):
                raise ValueError('Specify side, YES price, count and optional client ID')
            result.append(
                trade.PlaceOrder.model_validate(
                    shared
                    | {
                        'side': fields[0],
                        'price': fields[1],
                        'quantity': fields[2],
                        'client_id': fields[3] if len(fields) == 4 else None,
                    }
                )
            )
        return result


async def prepare(req: PlaceBatchOrders) -> Row:
    symbol = client.ticker(req.symbol)
    legs = req.legs()
    orders = [trade.params(leg) for leg in legs]
    if len({item['client_order_id'] for item in orders}) != len(orders):
        raise ValueError('Duplicate client ID')
    plan: Row = {
        'instId': symbol,
        'subaccount': req.subaccount,
        'orders': orders,
        'priceBasis': 'YES',
        'quantityUnit': 'contract',
        'instrumentChecked': False,
        'lookups': [
            {'clientId': item['client_order_id'], 'lookup': trade.follow(leg, None)}
            for leg, item in zip(legs, orders, strict=True)
        ],
        'warning': 'One sequential batch. Check every client ID against orders and fills. A successful request may contain rejections or partial matches.',
    }
    if req.check or req.submit:
        spec = market.instrument(await market.resolve(symbol))
        if spec.exchange_index is None:
            raise ValueError('Missing exchange shard')
        for leg, item in zip(legs, orders, strict=True):
            trade.check(spec, leg)
            item['exchange_index'] = spec.exchange_index
        plan.update(exchangeIndex=spec.exchange_index, instrumentChecked=True)
    return plan


def place_result(leg: trade.PlaceOrder, params: Row, item: Row) -> Row:
    if item.get('client_order_id') not in (None, params['client_order_id']):
        return {}
    if item.get('error') is not None:
        if any(
            item.get(key) is not None
            for key in ('order_id', 'fill_count', 'remaining_count', 'ts_ms')
        ):
            return {}
        return rejection(item)
    if item.get('client_order_id') != params['client_order_id']:
        return {}
    return trade.receipt(leg, 201, item, {'order': params}, {})


async def place(req: PlaceBatchOrders, plan: Row) -> Send:
    session = Session()
    legs = req.legs()
    orders = rows(plan['orders'])
    await budget(session, 'POST', len(orders))
    query = read.GetOpenOrders(symbol=req.symbol, subaccount=req.subaccount, limit=1000)
    page = await read.listing(session, query)
    clients = {item['client_order_id'] for item in orders}
    if page.get('nextCursor') or any(
        item.get('exchange_index') != plan['exchangeIndex']
        or item.get('client_order_id') in clients
        for item in rows(page['data'])
    ):
        raise ValueError('Conflicting or incomplete open orders')
    if req.expiration is not None and req.expiration <= time.time():
        raise ValueError('Batch expired during preflight')
    call = Call(ROUTE, method='POST', payload={'orders': orders})

    async def send() -> Row:
        code, reply = await call.send('https://' + trade.HOST, session.sign)
        items = entries(code, reply, len(orders), 201)
        results = []
        seen = set()
        for leg, params, item in zip(legs, orders, items, strict=True):
            result: Row = {'clientId': params['client_order_id'], 'status': 'unknown'}
            try:
                result.update(place_result(leg, params, row(item)))
            except ValueError:
                pass
            if 'orderId' in result:
                if result['orderId'] in seen:
                    return {}
                seen.add(result['orderId'])
            results.append(result)
        return batch_result(results)

    return send
