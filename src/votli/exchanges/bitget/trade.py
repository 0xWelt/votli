"""Classic futures native writes. Never synthesize OCO or reattach dropped stops."""

from dataclasses import replace
from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.core.rest import Call, one, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.bitget import market, read
from votli.exchanges.bitget.client import ORIGIN, PREFIX, Client, currency, product_type
from votli.products.derivatives import models as dm
from votli.products.derivatives.orders import Leg, Orders
from votli.products.receipts import Ack, OrderRef, order_id


if TYPE_CHECKING:
    from collections.abc import Sequence


def order(req: dm.PlaceOrder | dm.PlaceBatchOrders, leg: Leg) -> Row:
    # In Classic hedge mode "side" selects the position even when closing it.
    data: Row = {
        'size': leg.quantity,
        'clientOid': leg.client_id,
        'side': 'buy' if req.position_side == 'long' else 'sell',
        'tradeSide': 'close' if req.action == 'close' else 'open',
        'orderType': 'limit' if leg.price else 'market',
    }
    if req.one_way:
        data.pop('tradeSide')
        data['side'] = req.side
        data['reduceOnly'] = 'YES' if req.action == 'close' else 'NO'
    if leg.price:
        data.update(price=leg.price, force='post_only' if req.post_only else req.tif)
    if leg.tp:
        data['presetStopSurplusPrice'] = leg.tp
    if leg.sl:
        data['presetStopLossPrice'] = leg.sl
    if isinstance(req, dm.PlaceOrder):
        if req.tp_limit is not None:
            data['presetStopSurplusExecutePrice'] = req.tp_limit
        if req.sl_limit is not None:
            data['presetStopLossExecutePrice'] = req.sl_limit
    return data


def plan(req: dm.PlaceAlgoOrder, leg: Leg) -> Row:
    basis = req.tp_type if leg.tp else req.sl_type
    result: Row = {
        'triggerPrice': leg.tp or leg.sl,
        'triggerType': 'mark_price' if basis == 'mark' else 'fill_price',
        'executePrice': req.tp_limit or req.sl_limit or '0',
        'size': leg.quantity,
    }
    if isinstance(req, dm.AmendAlgoOrder):
        return result | {'orderId': leg.order_id}
    return result | {
        'clientOid': leg.client_id,
        'planType': 'profit_plan' if leg.tp else 'loss_plan',
        'holdSide': ('buy' if req.position_side == 'long' else 'sell')
        if req.one_way
        else req.position_side,
    }


def reject(code: object) -> Ack:
    if code in (
        '40001',
        '40002',
        '40003',
        '40005',
        '40006',
        '40009',
        '40012',
        '40014',
        '40017',
        '40762',
        '40774',
        '43001',
        '45110',
    ):
        return Ack('rejected', code=str(code))
    return Ack()


def correlate(legs: Sequence[OrderRef], data: Row, *, symbol: str | None = None) -> list[Ack]:
    ok = rows(data.get('successList'))
    failed = rows(data.get('failureList'))
    indexed: dict[str, Ack] = {}
    for success, items in ((True, ok), (False, failed)):
        for entry in items:
            key = text(entry.get('orderId' if legs[0].order_id else 'clientOid'))
            if symbol and (
                entry.get('symbol', symbol) != symbol
                or (success and entry.get('errorCode') not in (None, '', '00000'))
            ):
                return []
            if key in indexed:
                return []
            indexed[key] = (
                Ack('accepted', order_id(text(entry.get('orderId'))), '00000')
                if success
                else reject(entry.get('errorCode'))
            )
    keys = [i.order_id or i.client_id or '' for i in legs]
    if set(keys) != indexed.keys():
        return []
    return [indexed[key] for key in keys]


