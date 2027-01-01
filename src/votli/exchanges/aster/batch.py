"""Ordinary Aster futures batches, signed as one compact JSON form value."""

from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import Field

from votli.core import models as m
from votli.core.rest import json_body, one, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.aster import auth, market, read, trade
from votli.products.native import batch_result


if TYPE_CHECKING:
    from votli.products.native import Send


class PlaceBatchOrders(m.Write, m.Symbol, auth.Auth):
    """Place up to five orders sharing a contract, direction and policy."""

    execution: ClassVar[m.Execution] = 'native_batch'
    order_type: Literal['limit', 'market']
    side: Literal['buy', 'sell']
    position_side: Literal['long', 'short', 'both']
    time_in_force: Literal['gtc', 'ioc', 'gtx', 'hidden'] | None = None
    reduce_only: bool = False
    unit: Literal['base']
    order: tuple[tuple[str, ...], ...] = Field(
        min_length=2,
        max_length=5,
        description='Repeat PRICE SIZE [CLIENT_ID] for limits or SIZE [CLIENT_ID] for markets.',
    )

    def legs(self) -> list[trade.PlaceOrder]:
        count = 2 if self.order_type == 'limit' else 1
        shared = self.model_dump(exclude={'order', 'submit', 'check'})
        result = []
        for fields in self.order:
            if len(fields) not in (count, count + 1):
                raise ValueError('Expected one size, optional client ID and a price for limits')
            result.append(
                trade.PlaceOrder(
                    **shared,
                    price=fields[0] if count == 2 else None,
                    quantity=fields[count - 1],
                    client_id=fields[-1] if len(fields) > count else None,
                )
            )
        return result


def lookup(req: auth.Auth, symbol: str, ref: str) -> str:
    return f'vt --venue aster --product usdt_perpetual trade get-order --symbol {symbol} --address {req.address} --signer {req.signer} {ref}'


async def prepare(req: PlaceBatchOrders) -> Row:
    legs = req.legs()
    orders = [trade.params(leg, cash=False) for leg in legs]
    clients = [text(order['newClientOrderId']) for order in orders]
    if len(set(clients)) != len(clients):
        raise ValueError('Duplicate client order ID')
    if req.check or req.submit:
        spec = await market.instrument(req.symbol, product='usdt_perpetual')
        for leg, order in zip(legs, orders, strict=True):
            trade.validate(spec, leg, order)
    return {
        'instId': req.symbol,
        'address': req.address,
        'signer': req.signer,
        'quantityUnit': 'base',
        'orders': orders,
        'instrumentChecked': req.check or req.submit,
        'lookups': [lookup(req, req.symbol, '--client-id=' + client) for client in clients],
        'warning': 'One non-atomic futures batch. Check each fill, position and remaining exposure. Do not repeat the batch.',
    }


async def check_position(
    scope: auth.Signatures,
    symbol: str,
    position: str,
    side: str,
    closing: Decimal | None,
    opened: list[Row],
) -> None:
    mode = row(await auth.private(scope.fresh(), 'positionSide/dual', cash=False))
    scope.request.check_scope(mode)
    if mode.get('dualSidePosition') is not (position != 'BOTH'):
        raise ValueError('Unexpected Aster position mode')
    if closing == 0:
        return
    items = await read.exposures(scope.fresh(), symbol)
    amount = Decimal(text(one([i for i in items if i['positionSide'] == position])['positionAmt']))
    if not amount or (amount > 0) != (side == 'SELL'):
        raise ValueError('Unexpected closing direction')
    available = abs(amount)
    if closing is None:  # Native close-all also consumes any unreserved exposure.
        closing = available
    for item in opened:
        if item['positionSide'] == position and item['side'] == side:
            if item.get('closePosition') not in (False, None):
                raise ValueError('Conflicting close-all order')
            available -= positive(item['origQty']) - number(item['executedQty'])
    if closing > available:
        raise ValueError('Insufficient unreserved Aster position')


def report(req: PlaceBatchOrders, orders: list[Row], status: int, raw: object) -> Row:
    if status != 200:
        return {}
    replies = rows(raw)
    if len(replies) != len(orders):
        return {}
    results = []
    seen = set()
    for leg, params, reply in zip(req.legs(), orders, replies, strict=True):
        client = params['newClientOrderId']
        leg.check_scope(reply)
        if (
            type(reply.get('code')) is int
            and reply['code'] in (-2010, -2018, -2019, -2022, -4164, -4227)
            and not reply.keys() & {'clientOrderId', 'orderId', 'status'}
        ):
            outcome: Row = {'status': 'rejected', 'exchangeCode': reply['code']}
        else:
            try:
                outcome = trade.receipt(leg, params, status, reply, cash=False)
            except ValueError:
                outcome = {}
        oid = outcome.get('orderId')
        if oid is not None and oid in seen:
            return {}
        seen.add(oid)
        results.append({'clientOrderId': client, 'status': 'unknown'} | outcome)
    return batch_result(results)


async def authorize(req: PlaceBatchOrders, plan: Row) -> Send:
    orders = rows(plan['orders'])
    scope = auth.Signatures(req)
    opened = await read.pending(scope.fresh(), req.symbol, cash=False)
    if {item['newClientOrderId'] for item in orders} & {item['clientOrderId'] for item in opened}:
        raise ValueError('Aster client ID already open')
    closing = req.reduce_only or (req.position_side, req.side) in {
        ('long', 'sell'),
        ('short', 'buy'),
    }
    total = sum((positive(item['quantity']) for item in orders), Decimal(0))
    await check_position(
        scope,
        req.symbol,
        req.position_side.upper(),
        req.side.upper(),
        total if closing else Decimal(0),
        opened,
    )
    signed = auth.authorize(
        scope.write(), 'POST', 'batchOrders', {'batchOrders': json_body(orders)}, cash=False
    )

    async def send() -> Row:
        code, raw = await signed.send()
        return report(req, orders, code, raw)

    return send
