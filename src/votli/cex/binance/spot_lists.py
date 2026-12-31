"""Cash contingent lists. Never synthesize a pending order after a fill."""

from typing import TYPE_CHECKING
from uuid import uuid4

from votli.cex.binance import client as api
from votli.cex.common import Row, positive
from votli.cex.orders import Ack
from votli.cex.rest import rows, text
from votli.cex.runtime import UnsupportedError, order_id
from votli.cex.spot import models as s
from votli.cex.spot import records
from votli.cex.spot.base import GroupAck


if TYPE_CHECKING:
    from votli.models import Amount


type ExitFields = tuple[str, str, Amount, Amount | None]


def exits(req: s.PlaceOrder) -> list[ExitFields]:
    both = req.tp is not None and req.sl is not None
    result: list[ExitFields] = []
    for kind, trigger, limit, above in (
        ('TAKE_PROFIT', req.tp, req.tp_limit, req.side == 'buy'),
        ('STOP_LOSS', req.sl, req.sl_limit, req.side == 'sell'),
    ):
        if trigger is not None:
            key = 'pending' if not both else 'pending_above' if above else 'pending_below'
            result.append((key, kind + ('_LIMIT' if limit else ''), trigger, limit))
    return result


class Pair(s.Instrument):
    oto_allowed: bool
    opo_allowed: bool
    oco_allowed: bool

    def validate_order(self, order: s.PlaceOrder) -> None:
        super().validate_order(order)
        if not order.attached:
            return
        if (
            not self.oto_allowed
            or (order.side == 'buy' and not self.opo_allowed)
            or (order.tp and order.sl and not self.oco_allowed)
        ):
            raise UnsupportedError('Spot list disabled for this symbol', capability='order_list')
        for _, kind, _, limit in exits(order):
            if kind not in self.order_types:
                raise UnsupportedError('Cash exit type unavailable', capability='order_types')
            if order.side == 'sell':
                amount = positive(order.quantity)
                if limit is None:
                    s.within(amount, self.market_min, self.market_max, self.market_step)
                else:
                    s.within(amount * positive(limit), self.min_notional, self.max_notional)


def endpoint(req: s.PlaceOrder) -> api.Endpoint:
    both = req.tp is not None and req.sl is not None
    if req.side == 'buy':
        return api.SPOT_OPOCO if both else api.SPOT_OPO
    return api.SPOT_OTOCO if both else api.SPOT_OTO


def payload(req: s.PlaceOrder, client: str) -> Row:
    data: Row = {
        'symbol': req.symbol,
        'list_client_order_id': uuid4().hex,
        'working_client_order_id': client,
        'working_side': req.side.upper(),
        'working_quantity': req.quantity,
        'working_type': 'LIMIT_MAKER' if req.post_only else 'LIMIT',
        'working_price': req.price,
        'pending_side': 'SELL' if req.side == 'buy' else 'BUY',
        'new_order_resp_type': 'RESULT',
    }
    if not req.post_only:
        data['working_time_in_force'] = req.tif.upper()
    # OPO sizes sells from the acquired asset. OTO buys back the same base quantity.
    if req.side == 'sell':
        data['pending_quantity'] = req.quantity
    for key, kind, trigger, limit in exits(req):
        data[key + '_type'] = kind
        data[key + '_stop_price'] = trigger
        data[key + '_client_order_id'] = uuid4().hex
        if limit:
            data[key + '_price'] = limit
            data[key + '_time_in_force'] = 'GTC'
    clients = [value for name, value in data.items() if name.endswith('_client_order_id')]
    if len(set(clients)) != len(clients):
        raise ValueError('Duplicate Binance list references')
    return data


def matches(reply: Row, key: str, data: Row) -> bool:
    working = key == 'working'
    if (
        reply.get('side') != data['working_side' if working else 'pending_side']
        or reply.get('type') != data[key + '_type']
        or reply.get('status')
        not in (
            {'NEW', 'PARTIALLY_FILLED', 'FILLED'}
            if working
            else {'PENDING_NEW', 'NEW', 'PARTIALLY_FILLED', 'FILLED'}
        )
    ):
        return False
    for suffix, field in (('_price', 'price'), ('_stop_price', 'stopPrice')):
        if key + suffix in data and positive(reply.get(field)) != positive(data[key + suffix]):
            return False
    qty = data.get('working_quantity' if working else 'pending_quantity')
    return (qty is None or positive(reply.get('origQty')) == positive(qty)) and (
        key + '_time_in_force' not in data
        or reply.get('timeInForce') == data[key + '_time_in_force']
    )


def receipt(req: s.PlaceOrder, data: Row, reply: Row) -> Ack:
    gid = reply.get('orderListId')
    if (
        type(gid) is not int
        or gid < 0
        or reply.get('listClientOrderId') != data['list_client_order_id']
        or reply.get('symbol') != req.symbol
        or reply.get('contingencyType') != 'OTO'
        or (reply.get('listStatusType'), reply.get('listOrderStatus'))
        != ('EXEC_STARTED', 'EXECUTING')
    ):
        return Ack()
    expected = {
        text(data[k + '_client_order_id']): k for k in ['working', *(leg[0] for leg in exits(req))]
    }
    ids: dict[str, str] = {}
    for item in records.scoped(rows(reply.get('orders')), req.symbol):
        cid = text(item.get('clientOrderId'))
        if cid not in expected or cid in ids:
            return Ack()
        ids[cid] = order_id(str(item.get('orderId')))
    if ids.keys() != expected.keys() or len(set(ids.values())) != len(ids):
        return Ack()
    for item in records.scoped(rows(reply.get('orderReports')), req.symbol):
        cid = text(item.get('clientOrderId'))
        key = expected.pop(cid, None)
        if (
            not key
            or type(item.get('orderListId')) is not int
            or item.get('orderListId') != gid
            or str(item.get('orderId')) != ids[cid]
            or not matches(item, key, data)
        ):
            return Ack()
    if expected:
        return Ack()
    return GroupAck(
        'accepted',
        ids[text(data['working_client_order_id'])],
        group_id=str(gid),
        member_ids=tuple(ids.values()),
    )
