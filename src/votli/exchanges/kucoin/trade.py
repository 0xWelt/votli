"""Native futures orders, with optional attached conditional closes in one request."""

from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.core.rest import Call, decimal_string, one, text
from votli.core.values import Row, number, positive
from votli.exchanges.kucoin import market, read
from votli.exchanges.kucoin.client import Client
from votli.exchanges.kucoin.settings import margin, mode
from votli.products.derivatives import models as dm
from votli.products.derivatives.models import side
from votli.products.derivatives.orders import Leg, Orders
from votli.products.derivatives.trigger import CheckedTrigger


if TYPE_CHECKING:
    from votli.products.receipts import Ack


def order(req: dm.PlaceOrder | dm.PlaceBatchOrders, leg: Leg) -> Row:
    size = positive(leg.quantity)
    if size % 1:
        raise ValueError('Expected whole KuCoin contracts')
    data: Row = {
        'symbol': req.symbol,
        'side': req.side,
        'type': req.order_type if isinstance(req, dm.PlaceOrder) else 'limit',
        'size': int(size),
        'clientOid': leg.client_id,
        'positionSide': 'BOTH' if req.one_way else req.position_side.upper(),
        'marginMode': req.margin_mode.upper(),
    }
    if req.leverage is not None:
        data['leverage'] = int(positive(req.leverage))
    if req.one_way:
        data['reduceOnly'] = req.action == 'close'
    if leg.price:
        data.update(price=leg.price, timeInForce=req.tif.upper(), postOnly=req.post_only)
    if isinstance(req, dm.PlaceOrder) and (leg.tp or leg.sl):
        tp_type, sl_type = req.tp_type or 'last', req.sl_type or 'last'
        data['stopPriceType'] = 'MP' if (tp_type if leg.tp else sl_type) == 'mark' else 'TP'
        up, down = (leg.tp, leg.sl) if req.position_side == 'long' else (leg.sl, leg.tp)
        if up:
            data['triggerStopUpPrice'] = up
        if down:
            data['triggerStopDownPrice'] = down
    return data


def condition(direction: str, price: object, basis: str | None) -> Row:
    return {
        'stop': direction,
        'stopPrice': format(positive(price), 'f'),
        'stopPriceType': 'MP' if basis == 'mark' else 'TP',
    }


def protection(req: dm.PlaceAlgoOrder, leg: Leg) -> Row:
    size = positive(leg.quantity)
    if size % 1:
        raise ValueError('Expected whole KuCoin contracts')
    limit = req.tp_limit or req.sl_limit
    up = (leg.tp is not None) == (req.position_side == 'long')
    payload: Row = {
        'symbol': req.symbol,
        'side': side(req.position_side, opening=False),
        'type': 'limit' if limit else 'market',
        'size': int(size),
        'clientOid': leg.client_id,
        'positionSide': 'BOTH' if req.one_way else req.position_side.upper(),
        'marginMode': req.margin_mode.upper(),
    }
    if req.one_way:
        payload['reduceOnly'] = True
    if limit:
        payload.update(price=limit, timeInForce='GTC')
    return payload | condition('up' if up else 'down', leg.tp or leg.sl, req.tp_type or req.sl_type)


def position_size(req: dm.Directional | dm.ClosePosition, items: list[Row]) -> Decimal:
    target = 'BOTH' if req.one_way else req.position_side.upper()
    allowed = ('BOTH',) if req.one_way else ('LONG', 'SHORT')
    sides = [i.get('positionSide') for i in items]
    if any(s not in allowed for s in sides) or len(set(sides)) != len(items):
        raise ValueError('Unexpected KuCoin position side')
    relevant = [i for i in items if i.get('positionSide') == target]
    if not relevant:
        return Decimal(0)
    item = one(relevant)
    qty = decimal_string(item.get('currentQty'))
    size = number(qty.removeprefix('-'))
    if not size and item.get('isOpen') is False:
        return size
    if (
        not size
        or size % 1
        or item.get('isOpen') is not True
        or item.get('crossMode') is not (req.margin_mode == 'cross')
        or (req.one_way and qty.startswith('-') != (req.position_side == 'short'))
    ):
        raise ValueError('KuCoin position does not match the request')
    return size


def check_position(
    req: dm.PlaceOrder | dm.PlaceAlgoOrder | dm.PlaceBatchOrders, items: list[Row]
) -> None:
    size = position_size(req, items)
    if (
        not isinstance(req, dm.PlaceBatchOrders)
        and req.action != 'open'
        and positive(req.quantity) > size
    ):
        raise ValueError('Insufficient KuCoin position')


