"""Direct dYdX orders with explicit execution bounds, lifetimes and account scope."""

from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Literal, Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import one, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.dydx import market, node, read
from votli.exchanges.dydx.indexer import uint


if TYPE_CHECKING:
    from google.protobuf.message import Message


CONDITIONAL = 32
SHORT_WINDOW = 40
LONG_WINDOW_DAYS = 95


class Action(m.Write, read.Subaccount, m.Symbol):
    submit: bool = Field(
        default=False, description='Verify a direct external signature and broadcast once.'
    )
    client_id: int = Field(ge=0, lt=1 << 32)
    clob_pair_id: int = Field(ge=0, lt=1 << 32)
    order_flags: int = Field(
        ge=0, lt=1 << 32, description='0 for short-term, 32 for conditional, 64 for long-term'
    )
    good_til_block: int | None = Field(default=None, gt=0, lt=1 << 32)
    good_til_block_time: int | None = Field(
        default=None, gt=0, lt=1 << 32, description='Unix seconds for a stateful order'
    )
    public_key: str | None = Field(
        default=None,
        pattern=r'^0[23][0-9a-fA-F]{64}$',
        description='Compressed public key if still absent on chain.',
    )

    @model_validator(mode='after')
    def lifetime(self) -> Self:
        market.symbol(self.symbol)
        if (self.good_til_block is None) == (self.good_til_block_time is None):
            raise ValueError('Choose one expiration')
        if (self.order_flags == 0) != (self.good_til_block is not None):
            raise ValueError('Mismatched expiration and order flags')
        return self

    @property
    def uuid(self) -> str:
        return self.order_uuid(self.client_id, self.clob_pair_id, self.order_flags)


class PlaceOrder(Action):
    """One price-bounded limit order in native base units."""

    order_type: Literal['limit', 'market'] = 'limit'
    side: Literal['buy', 'sell']
    quantity: str
    unit: Literal['base']
    price: str | None = Field(default=None, description='Required native limit price')
    time_in_force: Literal['native', 'ioc', 'post-only'] = 'native'
    reduce_only: bool = False


class PlaceTriggerOrder(PlaceOrder):
    """Conditional flag 32 with native activation and distinct execution bounds."""

    trigger_direction: Literal['up', 'down']
    trigger_price: str
    trigger_type: Literal['native'] = Field(description='Protocol oracle and bounded trade prices.')
    execution_price: str | None = Field(
        default=None, description='Mandatory price bound for market IOC triggers.'
    )

    @property
    def stop(self) -> bool:
        return (self.side == 'buy') == (self.trigger_direction == 'up')

    def bound(self) -> str:
        positive(self.trigger_price)
        if self.order_type == 'market':
            if (
                self.time_in_force != 'ioc'
                or self.price is not None
                or self.execution_price is None
            ):
                raise ValueError('A market trigger requires IOC and a separate execution bound')
            return self.execution_price
        if self.execution_price is not None or self.price is None:
            raise ValueError('Specify a limit price for the child order')
        return self.price


class CancelOrder(Action):
    """Cancel the native ID with its original flags. Expiry applies to the cancellation."""


def scaled(value: object, exponent: int, step: int) -> int:
    with localcontext(prec=80):
        raw = positive(value).scaleb(exponent)
        if not 0 < raw < 1 << 64 or raw != raw.to_integral_value() or raw % step:
            raise ValueError('Not an exact multiple of the native quantum or tick')
        return int(raw)


def expiry(req: Action, tip: node.Head) -> None:
    if req.good_til_block is not None:
        if not tip.height < req.good_til_block <= tip.height + SHORT_WINDOW:
            raise ValueError('Short-term expiration outside the current block window')
    elif (
        req.good_til_block_time is None
        or not tip.timestamp // 1000
        < req.good_til_block_time
        <= tip.timestamp // 1000 + LONG_WINDOW_DAYS * 86400
    ):
        raise ValueError('Invalid stateful expiration')


def validate(req: Action) -> None:
    if isinstance(req, PlaceTriggerOrder):
        if req.order_flags != CONDITIONAL:
            raise UnsupportedError('A conditional requires flag 32', capability='order_flags')
    elif req.order_flags not in (0, 64) and not (
        isinstance(req, CancelOrder) and req.order_flags == CONDITIONAL
    ):
        raise UnsupportedError('Unsupported dYdX order flags', capability='order_flags')
    if isinstance(req, PlaceOrder):
        if req.order_type != 'limit' and not isinstance(req, PlaceTriggerOrder):
            raise UnsupportedError('No synthetic market order', capability='market_order')
        if req.order_flags == 64 and req.time_in_force == 'ioc':
            raise UnsupportedError('Long-term orders cannot be IOC', capability='time_in_force')
        if req.reduce_only and req.time_in_force != 'ioc':
            raise UnsupportedError(
                'Reduction requires immediate execution', capability='time_in_force'
            )
        positive(req.bound() if isinstance(req, PlaceTriggerOrder) else req.price)
        positive(req.quantity)


def _intent(req: Action) -> Row:
    plan: Row = req.scope | {
        'network': node.CHAIN,
        'instId': req.symbol,
        'orderId': req.uuid,
        'terms': req.model_dump(
            mode='json', exclude={'public_key', 'submit', 'check'}, exclude_none=True
        ),
        'lookup': f'vt --venue dydx --product usdc_perpetual trade get-order --address {req.address} --subaccount {req.subaccount} --symbol {req.symbol} --order-id {req.uuid}',
        'instrumentChecked': False,
        'quantityUnit': 'base',
        'fee': {'gasLimit': node.GAS_LIMIT, 'amount': []},
    }
    if isinstance(req, PlaceTriggerOrder):
        plan.update(
            conditionType='STOP_LOSS' if req.stop else 'TAKE_PROFIT',
            warning='The protocol may trigger on oracle or bounded trade prices. Verify UNTRIGGERED, OPEN, fills and remaining exposure separately.',
        )
    return plan


