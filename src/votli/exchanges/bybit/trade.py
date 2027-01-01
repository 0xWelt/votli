"""One Bybit V5 write per request. Acknowledgement never proves a fill."""

from dataclasses import replace
from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.core.rest import Call, identifier, one, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.bybit import market, precheck, read
from votli.exchanges.bybit.client import ORIGIN, Client, category
from votli.products.derivatives import models as dm
from votli.products.derivatives.models import side
from votli.products.derivatives.orders import Leg, Orders
from votli.products.receipts import Ack, OrderRef


if TYPE_CHECKING:
    from collections.abc import Sequence
    from decimal import Decimal

    from votli.core import models as m


def basis(value: str | None) -> str:
    return 'MarkPrice' if value == 'mark' else 'LastPrice'


def index(req: dm.Directional) -> int:
    return 0 if req.one_way else 1 if req.position_side == 'long' else 2


def direction(req: dm.PlaceAlgoOrder) -> int:
    return 1 if (req.position_side == 'long') == (req.tp is not None) else 2


def execution(data: Row, req: m.FixedProtection) -> None:
    for name, source, limit in (
        ('tp', req.tp_type, req.tp_limit),
        ('sl', req.sl_type, req.sl_limit),
    ):
        if source:
            data[name + 'TriggerBy'] = basis(source)
        if limit is not None:
            data[name + 'LimitPrice'] = limit
            data[name + 'OrderType'] = 'Limit'


def order(req: dm.PlaceOrder | dm.PlaceBatchOrders, leg: Leg) -> Row:
    data: Row = {
        'symbol': req.symbol,
        'side': req.side.title(),
        'positionIdx': index(req),
        'orderType': 'Limit' if leg.price else 'Market',
        'qty': leg.quantity,
        'orderLinkId': leg.client_id,
        'reduceOnly': req.action == 'close',
    }
    if leg.price:
        data.update(price=leg.price, timeInForce='PostOnly' if req.post_only else req.tif.upper())
    if isinstance(req, dm.PlaceOrder) and req.protect_full_position:
        if leg.tp:
            data['takeProfit'] = leg.tp
        if leg.sl:
            data['stopLoss'] = leg.sl
    elif leg.tp or leg.sl:
        data['tpslMode'] = 'Partial'
        if leg.tp:
            data.update(takeProfit=leg.tp, tpTriggerBy='LastPrice', tpOrderType='Market')
        if leg.sl:
            data.update(stopLoss=leg.sl, slTriggerBy='LastPrice', slOrderType='Market')
        if isinstance(req, dm.PlaceOrder):
            execution(data, req)
    return data


def stop(req: dm.PlaceAlgoOrder, leg: Leg) -> tuple[str, Row]:
    data: Row = {'symbol': req.symbol, 'positionIdx': index(req)}
    if leg.tp and leg.sl:
        data.update(
            tpslMode='Partial',
            takeProfit=leg.tp,
            stopLoss=leg.sl,
            tpSize=leg.quantity,
            slSize=leg.quantity,
            tpTriggerBy=basis(req.tp_type),
            slTriggerBy=basis(req.sl_type),
            tpOrderType='Market',
            slOrderType='Market',
        )
        execution(data, req)
        return 'position/trading-stop', data
    change: Row = {
        'symbol': req.symbol,
        'qty': leg.quantity,
        'triggerPrice': leg.tp or leg.sl,
        'triggerBy': basis(req.tp_type if leg.tp else req.sl_type),
    }
    if isinstance(req, dm.AmendAlgoOrder):
        return 'order/amend', change | {'orderId': leg.order_id}
    return 'order/create', data | change | {
        'orderLinkId': leg.client_id,
        'reduceOnly': True,
        **(
            {'orderType': 'Limit', 'price': req.tp_limit or req.sl_limit, 'timeInForce': 'GTC'}
            if req.has_limits
            else {'orderType': 'Market'}
        ),
        'side': side(req.position_side, opening=False).title(),
        'triggerDirection': direction(req),
    }


def rejected(code: object) -> Ack:
    # Timeout, duplicate, server faults and unrecognised responses need reconciliation.
    if type(code) is int and code in {
        10001,
        10002,
        10003,
        10004,
        10005,
        10007,
        110001,
        110003,
        110004,
        110007,
        110012,
        110017,
        110020,
        110032,
    }:
        return Ack('rejected', code=str(code))
    return Ack(code=str(code) if type(code) is int else None)


