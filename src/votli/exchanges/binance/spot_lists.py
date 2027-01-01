"""Cash contingent lists. Never synthesize a pending order after a fill."""

from typing import TYPE_CHECKING
from uuid import uuid4

from votli.core.errors import UnsupportedError
from votli.core.rest import rows, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance.fields import client_id, identifier
from votli.products.receipts import Ack, order_id, remaining
from votli.products.spot import models as s
from votli.products.spot import records
from votli.products.spot.base import GroupAck


if TYPE_CHECKING:
    from votli.core.models import Amount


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

    def validate_algo(self, order: s.PlaceAlgoOrder) -> None:
        super().validate_algo(order)
        if len(order.legs()) == 2 and not self.oco_allowed:
            raise UnsupportedError('Symbol disallows OCO', capability='oco_allowed')
        if any(exit_type(leg) not in self.order_types for leg in order.legs()):
            raise UnsupportedError('Symbol disallows this cash exit type', capability='order_types')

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
    if req.display_quantity is not None:
        data['working_iceberg_qty'] = req.display_quantity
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


def exit_type(leg: s.ExitLeg) -> str:
    return ('TAKE_PROFIT' if leg.kind == 'tp' else 'STOP_LOSS') + ('_LIMIT' if leg.limit else '')


def independent(req: s.PlaceAlgoOrder, client: str) -> Row:
    data: Row = {
        'symbol': req.symbol,
        'quantity': req.quantity,
        'side': req.side.upper(),
        'new_order_resp_type': 'RESULT',
    }
    legs = req.legs()
    paired = len(legs) == 2
    if paired:
        data['list_client_order_id'] = uuid4().hex
    for i, leg in enumerate(legs):
        prefix = ('above_' if leg.above else 'below_') if paired else ''
        data[prefix + 'type'] = exit_type(leg)
        data[prefix + 'stop_price'] = leg.trigger
        data[prefix + 'client_order_id' if paired else 'new_client_order_id'] = (
            uuid4().hex if i else client
        )
        if leg.limit:
            data[prefix + 'price'] = leg.limit
            data[prefix + 'time_in_force'] = 'GTC'
    if (
        paired
        and len(
            {
                data[k]
                for k in ('above_client_order_id', 'below_client_order_id', 'list_client_order_id')
            }
        )
        != 3
    ):
        raise ValueError('Duplicate Binance list references')
    return data


def matches(reply: Row, key: str, data: Row) -> bool:
    working = key == 'working'
    paired = key in ('above', 'below')
    side = data['side'] if paired else data['working_side' if working else 'pending_side']
    if (
        reply.get('side') != side
        or reply.get('type') != data[key + '_type']
        or reply.get('status')
        not in (
            {'NEW', 'PARTIALLY_FILLED', 'FILLED'}
            if working or paired
            else {'PENDING_NEW', 'NEW', 'PARTIALLY_FILLED', 'FILLED'}
        )
    ):
        return False
    for suffix, field in (
        ('_price', 'price'),
        ('_stop_price', 'stopPrice'),
        ('_iceberg_qty', 'icebergQty'),
    ):
        if key + suffix in data and positive(reply.get(field)) != positive(data[key + suffix]):
            return False
    qty = (
        data['quantity']
        if paired
        else data.get('working_quantity' if working else 'pending_quantity')
    )
    return (qty is None or positive(reply.get('origQty')) == positive(qty)) and (
        key + '_time_in_force' not in data
        or reply.get('timeInForce') == data[key + '_time_in_force']
    )


def receipt(req: s.PlaceOrder | s.PlaceAlgoOrder, data: Row, reply: Row) -> Ack:
    gid = reply.get('orderListId')
    if (
        type(gid) is not int
        or gid < 0
        or reply.get('listClientOrderId') != data['list_client_order_id']
        or reply.get('symbol') != req.symbol
        or reply.get('contingencyType') != ('OTO' if isinstance(req, s.PlaceOrder) else 'OCO')
        or (reply.get('listStatusType'), reply.get('listOrderStatus'))
        != ('EXEC_STARTED', 'EXECUTING')
    ):
        return Ack()
    keys = (
        ['working', *(leg[0] for leg in exits(req))]
        if isinstance(req, s.PlaceOrder)
        else ['above', 'below']
    )
    expected = {text(data[k + '_client_order_id']): k for k in keys}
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
        ids[text(data['working_client_order_id'])] if isinstance(req, s.PlaceOrder) else None,
        group_id=str(gid),
        member_ids=tuple(ids.values()),
    )


def list_id(value: str) -> str:
    result = identifier(value, zero=True)
    if int(result) >= 1 << 63:
        raise ValueError('Order list ID exceeds signed long')
    return result


