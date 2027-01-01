"""Fixed-size HyperCore triggers. The venue activates the exit on the mark price."""

from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.core.errors import UnsupportedError
from votli.core.rest import row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.hyperliquid import batch, market, read, trade


if TYPE_CHECKING:
    from votli.products.native import Send


class PlaceTriggerOrder(trade.Action):
    """Place a standalone reduce-only TP or SL for the selected USDC perpetual."""

    side: Literal['buy', 'sell']
    unit: Literal['base']
    quantity: str
    client_id: read.ClientId
    reduce_only: bool = Field(default=False, description='Required for a standalone exit.')
    trigger_type: Literal['mark']
    trigger_direction: Literal['up', 'down']
    trigger_price: str
    order_type: Literal['limit', 'market']
    price: str | None = Field(default=None, description='Limit execution price.')
    execution_price: str | None = Field(
        default=None,
        description='Required native price field for a market trigger. The venue applies its own slippage rules.',
    )

    @property
    def stop(self) -> bool:
        return (self.side == 'buy') == (self.trigger_direction == 'up')

    def leg(self) -> trade.PlaceOrder:
        market_order = self.order_type == 'market'
        if market_order != (self.execution_price is not None) or market_order == (
            self.price is not None
        ):
            raise ValueError('Use only the price field for the requested execution type')
        return trade.PlaceOrder(
            address=self.address,
            asset_id=self.asset_id,
            symbol=self.symbol,
            nonce=self.nonce,
            expires_after=self.expires_after,
            side=self.side,
            price=self.execution_price if market_order else self.price,
            unit=self.unit,
            quantity=self.quantity,
            reduce_only=True,
            client_id=self.client_id,
        )

    def query(self) -> read.GetOrder:
        return read.GetOrder(address=self.address, symbol=self.symbol, client_id=self.client_id)


async def prepare(req: PlaceTriggerOrder) -> Row:
    if not req.reduce_only:
        raise UnsupportedError('Confirm a reduce-only trigger', capability='trigger_reduce_only')
    leg = req.leg()
    spec = await trade.resolve(req, cash=False)
    order = trade.limit(leg, spec)
    condition = {
        'isMarket': req.order_type == 'market',
        'triggerPx': trade.order_price(req.trigger_price, spec),
        'tpsl': 'sl' if req.stop else 'tp',
    }
    order['t'] = {'trigger': condition}
    facts: Row = {}
    if spec:
        context = await market.context(req.symbol, cash=False)
        mark = positive(context['markPx'])
        price = positive(req.trigger_price)
        if (
            context['assetId'] != req.asset_id
            or mark == price
            or (price > mark) != (req.trigger_direction == 'up')
        ):
            raise ValueError('Mismatched asset or crossed trigger')
        facts['markPrice'] = context['markPx']
    action: Row = {'type': 'order', 'orders': [order], 'grouping': 'na'}
    return (
        trade.envelope(leg, action, 'usdc_perpetual', spec is not None)
        | facts
        | {
            'triggerType': 'mark',
            'triggerDirection': req.trigger_direction,
            'warning': 'Standalone reduce-only condition. Verify activation, fills and remaining exposure. Market execution uses native slippage rules.',
        }
    )


def receipt(req: PlaceTriggerOrder, code: int, reply: Row) -> Row:
    state = batch.statuses(code, reply, 'order', 1)[0]
    if batch.rejected(state):
        return {'status': 'rejected'}
    if state == 'waitingForTrigger':
        return {'pending': True}
    value = row(state)
    if set(value) != {'resting'}:
        return {}
    return trade.order_receipt(req.leg(), value)


def verified(req: PlaceTriggerOrder, ack: Row, report: Row) -> Row:
    item = row(report.get('order'))
    native = text(report.get('nativeStatus'))
    kind = ('Stop' if req.stop else 'Take Profit') + ' ' + req.order_type.title()
    if (
        native not in ('open', 'triggered')
        or item.get('orderId') == '0'
        or item.get('isTrigger') is not True
        or item.get('orderType') != kind
        or item.get('reduceOnly') is not True
        or item.get('side') != ('B' if req.side == 'buy' else 'A')
        or positive(item.get('triggerPx')) != positive(req.trigger_price)
        or positive(item.get('origSz')) != positive(req.quantity)
        or positive(item.get('limitPx')) != positive(req.leg().price)
        or ('orderId' in ack and ack['orderId'] != item['orderId'])
    ):
        return {}
    size = number(item.get('sz'))
    active = native == 'open' and size == positive(req.quantity)
    return {
        'orderId': item['orderId'],
        'clientId': item['clientId'],
        'nativeStatus': native,
        'triggerActive': active,
        'status': 'accepted'
        if active
        else 'partial'
        if 0 < size < positive(req.quantity)
        else 'unknown',
        'order': item,
    }


async def authorize(req: PlaceTriggerOrder, plan: Row) -> Send:
    query = req.query()
    if (await read.order(query)).get('nativeStatus') != 'unknownOid':
        raise ValueError('Existing trigger client ID')
    opened = await read.orders(read.GetOpenOrders(address=req.address, symbol=req.symbol))
    await batch.closing_size(req, req.side, positive(req.quantity), rows(opened['data']))
    dispatch = await trade.signed_send(req, plan, lambda code, reply: receipt(req, code, reply))

    async def send() -> Row:
        ack = await dispatch()
        if not ack or ack.get('status') == 'rejected':
            return ack
        return verified(req, ack, await read.order(query))

    return send