def receipt(
    leg: OrderRef, result: Row, code: object, symbol: str, *, product: str | None = None
) -> Ack:
    expected = product or category(symbol)
    if result.get('category', expected) != expected or result.get('symbol', symbol) != symbol:
        return Ack()
    if (leg.order_id and result.get('orderId') != leg.order_id) or (
        leg.client_id and result.get('orderLinkId') != leg.client_id
    ):
        return Ack()
    if type(code) is not int or code != 0:
        return rejected(code)
    return Ack('accepted', identifier(text(result.get('orderId'))), '0')


def amendment(symbol: str, leg: Leg) -> Row:
    payload: Row = {'symbol': symbol, 'orderId': leg.order_id}
    if leg.price:
        payload['price'] = leg.price
    if leg.quantity:
        payload['qty'] = leg.quantity
    return payload


async def verify_margin(client: Client, mode: str) -> None:
    config = await client.get('account/info')
    expected = 'ISOLATED_MARGIN' if mode == 'isolated' else 'REGULAR_MARGIN'
    if config.get('marginMode') != expected:
        raise UnsupportedError('Margin mode mismatch', capability='margin_mode')


async def verify_position(
    client: Client, symbol: str, idx: int, position_side: str, closing: Decimal | None
) -> None:
    positions = await read.positions(client, symbol)
    match = one(
        [i for i in positions if type(i.get('positionIdx')) is int and i.get('positionIdx') == idx]
    )
    if match.get('positionStatus') != 'Normal':
        raise ValueError('Position status unavailable')
    expected = 'Buy' if position_side == 'long' else 'Sell'
    if closing is None:
        if idx == 0 and number(match.get('size')) and match.get('side') != expected:
            raise ValueError('Opposite Bybit net position')
        if match.get('isReduceOnly') is not False:
            raise ValueError('No new exposure permitted')
    elif match.get('side') != expected or closing > positive(match.get('size')):
        raise ValueError('Position side or quantity mismatch')