def record(item: Row) -> Row:
    symbol = text(item.get('symbol'))
    kind = text(item.get('contingencyType'))
    status = text(item.get('listOrderStatus'))
    update = text(item.get('listStatusType'))
    state = {
        ('EXEC_STARTED', 'EXECUTING'): 'live',
        ('UPDATED', 'EXECUTING'): 'live',
        ('ALL_DONE', 'ALL_DONE'): 'finished',
        ('RESPONSE', 'REJECT'): 'rejected',
    }.get((update, status))
    if not state or type(item.get('orderListId')) is not int:
        raise ValueError('Malformed Binance list reference or status')
    members = records.scoped(rows(item.get('orders')), symbol)
    if len(members) not in {'OCO': (2,), 'OTO': (2, 3)}.get(kind, ()):
        raise ValueError('Unexpected order list membership')
    orders = []
    for member in members:
        if type(member.get('orderId')) is not int:
            raise ValueError('Invalid order list member')
        orders.append(
            {
                'ordId': order_id(str(member['orderId'])),
                'clOrdId': client_id(text(member.get('clientOrderId'))),
            }
        )
    if any(len({v[key] for v in orders}) != len(orders) for key in ('ordId', 'clOrdId')):
        raise ValueError('Duplicate order list member')
    return {
        'instId': symbol,
        'algoType': 'order_list',
        'algoId': list_id(str(item['orderListId'])),
        'algoClOrdId': client_id(text(item.get('listClientOrderId'))),
        'state': state,
        'contingencyType': kind,
        'listOrderStatus': status,
        'listStatusType': update,
        'transactionTime': epoch_ms(item.get('transactionTime')),
        'orders': orders,
    }


def for_symbol(items: list[Row], symbol: str) -> list[Row]:
    data = [record(item) for item in items if text(item.get('symbol')) == symbol]
    if len({entry['algoId'] for entry in data}) != len(data):
        raise ValueError('Duplicate Binance order list')
    return data


def filters(req: s.GetAlgoOrderHistory) -> Row:
    params: Row = {'limit': req.limit}
    if req.start_time is not None or req.end_time is not None:
        start = epoch_ms(req.start_time)
        end = epoch_ms(req.end_time)
        if req.from_id is not None or not 0 < end - start <= 86_400_000:
            raise ValueError('Use a time range up to 24 hours without a list ID')
        params.update(start_time=start, end_time=end - 1)
    elif req.from_id is not None:
        params['from_id'] = list_id(req.from_id)
    return params


def history(req: s.GetAlgoOrderHistory, page: list[Row]) -> Row:
    if len(page) > req.limit:
        raise ValueError('Oversized order list page')
    seen = set()
    for item in page:
        when = epoch_ms(item.get('transactionTime'))
        gid = list_id(str(item.get('orderListId')))
        if (
            type(item['orderListId']) is not int
            or gid in seen
            or (req.from_id is not None and int(gid) < int(req.from_id))
        ):
            raise ValueError('Mismatched order list cursor')
        seen.add(gid)
        if (
            req.start_time is not None
            and req.end_time is not None
            and not req.start_time <= when < req.end_time
        ):
            raise ValueError('Order list update outside requested window')
    data = for_symbol(page, req.symbol)
    return {
        'kind': req.kind,
        'scope': 'account_order_lists',
        'source': api.SPOT_LIST_HISTORY.path,
        'instId': req.symbol,
        'algoType': 'order_list',
        'windowField': 'transactionTime',
        'startMs': req.start_time,
        'endMs': req.end_time,
        'fromId': req.from_id,
        'accountWindow': req.limit,
        'accountCount': len(page),
        'possiblyTruncated': len(page) == req.limit,
        'count': len(data),
        'data': data,
    }


def check_member(gid: str, member: Row, order: Row) -> None:
    if (
        type(order.get('orderListId')) is not int
        or str(order['orderListId']) != gid
        or order.get('ordId') != member['ordId']
        or order.get('clOrdId') != member['clOrdId']
        or order.get('state') not in ('pending', 'live', 'partially_filled', 'filled')
        or order.get('side') not in ('buy', 'sell')
    ):
        raise ValueError('Unexpected list membership or order state')
    filled = number(order.get('accFillSz'))
    if order['state'] == 'pending':
        if filled:
            raise ValueError('Pending list member already filled')
    elif order.get('quantityUnit') == 'base':
        if order['state'] in ('live', 'partially_filled'):
            remaining(order)
        elif filled != positive(order.get('sz')):
            raise ValueError('Unexpected completed order quantity')
    else:
        positive(order.get('sz'))


def cancel_receipt(current: Row, reply: Row) -> Ack:
    closed = record(reply)
    if closed['state'] != 'finished' or any(
        closed[name] != current[name]
        for name in ('instId', 'algoId', 'algoClOrdId', 'contingencyType')
    ):
        return Ack()
    existing = {text(item['ordId']): item for item in rows(current['orders'])}
    if {item['ordId']: item['clOrdId'] for item in rows(closed['orders'])} != {
        key: item['clOrdId'] for key, item in existing.items()
    }:
        return Ack()
    pending = {oid for oid, item in existing.items() if item['state'] != 'filled'}
    confirmed = []
    for item in records.scoped(rows(reply.get('orderReports')), text(current['instId'])):
        oid = str(item.get('orderId'))
        if (
            type(item.get('orderId')) is not int
            or oid not in pending
            or type(item.get('orderListId')) is not int
            or str(item['orderListId']) != current['algoId']
            or item.get('origClientOrderId') != existing[oid]['clOrdId']
            or item.get('status') != 'CANCELED'
            or text(item.get('side')).lower() != existing[oid]['side']
            or number(item.get('executedQty')) != number(existing[oid]['accFillSz'])
        ):
            return Ack()
        pending.remove(oid)
        confirmed.append(oid)
    if pending or not confirmed:
        return Ack()
    gid = text(current['algoId'])
    return GroupAck('accepted', gid, group_id=gid, member_ids=tuple(confirmed))