async def prepare(req: Action) -> Row:
    validate(req)
    plan = _intent(req)
    if req.submit or req.check:
        spec, raw = await market.instrument(req.symbol)
        if spec.clob_pair_id != req.clob_pair_id:
            raise ValueError('Pair ID mismatch')
        if isinstance(req, PlaceOrder):
            if spec.trading_status != 'ACTIVE' and not (
                spec.trading_status == 'POST_ONLY' and req.time_in_force == 'post-only'
            ):
                raise ValueError('Market not available for this order')
            plan['quantums'] = scaled(
                req.quantity, -spec.atomic_resolution, spec.step_base_quantums
            )
            price = req.bound() if isinstance(req, PlaceTriggerOrder) else req.price
            plan['subticks'] = scaled(price, spec.price_exponent, spec.subticks_per_tick)
            if isinstance(req, PlaceTriggerOrder):
                plan['conditionalOrderTriggerSubticks'] = scaled(
                    req.trigger_price, spec.price_exponent, spec.subticks_per_tick
                )
                plan.update(await references(req, raw))
        if req.submit and req.order_flags == CONDITIONAL:
            await check_target(req, spec)
        expiry(req, await node.head())
        plan['instrumentChecked'] = True
    return plan


async def references(req: PlaceTriggerOrder, raw: Row) -> Row:
    oracle = positive(raw.get('oraclePrice'))
    trades = await market.trades(m.GetRecentTrades(symbol=req.symbol, limit=1))
    price = positive(one(rows(trades['data']))['price'])
    level = positive(req.trigger_price)
    if any(
        value == level or (level > value) != (req.trigger_direction == 'up')
        for value in (oracle, price)
    ):
        raise ValueError('Crossed or ambiguous trigger. The chain applies its own trade bounds.')
    return {'oraclePrice': raw['oraclePrice'], 'lastPrice': format(price, 'f')}


async def check_target(req: Action, spec: market.Instrument) -> None:
    query = read.GetOrder(
        address=req.address, subaccount=req.subaccount, symbol=req.symbol, order_id=req.uuid
    )
    report = await read.single(query, spec)
    if isinstance(req, CancelOrder):
        target = one(rows(report.get('data')))
        if (
            target['nativeStatus'] not in ('UNTRIGGERED', 'OPEN')
            or target['orderFlags'] != CONDITIONAL
        ):
            raise ValueError('No matching live conditional')
        return
    if report.get('status') != 'unknown':
        raise ValueError('Conditional client ID already used')
    if isinstance(req, PlaceTriggerOrder) and req.reduce_only:
        scope = read.GetPositions(address=req.address, subaccount=req.subaccount, symbol=req.symbol)
        position = one(rows((await read.account(scope))['data']))
        size = Decimal(text(position['size']))
        if (
            not size
            or (size > 0) != (req.side == 'sell')
            or position['side'] != ('LONG' if size > 0 else 'SHORT')
        ):
            raise ValueError('Wrong conditional close direction')
        available = abs(size)
        for state in ('UNTRIGGERED', 'OPEN', 'BEST_EFFORT_OPENED'):
            opened = await read.page(
                read.GetOpenOrders(
                    address=req.address, subaccount=req.subaccount, symbol=req.symbol, state=state
                ),
                spec,
            )
            if opened.get('possiblyTruncated'):
                raise ValueError('Incomplete dYdX reservation check')
            for item in rows(opened['data']):
                if item['side'] == req.side.upper():
                    available -= positive(item['size']) - number(item['totalFilled'])
        if positive(req.quantity) > available:
            raise ValueError('Insufficient unreserved exposure')


def message(req: Action, plan: Row) -> Message:
    from v4_proto.dydxprotocol.clob.order_pb2 import Order, OrderId
    from v4_proto.dydxprotocol.clob.tx_pb2 import MsgCancelOrder, MsgPlaceOrder
    from v4_proto.dydxprotocol.subaccounts.subaccount_pb2 import SubaccountId

    identifier = OrderId(
        subaccount_id=SubaccountId(owner=req.address, number=req.subaccount),
        client_id=req.client_id,
        order_flags=req.order_flags,
        clob_pair_id=req.clob_pair_id,
    )
    if isinstance(req, CancelOrder):
        return MsgCancelOrder(
            order_id=identifier,
            good_til_block=req.good_til_block,
            good_til_block_time=req.good_til_block_time,
        )
    if not isinstance(req, PlaceOrder):
        raise TypeError('Expected an order')
    policy = {
        'native': Order.TIME_IN_FORCE_UNSPECIFIED,
        'ioc': Order.TIME_IN_FORCE_IOC,
        'post-only': Order.TIME_IN_FORCE_POST_ONLY,
    }
    order = Order(
        order_id=identifier,
        side=Order.SIDE_BUY if req.side == 'buy' else Order.SIDE_SELL,
        quantums=uint(plan['quantums'], 64),
        subticks=uint(plan['subticks'], 64),
        time_in_force=policy[req.time_in_force],
        reduce_only=req.reduce_only,
        good_til_block=req.good_til_block,
        good_til_block_time=req.good_til_block_time,
    )
    if isinstance(req, PlaceTriggerOrder):
        order.condition_type = (
            Order.CONDITION_TYPE_STOP_LOSS if req.stop else Order.CONDITION_TYPE_TAKE_PROFIT
        )
        order.conditional_order_trigger_subticks = uint(plan['conditionalOrderTriggerSubticks'], 64)
        order.client_metadata = int(req.order_type == 'market')
    return MsgPlaceOrder(order=order)