class BybitOrders(Orders[dm.WriteRequest | dm.AmendBatchOrders | dm.PlaceBatchAlgoOrders]):
    venue = 'bybit'
    instrument = staticmethod(market.instrument)
    ticker = staticmethod(market.ticker)
    api: Client

    def __init__(self, req: dm.WriteRequest | dm.AmendBatchOrders | dm.PlaceBatchAlgoOrders):
        super().__init__(req)
        leg = self.items[0]
        path = 'order/create'
        if isinstance(req, dm.PlaceOrder):
            payload = order(req, leg)
        elif isinstance(req, dm.PlaceBatchOrders):
            path = 'order/create-batch'
            payload = {'request': [order(req, i) for i in self.items]}
        elif isinstance(req, dm.PlaceBatchAlgoOrders):
            path = 'order/create-batch'
            payload = {
                'request': [
                    stop(change, i)[1] for change, i in zip(req.stops(), self.items, strict=True)
                ]
            }
        elif isinstance(req, dm.PlaceAlgoOrder):
            path, payload = stop(req, leg)
            if path == 'position/trading-stop':
                self.items = [replace(leg, client_id=None)]
        elif isinstance(req, dm.AmendOrder):
            path = 'order/amend'
            payload = amendment(self.symbol, leg)
        elif isinstance(req, dm.AmendBatchOrders):
            path = 'order/amend-batch'
            payload = {'request': [amendment(self.symbol, i) for i in self.items]}
        elif isinstance(req, (dm.CancelOrder, dm.CancelAlgoOrder)):
            path = 'order/cancel'
            payload = {'symbol': self.symbol, 'orderId': leg.order_id}
            if len(self.items) > 1:
                path = 'order/cancel-batch'
                payload = {
                    'request': [{'symbol': self.symbol, 'orderId': i.order_id} for i in self.items]
                }
        else:
            raise UnsupportedError(req.operation)
        self.call = Call(
            '/v5/' + path, method='POST', payload={'category': category(self.symbol)} | payload
        )

    def preview(self, terms: Row) -> Row:
        plan = super().preview(terms)
        if isinstance(self.req, dm.PlaceBatchAlgoOrders):
            plan['orders'] = row(self.call.payload)['request']
        return plan

    async def prepare(self) -> None:
        req = self.req
        self.api = Client()
        if (await read.permissions(self.api))['canTrade'] is not True:
            raise ValueError('Bybit order permission unavailable')
        if isinstance(req, dm.Directional):
            await verify_margin(self.api, req.margin_mode)
            await self.check_position(req)
        await self.check_existing()
        if isinstance(req, dm.PlaceBatchAlgoOrders):
            await self.check()

    async def check_position(self, req: dm.Directional) -> None:
        opening = isinstance(
            req, (dm.PlaceOrder, dm.PlaceBatchOrders, dm.PlaceLadder)
        ) and req.action in ('open', 'batch')
        amount = (
            None if opening else sum((positive(item.quantity) for item in self.items), number('0'))
        )
        await verify_position(self.api, self.symbol, index(req), req.position_side, amount)

    async def estimate(self, req: dm.PlaceOrder) -> Row:
        await self.check()
        self.api, mode = await precheck.account(category(self.symbol), req.margin_mode)
        await self.check_position(req)
        return await precheck.rates(self.api, mode, row(self.call.payload))

    async def check_existing(self) -> None:
        req = self.req
        for leg in self.items:
            if not leg.order_id:
                continue
            current = await read.detail(
                self.api, self.symbol, algo=self.algo, order_id=leg.order_id
            )
            if type(current.get('positionIdx')) is not int or current.get('positionIdx') not in (
                (0,) if req.one_way else (1, 2)
            ):
                raise UnsupportedError('Bybit position mode mismatch', capability='position_mode')
            if self.algo:
                if current.get('orderStatus') != 'Untriggered' or (
                    current.get('stopOrderType') != 'Stop'
                    if isinstance(req, dm.CancelAlgoOrder) and req.trigger
                    else current.get('reduceOnly') is not True
                ):
                    raise ValueError('Expected an untriggered order of the requested kind')
                if isinstance(req, dm.AmendAlgoOrder) and (
                    current.get('stopOrderType') != 'Stop'
                    or current.get('orderType') != 'Market'
                    or current.get('side') != side(req.position_side, opening=False).title()
                    or current.get('triggerDirection') != direction(req)
                    or current.get('positionIdx') != index(req)
                ):
                    raise UnsupportedError(
                        'Only an individual closing stop can be amended',
                        capability='amend_algo_order',
                    )
            elif current.get('orderStatus') not in ('New', 'PartiallyFilled'):
                raise ValueError('Expected an active order')
            elif isinstance(req, (dm.AmendOrder, dm.AmendBatchOrders)):
                if current.get('orderType') != 'Limit' or current.get('reduceOnly') is not False:
                    raise UnsupportedError('Expected a limit entry', capability='amend_order')
                if req.one_way:
                    pos = one(await read.positions(self.api, self.symbol))
                    if (
                        type(pos.get('positionIdx')) is not int
                        or pos.get('positionIdx') != 0
                        or (number(pos.get('size')) and pos.get('side') != current.get('side'))
                    ):
                        raise ValueError('Bybit net position mismatch')
                if leg.quantity and positive(leg.quantity) <= number(current.get('cumExecQty')):
                    raise ValueError('New quantity must exceed fills')

    async def send(self) -> list[Ack]:
        return await send_orders(self.call, self.api, self.items, self.symbol)


async def send_orders(call: Call, api: Client, items: list[Leg], symbol: str) -> list[Ack]:
    status, raw = await call.send(ORIGIN, api.sign)
    if status != 200:
        return []
    data = row(raw)
    code = data.get('retCode')
    if type(code) is not int or code != 0:
        return [] if data.get('result') else [rejected(code)] * len(items)
    if len(items) > 1:
        return batch_receipts(data, items, symbol, category(symbol))
    result = row(data.get('result'))
    if call.path == '/v5/position/trading-stop':
        return [Ack('accepted', code='0')] if not result else []
    return [receipt(items[0], result, code, symbol)]


def batch_receipts(data: Row, items: Sequence[OrderRef], symbol: str, product: str) -> list[Ack]:
    result = row(data.get('result'))
    if result.get('category', product) != product:
        return []
    entries = rows(result.get('list'))
    details = rows(row(data.get('retExtInfo')).get('list'))
    if len(entries) != len(details) or len(entries) != len(items):
        return []
    return [
        receipt(leg, item, extra.get('code'), symbol, product=product)
        for leg, item, extra in zip(items, entries, details, strict=True)
    ]
