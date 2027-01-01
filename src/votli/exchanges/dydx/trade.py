"""Direct dYdX native limit orders with explicit price, lifetime and account scope."""

from decimal import localcontext
from typing import TYPE_CHECKING, Literal, Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.values import Row, positive
from votli.exchanges.dydx import market, node, read
from votli.exchanges.dydx.indexer import uint


if TYPE_CHECKING:
    from google.protobuf.message import Message


SHORT_WINDOW = 40
LONG_WINDOW_DAYS = 95


class Action(m.Write, read.Subaccount, m.Symbol):
    submit: bool = Field(
        default=False, description='Verify a direct external signature and broadcast once.'
    )
    client_id: int = Field(ge=0, lt=1 << 32)
    clob_pair_id: int = Field(ge=0, lt=1 << 32)
    order_flags: int = Field(ge=0, lt=1 << 32, description='0 for short-term, 64 for long-term')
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


async def prepare(req: Action) -> Row:
    if req.order_flags not in (0, 64):
        raise UnsupportedError('Unsupported dYdX order flags', capability='order_flags')
    if isinstance(req, PlaceOrder):
        if req.order_type != 'limit':
            raise UnsupportedError('No synthetic market order', capability='market_order')
        if req.order_flags and req.time_in_force == 'ioc':
            raise UnsupportedError('Stateful orders cannot be IOC', capability='time_in_force')
        positive(req.price)
        positive(req.quantity)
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
    if req.submit or req.check:
        spec, _ = await market.instrument(req.symbol)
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
            plan['subticks'] = scaled(req.price, spec.price_exponent, spec.subticks_per_tick)
        expiry(req, await node.head())
        plan['instrumentChecked'] = True
    return plan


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
    return MsgPlaceOrder(order=order)