class KuCoinOrders(Orders):
    venue = 'kucoin'
    instrument = staticmethod(market.instrument)
    ticker = staticmethod(market.ticker)
    api: Client
    call: Call

    def preview(self, terms: Row) -> Row:
        result = super().preview(terms)
        if isinstance(self.req, dm.PlaceOrder):
            result['nativeOrder'] = order(self.req, self.items[0])
        elif isinstance(self.req, dm.PlaceBatchOrders):
            result['nativeOrders'] = [order(self.req, leg) for leg in self.items]
        elif isinstance(self.req, dm.PlaceAlgoOrder):
            result['nativeOrder'] = protection(self.req, self.items[0])
        return result

    async def prepare(self) -> None:
        self.api = Client()
        req = self.req
        if await mode(self.api) != req.position_mode:
            raise ValueError('KuCoin position mode mismatch')
        if isinstance(req, (dm.CancelOrder, dm.CancelAlgoOrder)):
            strategy = isinstance(req, dm.CancelAlgoOrder)
            oid = req.algo_id if isinstance(req, dm.CancelAlgoOrder) else req.order_ids[0]
            item = await read.detail(self.api, self.symbol, oid, strategy=strategy)
            if strategy and (
                item.get('stopTriggered') is not False or item.get('cancelExist') is not False
            ):
                raise ValueError('Cannot verify untriggered KuCoin stop')
            if item.get('isActive') is not True or item.get('positionSide') not in (
                ('BOTH',) if req.one_way else ('LONG', 'SHORT')
            ):
                raise ValueError('Expected an active order in the selected mode')
            self.call = Call('/api/v1/orders/' + oid, method='DELETE')
            return
        if not isinstance(req, (dm.PlaceOrder, dm.PlaceAlgoOrder, dm.PlaceBatchOrders)):
            raise UnsupportedError(req.operation)
        if await margin(self.api, self.symbol) != req.margin_mode:
            raise ValueError('KuCoin margin mode mismatch')
        if req.one_way or req.action not in ('open', 'batch'):
            check_position(req, await read.positions(self.api, self.symbol))
        if isinstance(req, dm.PlaceBatchOrders):
            self.call = Call(
                '/api/v1/orders/multi',
                method='POST',
                payload=[order(req, leg) for leg in self.items],
            )
            return
        if isinstance(req, dm.PlaceAlgoOrder):
            self.call = Call(
                '/api/v1/orders', method='POST', payload=protection(req, self.items[0])
            )
            return
        path = '/api/v1/st-orders' if req.tp or req.sl else '/api/v1/orders'
        self.call = Call(path, method='POST', payload=order(req, self.items[0]))

    async def send(self) -> list[Ack]:
        if isinstance(self.req, dm.PlaceBatchOrders):
            return await self.api.batch(
                self.call, self.symbol, [text(i.client_id) for i in self.items]
            )
        leg = self.items[0]
        return [
            await self.api.write(self.call, self.symbol, client=leg.client_id, oid=leg.order_id)
        ]


class NativeBatchStops(Orders[dm.PlaceBatchAlgoOrders]):
    venue = 'kucoin'
    instrument = staticmethod(market.instrument)
    ticker = staticmethod(market.ticker)

    def __init__(self, req: dm.PlaceBatchAlgoOrders):
        super().__init__(req)
        self.entries = [
            protection(change, item) for change, item in zip(req.stops(), self.items, strict=True)
        ]

    def preview(self, terms: Row) -> Row:
        return super().preview(terms) | {'orders': self.entries}

    async def prepare(self) -> None:
        req = self.req
        self.api = Client()
        if (
            await mode(self.api) != req.position_mode
            or await margin(self.api, self.symbol) != req.margin_mode
        ):
            raise ValueError('KuCoin mode mismatch')
        size = position_size(req, await read.positions(self.api, self.symbol))
        if sum(positive(i.quantity) for i in self.items) > size:
            raise ValueError('Independent KuCoin stops exceed the position')

    async def send(self) -> list[Ack]:
        call = Call('/api/v1/orders/multi', method='POST', payload=self.entries)
        return await self.api.batch(call, self.symbol, [text(i.client_id) for i in self.items])


class NativeTrigger(CheckedTrigger[KuCoinOrders]):
    def __init__(self, req: dm.PlaceTriggerOrder):
        super().__init__(req)
        self.orders = KuCoinOrders(self.child)
        self.client_id = self.orders.items[0].client_id
        self.payload = order(self.child, self.orders.items[0]) | condition(
            req.trigger_direction, self.trigger, req.trigger_type
        )

    async def send(self) -> Ack:
        # The ordinary child is used only for validation and position checks.
        return await self.orders.api.write(
            Call('/api/v1/orders', method='POST', payload=self.payload),
            self.symbol,
            client=self.client_id,
        )
