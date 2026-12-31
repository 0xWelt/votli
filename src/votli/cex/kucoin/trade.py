"""Native futures orders, with optional attached conditional closes in one request."""

from votli import models as m
from votli.cex.common import Row, number, positive
from votli.cex.kucoin import market, read
from votli.cex.kucoin.client import Client
from votli.cex.kucoin.settings import margin, mode
from votli.cex.orders import Ack, Leg, Orders
from votli.cex.rest import Call, decimal_string, one
from votli.cex.runtime import UnsupportedError


def order(req: m.PlaceOrder, leg: Leg) -> Row:
    size = positive(leg.quantity)
    if size % 1:
        raise ValueError('Expected whole KuCoin contracts')
    data: Row = {
        'symbol': req.symbol,
        'side': req.side,
        'type': req.order_type,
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
    if leg.tp or leg.sl:
        tp_type, sl_type = req.tp_type or 'last', req.sl_type or 'last'
        data['stopPriceType'] = 'MP' if (tp_type if leg.tp else sl_type) == 'mark' else 'TP'
        up, down = (leg.tp, leg.sl) if req.position_side == 'long' else (leg.sl, leg.tp)
        if up:
            data['triggerStopUpPrice'] = up
        if down:
            data['triggerStopDownPrice'] = down
    return data


def check_position(req: m.PlaceOrder, items: list[Row]) -> None:
    target = 'BOTH' if req.one_way else req.position_side.upper()
    relevant = [i for i in items if i.get('positionSide') == target]
    if (req.one_way and len(items) != len(relevant)) or len(relevant) > 1:
        raise ValueError('Unexpected KuCoin position side')
    if not relevant and req.action == 'open':
        return
    item = one(relevant)
    qty = decimal_string(item.get('currentQty'))
    size = number(qty.removeprefix('-'))
    if req.action == 'open' and not size:
        return
    if (
        item.get('isOpen') is not True
        or item.get('crossMode') is not (req.margin_mode == 'cross')
        or (req.one_way and qty.startswith('-') != (req.position_side == 'short'))
    ):
        raise ValueError('KuCoin position does not match the request')
    if req.action == 'close' and positive(req.quantity) > size:
        raise ValueError('Insufficient KuCoin position')


class KuCoinOrders(Orders):
    venue = 'kucoin'
    instrument = staticmethod(market.instrument)
    ticker = staticmethod(market.ticker)
    api: Client
    call: Call

    def preview(self, terms: Row) -> Row:
        result = super().preview(terms)
        if isinstance(self.req, m.PlaceOrder):
            result['nativeOrder'] = order(self.req, self.items[0])
        return result

    async def prepare(self) -> None:
        self.api = Client()
        req = self.req
        if await mode(self.api) != req.position_mode:
            raise ValueError('KuCoin position mode mismatch')
        if isinstance(req, (m.CancelOrder, m.CancelAlgoOrder)):
            strategy = isinstance(req, m.CancelAlgoOrder)
            oid = req.algo_id if isinstance(req, m.CancelAlgoOrder) else req.order_ids[0]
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
        if not isinstance(req, m.PlaceOrder):
            raise UnsupportedError(req.operation)
        if await margin(self.api, self.symbol) != req.margin_mode:
            raise ValueError('KuCoin margin mode mismatch')
        if req.one_way or req.action == 'close':
            check_position(req, await read.positions(self.api, self.symbol))
        path = '/api/v1/st-orders' if req.tp or req.sl else '/api/v1/orders'
        self.call = Call(path, method='POST', payload=order(req, self.items[0]))

    async def send(self) -> list[Ack]:
        leg = self.items[0]
        return [
            await self.api.write(self.call, self.symbol, client=leg.client_id, oid=leg.order_id)
        ]
