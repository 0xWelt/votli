"""USD-M execution strategies use SAPI, separate from conditional orders."""

import re
from functools import cached_property
from typing import TYPE_CHECKING
from uuid import uuid4

from votli.core.rest import fields, one, signed_metric, text
from votli.core.values import positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import market, preflight
from votli.exchanges.binance.fields import identifier
from votli.exchanges.binance.receipt import REJECTIONS
from votli.products.strategies import Support, Twap, progress
from votli.products.strategy_orders import Execution, expiry


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives.models import Instrument as Contract
    from votli.products.spot.models import Instrument as Cash
    from votli.products.strategies import GetStrategy, PlaceTwapOrder


def client_id(value: object) -> str:
    if not re.fullmatch(r'[A-Za-z0-9_-]{32}', text(value)):
        raise ValueError('Expected a 32-character client algo ID')
    return text(value)


def matches(req: GetStrategy, data: object) -> list[Row]:
    orders = api.rows(api.row(data).get('orders'))
    return [
        r
        for r in orders
        if r.get('symbol') == req.symbol
        and (
            str(r.get('algoId')) == req.strategy_id
            if req.strategy_id
            else r.get('clientAlgoId') == req.strategy_client_id
        )
    ]


async def parent(auth: api.BinanceAuth, req: GetStrategy) -> Row:
    orders = matches(req, await api.get(api.EXEC_OPEN, auth))
    archived = not orders
    if archived:
        orders = matches(
            req,
            await api.get(
                api.EXEC_HISTORY, auth, symbol=req.symbol, page=req.history_page or 1, page_size=100
            ),
        )
    item = one(orders)
    if (
        (archived and item.get('algoStatus') == 'WORKING')
        or item.get('algoType') != 'TWAP'
        or item.get('side') not in ('SELL', 'BUY')
        or item.get('positionSide') not in ('LONG', 'SHORT', 'BOTH')
    ):
        raise ValueError('Unexpected Binance strategy')
    return {
        'strategyId': identifier(item.get('algoId')),
        'strategyClientId': client_id(item.get('clientAlgoId')),
        'type': 'twap',
        'state': text(item.get('algoStatus')),
        **fields(item, 'side positionSide bookTime endTime executedAmt avgPrice'),
        **progress(item.get('totalQty'), item.get('executedQty')),
    }


def child(order: Row, strategy: Row) -> Row:
    if (
        identifier(order.get('algoId')) != strategy['strategyId']
        or order.get('side') != strategy['side']
    ):
        raise ValueError('Unrelated Binance execution')
    fee = signed_metric(order.get('feeAmt'))
    return {
        'orderId': identifier(order.get('orderId')),
        'state': text(order.get('orderStatus')),
        **progress(order.get('origQty'), order.get('executedQty')),
        **fields(order, 'bookTime avgPrice subId timeInForce executedAmt'),
        **({'fee': fee, 'feeAsset': text(order.get('feeAsset'))} if fee is not None else {}),
    }