class BitgetOrders(Orders):
    venue = 'bitget'
    instrument = staticmethod(market.instrument)
    ticker = staticmethod(market.ticker)
    api: Client

    def __init__(self, req: dm.WriteRequest):
        super().__init__(req)
        if isinstance(req, dm.CancelAlgoOrder) and req.trigger:
            self.lookup_suffix = ' --trigger'
        self.data: Row = {
            'productType': product_type(self.symbol),
            'symbol': self.symbol,
            'marginCoin': currency(self.symbol),
        }
        leg = self.items[0]
        if isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders)):
            self.data['marginMode'] = 'crossed' if req.margin_mode == 'cross' else 'isolated'
            if isinstance(req, dm.PlaceOrder):
                self.endpoint = 'place-order'
                self.data.update(order(req, leg))
            else:
                self.endpoint = 'batch-place-order'
                self.data['orderList'] = [order(req, item) for item in self.items]
        elif isinstance(req, dm.PlaceAlgoOrder):
            self.endpoint = (
                'modify-tpsl-order' if isinstance(req, dm.AmendAlgoOrder) else 'place-tpsl-order'
            )
            self.data.update(plan(req, leg))
        elif isinstance(req, dm.AmendOrder):
            self.endpoint = 'modify-order'
            self.data.pop('marginCoin')
            self.items = [replace(leg, client_id=self.new_id())]
            self.data.update(
                orderId=leg.order_id,
                newClientOid=self.items[0].client_id,
                newSize=leg.quantity,
                newPrice=leg.price,
            )
        elif isinstance(req, dm.CancelAlgoOrder) or len(self.items) > 1:
            self.endpoint = 'cancel-plan-order' if self.algo else 'batch-cancel-orders'
            self.data['orderIdList'] = [{'orderId': i.order_id} for i in self.items]
        else:
            self.endpoint = 'cancel-order'
            self.data['orderId'] = leg.order_id

    def preview(self, terms: Row) -> Row:
        result = super().preview(terms)
        if isinstance(self.req, dm.AmendOrder):
            result.update(
                newClientOid=self.items[0].client_id,
                warning='Bitget cancels and replaces asynchronously. Protected orders cannot be amended.',
            )
        return result

    @property
    def mode(self) -> str:
        return 'one_way_mode' if self.req.one_way else 'hedge_mode'

    async def prepare(self) -> None:
        req = self.req
        self.api = Client(currency(self.symbol))
        if (await read.permissions(self.api))['canTrade'] is not True:
            raise ValueError('Bitget order permission unavailable')
        account = await read.config(self.api, self.symbol)
        if account.get('posMode') != self.mode:
            raise UnsupportedError('Bitget position mode mismatch', capability='position_mode')
        if isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders, dm.PlaceAlgoOrder)):
            expected = 'crossed' if req.margin_mode == 'cross' else 'isolated'
            if account.get('marginMode') != expected:
                raise UnsupportedError('Margin mode mismatch', capability='margin_mode')
            await self.check_position(req, expected)
        for leg in self.items:
            if leg.order_id:
                await self.check_order(leg.order_id)

    async def check_position(
        self, req: dm.PlaceOrder | dm.PlaceBatchOrders | dm.PlaceAlgoOrder, mode: str
    ) -> None:
        protected_batch = req.action == 'batch' and any(i.tp or i.sl for i in self.items)
        if not req.one_way and req.action in ('open', 'batch') and not protected_batch:
            return
        positions = await read.positions(self.api, self.symbol)
        if req.one_way:
            for position in positions:
                if position.get('posMode') != self.mode or (
                    number(position.get('total')) and position.get('holdSide') != req.position_side
                ):
                    raise ValueError('Bitget net position mismatch')
        matches = [i for i in positions if i.get('holdSide') == req.position_side]
        if req.action in ('open', 'batch'):
            if protected_batch and any(number(i.get('total')) for i in matches):
                raise UnsupportedError(
                    'Cannot guarantee a per-entry preset on an existing position',
                    capability='attached_protection',
                )
            return
        target = one(matches)
        if target.get('posMode') != self.mode or target.get('marginMode') != mode:
            raise ValueError('Unexpected position mode')
        bound = 'available' if req.action == 'close' else 'total'
        if positive(self.items[0].quantity) > positive(target.get(bound)):
            raise ValueError('Insufficient position')

    async def check_order(self, oid: str) -> None:
        trigger = isinstance(self.req, dm.CancelAlgoOrder) and self.req.trigger
        current = await read.detail(
            self.api, self.symbol, algo=self.algo, order_id=oid, active_only=True, trigger=trigger
        )
        if current.get('posMode') != self.mode:
            raise ValueError('Unexpected order mode')
        if self.algo:
            kind = current.get('planType')
            expected = (
                ('profit_plan', 'loss_plan', 'moving_plan')
                if isinstance(self.req, dm.CancelAlgoOrder)
                else ('profit_plan', 'loss_plan')
            )
            expected = ('normal_plan',) if trigger else expected
            if kind not in expected or current.get('planStatus') not in (
                'live',
                'not_trigger',
            ):
                raise UnsupportedError(
                    'Expected a pending plan of the requested kind', capability='fixed_stop'
                )
            if isinstance(self.req, dm.CancelAlgoOrder):
                self.data['planType'] = kind
            elif isinstance(self.req, dm.AmendAlgoOrder) and (
                (kind == 'profit_plan') != (self.req.tp is not None)
                or current.get('posSide') != ('net' if self.req.one_way else self.req.position_side)
                or (
                    self.req.one_way
                    and current.get('side')
                    != ('buy' if self.req.position_side == 'short' else 'sell')
                )
                or current.get('executePrice') not in ('', '0', None)
            ):
                raise ValueError('Mismatched Bitget trigger')
        elif isinstance(self.req, dm.AmendOrder):
            if (
                current.get('state') not in ('live', 'new')
                or (
                    current.get('reduceOnly') != 'NO'
                    if self.req.one_way
                    else current.get('tradeSide') != 'open'
                )
                or current.get('orderType') != 'limit'
                or current.get('force') != 'gtc'
                or any(
                    current.get(k) not in ('', '0', None)
                    for k in ('presetStopSurplusPrice', 'presetStopLossPrice')
                )
            ):
                raise UnsupportedError(
                    'Only unprotected, unfilled GTC limit entries can be replaced',
                    capability='amend_order',
                )
            if self.req.one_way:
                for position in await read.positions(self.api, self.symbol):
                    if position.get('posMode') != self.mode or position.get('holdSide') not in (
                        'long',
                        'short',
                    ):
                        raise ValueError('Unexpected Bitget position')
                    if number(position.get('total')) and (
                        'buy' if position.get('holdSide') == 'long' else 'sell'
                    ) != current.get('side'):
                        raise ValueError('Bitget net order direction mismatch')
        elif current.get('state') not in ('live', 'new', 'partially_filled'):
            raise ValueError('Order not open')

    async def send(self) -> list[Ack]:
        status, raw = await Call(
            PREFIX + 'order/' + self.endpoint, method='POST', payload=self.data
        ).send(ORIGIN, self.api.sign)
        data = row(raw)
        if status >= 500:
            raise ValueError('Unconfirmed Bitget write')
        if data.get('code') != '00000':
            return [reject(data.get('code'))] * len(self.items)
        if status != 200:
            return []
        result = row(data.get('data'))
        if len(self.items) > 1 or isinstance(self.req, dm.CancelAlgoOrder):
            return correlate(self.items, result)
        leg = self.items[0]
        if leg.client_id and result.get('clientOid') != leg.client_id:
            return []
        if isinstance(self.req, dm.AmendOrder):
            return [Ack('accepted', code='00000')]
        oid = order_id(text(result.get('orderId')))
        return [Ack('accepted', oid, '00000')] if not leg.order_id or oid == leg.order_id else []