class BinanceStrategy(Execution):
    venue = 'binance'
    support = Support(types=('twap',), children='page', client=True)

    twap = Twap(seconds=(300, 86400), types=('limit', 'market'))

    def verify_parent(self, req: PlaceTwapOrder, current: Row) -> None:
        super().verify_parent(req, current)
        expected = 'BOTH' if req.position_mode == 'one-way' else text(req.position_side).upper()
        if current.get('positionSide') != expected:
            raise ValueError('Wrong position side')

    def payload(self, req: PlaceTwapOrder) -> Row:
        self.client_ref = client_id(req.strategy_client_id or uuid4().hex)
        params: Row = {
            'symbol': req.symbol,
            'side': req.side.upper(),
            'quantity': req.quantity,
            'position_side': 'BOTH'
            if req.position_mode == 'one-way'
            else text(req.position_side).upper(),
            'duration': req.duration,
            'client_algo_id': self.client_ref,
        }
        if req.price is not None:
            params['limit_price'] = req.price
        if req.position_mode == 'one-way' and req.closing:
            params['reduce_only'] = 'true'
        return params

    async def check(self, req: PlaceTwapOrder, spec: Contract | Cash) -> Row:
        if spec.quote != 'USDT' or spec.minimum is None:
            raise ValueError('Expected USDT notional')
        expiry(req, getattr(spec, 'expires_at', None), 3600)
        terms = market.rules(await market.product(req.symbol), 'open')
        mark = await market.quote(req.symbol, api.MARK)
        price = positive(mark.get('markPrice'))
        qty = positive(req.quantity)
        minimum = positive(terms['minQty'])
        maximum = {'BTCUSDT': 50_000_000, 'ETHUSDT': 25_000_000}.get(req.symbol, 5_000_000)
        if (
            not 1000 < qty * price <= maximum
            or qty * 60 <= minimum * req.duration
            or qty % positive(terms['stepSize'])
        ):
            raise ValueError('TWAP notional, quantity or duration outside Binance limits')
        if not req.closing and terms.get('positionControlSide') in (
            'BOTH',
            text(req.position_side).upper(),
        ):
            raise ValueError('Binance restricts this opening side')
        if req.price is not None:
            market.grid(req.price, terms['minPrice'], terms['maxPrice'], terms['tickSize'])
        return {
            'markPrice': mark['markPrice'],
            'notionalUSDT': format(qty * price, 'f'),
            'time': mark['time'],
        }

    async def authorize(self, req: PlaceTwapOrder, payload: Row) -> None:
        net = req.position_mode == 'one-way'
        await preflight.verify_mode(self.auth, req.symbol, req.margin_mode, one_way=net)
        orders = api.rows(api.row(await api.get(api.EXEC_OPEN, self.auth)).get('orders'))
        if len(orders) >= 30 or any(r.get('clientAlgoId') == self.client_ref for r in orders):
            raise ValueError('Duplicate or excessive Binance execution strategies')
        if req.strategy_client_id:
            history = api.row(
                await api.get(api.EXEC_HISTORY, self.auth, symbol=req.symbol, page=1, page_size=100)
            )
            if any(
                r.get('clientAlgoId') == self.client_ref for r in api.rows(history.get('orders'))
            ):
                raise ValueError('Already used Binance client strategy ID')
        item: Row = {
            'posSide': 'net' if net else req.position_side,
            'side': req.side,
            'sz': payload['quantity'],
        }
        if req.closing:
            if any(
                r.get('symbol') == req.symbol
                and r.get('positionSide') == payload['position_side']
                and r.get('side') == payload['side']
                for r in orders
            ):
                raise ValueError('Another strategy can consume this closing position')
            await preflight.capacity(self.auth, req.symbol, item)
        elif net:
            await preflight.check_net_entry(self.auth, req.symbol, item)

    async def create(self, payload: Row) -> Row:
        reply = await api.request(api.EXEC_TWAP, self.auth, **payload)
        data = api.row(reply.data)
        code = data.get('code')
        if (
            reply.status == 200
            and type(code) is int
            and code == 0
            and data.get('success') is True
            and client_id(data.get('clientAlgoId')) == self.client_ref
        ):
            return {'status': 'accepted', 'strategyClientId': self.client_ref}
        if (
            reply.status < 500
            and type(code) is int
            and code in REJECTIONS
            and data.get('success') is not True
            and not data.get('clientAlgoId')
        ):
            return {'status': 'rejected', 'code': str(code)}
        return {'status': 'unknown'}

    active_states = ('WORKING',)
    final_states = ('CANCELLED', 'CANCELED', 'EXPIRED', 'FINISHED')
    validate_id = staticmethod(identifier)

    @cached_property
    def auth(self) -> api.BinanceAuth:
        return api.credentials()

    async def current(self, req: GetStrategy) -> Row:
        return await parent(self.auth, req)

    async def stop(self, sid: str) -> Row:
        reply = await api.request(api.EXEC_STOP, self.auth, algo_id=sid)
        data = api.row(reply.data)
        code = data.get('code')
        if (
            reply.status != 200
            or type(code) is not int
            or code != 0
            or data.get('success') is not True
        ):
            if (
                reply.status < 500
                and type(code) is int
                and code in REJECTIONS
                and data.get('success') is not True
                and not data.get('algoId')
            ):
                return {'status': 'rejected', 'code': str(code)}
            return {'status': 'unknown'}
        if identifier(data.get('algoId')) != sid:
            raise ValueError('Mismatched Binance stop')
        return {'status': 'accepted', 'strategyId': sid}

    async def inspect(self, req: GetStrategy) -> Row:
        if req.strategy_id:
            identifier(req.strategy_id)
        else:
            client_id(req.strategy_client_id)
        if req.cursor is not None and not re.fullmatch('[1-9][0-9]{0,8}', req.cursor):
            raise ValueError('Expected a sub-order page')
        page = int(req.cursor or '1')
        result = await self.current(req)
        raw = api.row(
            await api.get(
                api.EXEC_ORDERS, self.auth, algo_id=result['strategyId'], page=page, page_size=100
            )
        )
        orders = [child(r, result) for r in api.rows(raw.get('subOrders'), req.symbol)]
        total = raw.get('total')
        if (
            type(total) is not int
            or total < 0
            or len(orders) != min(100, max(0, total - 100 * (page - 1)))
            or len({o['orderId'] for o in orders}) != len(orders)
        ):
            raise ValueError('Inconsistent Binance child page')
        return result | {
            'children': orders,
            'childTotal': total,
            'page': page,
            'nextCursor': str(page + 1) if total > page * 100 else None,
        }
