"""Native execution strategies. A parent state alone cannot establish child fills."""

import asyncio
from abc import ABC, abstractmethod
from shlex import quote
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.capabilities import OrderFeatures, require_feature
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.events import emit, receipt_exit
from votli.core.values import Row, number, positive
from votli.products.market.expiry import active
from votli.products.receipts import trade_prefix


if TYPE_CHECKING:
    from votli.products.derivatives.base import Derivative
    from votli.products.spot.base import Spot


class CancelStrategy(m.Write, m.Symbol):
    strategy_id: str = Field(min_length=1, max_length=64)


class GetStrategy(m.Symbol):
    strategy_id: str | None = Field(default=None, min_length=1, max_length=64)
    strategy_client_id: str | None = Field(default=None, min_length=1, max_length=64)
    child_order_id: str | None = Field(default=None, min_length=1, max_length=64)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)
    history_page: int | None = Field(default=None, ge=1)


class GetStrategies(m.Symbol):
    strategy_type: Literal['twap', 'iceberg']
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)


StrategyRequest = GetStrategy | GetStrategies | CancelStrategy


class Support(m.Model):
    types: tuple[str, ...]
    children: Literal['order_ids', 'cursor', 'page']
    client: bool = False


class StrategyFeatures(OrderFeatures):
    strategy: Support | None = Field(default=None, exclude_if=lambda v: v is None)

    def choices(self, model: type[m.Request], name: str) -> tuple[object, ...]:
        if model is GetStrategies and name == 'strategy_type' and self.strategy:
            return self.strategy.types
        return super().choices(model, name)

    def visible(self, model: type[m.Request], name: str) -> bool:
        if model is GetStrategy and self.strategy:
            return {
                'strategy_client_id': self.strategy.client,
                'cursor': self.strategy.children != 'order_ids',
                'child_order_id': self.strategy.children == 'order_ids',
                'history_page': self.strategy.children == 'page',
            }.get(name, True)
        return super().visible(model, name)

    def check(self, request: m.Request) -> None:
        super().check(request)
        if isinstance(request, GetStrategies):
            require_feature(
                request.strategy_type in self.choices(GetStrategies, 'strategy_type'),
                'strategy_type',
            )
        if isinstance(request, GetStrategy):
            if (request.strategy_id is None) == (request.strategy_client_id is None):
                raise ValueError('Specify one strategy reference')
            for key in ('strategy_client_id', 'child_order_id', 'cursor', 'history_page'):
                if getattr(request, key) is not None:
                    require_feature(self.visible(GetStrategy, key), key)


def progress(total: object, filled: object) -> Row:
    remaining = positive(total) - number(filled)
    if remaining < 0:
        raise ValueError('Strategy fills exceed requested size')
    return {'quantity': total, 'filled': filled, 'remaining': format(remaining, 'f')}


def next_cursor(req: GetStrategy | GetStrategies, value: object) -> str | None:
    if value in ('', None):
        return None
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or len(value) > 2048
        or value == req.cursor
    ):
        raise ValueError('Invalid strategy cursor')
    return value


class Strategy(ABC):
    venue: str
    support: Support

    def __init__(self, product: str):
        self.product = product

    @abstractmethod
    async def inspect(self, req: GetStrategy) -> Row: ...

    async def candidates(self, _req: GetStrategies, /) -> tuple[list[Row], str | None]:
        raise UnsupportedError('Strategy listing unavailable')

    async def run(self, req: GetStrategy | GetStrategies) -> int:
        require_terminal()
        if isinstance(req, GetStrategies):
            items, cursor = await self.candidates(req)
            if len({r['strategyId'] for r in items}) != len(items) or any(
                r['type'] != req.strategy_type for r in items
            ):
                raise ValueError('Duplicate or mismatched strategy')
            data: Row = {
                'data': items,
                'nextCursor': cursor,
                'matchConfirmed': False,
                'warning': 'Candidates only. Verify the exact strategy ID and its fills before acting.',
            }
        else:
            data = await self.inspect(req)
            if data.get('type') not in self.support.types:
                raise ValueError('Unexpected strategy type')
        if self.product == 'spot':
            data['quantityUnit'] = 'base'
        emit(venue=self.venue, action=req.operation, instId=req.symbol, **data)
        return 0


class Managed(Strategy):
    active_states: tuple[str, ...]
    final_states: tuple[str, ...]

    @staticmethod
    @abstractmethod
    def validate_id(value: str) -> str: ...

    @abstractmethod
    async def current(self, req: GetStrategy) -> Row: ...

    @abstractmethod
    async def stop(self, sid: str) -> Row: ...


async def execute(venue: Derivative | Spot, req: StrategyRequest) -> int:
    api = venue.strategy(venue.product)
    if isinstance(req, (GetStrategy, GetStrategies)):
        return await api.run(req)
    if not isinstance(api, Managed):
        raise UnsupportedError('Cannot manage this strategy')
    sid = api.validate_id(req.strategy_id)
    ref = GetStrategy(symbol=req.symbol, strategy_id=sid)
    plan: Row = {
        'venue': api.venue,
        'action': req.operation,
        'instId': req.symbol,
        'strategyId': sid,
        'warning': 'Stopping the strategy can cancel open children. Check in-flight fills separately.',
        'lookup': f'{trade_prefix(api.venue, api.product)} get-strategy --symbol {quote(req.symbol)} --strategy-id {quote(sid)}',
        'productChecked': req.submit or req.check,
    }
    if req.submit:
        require_terminal()
    deadline = None
    if req.submit or req.check:
        spec = await venue.market.get_instrument(req.symbol)
        deadline = getattr(spec, 'expires_at', None)
    if not req.submit:
        emit(**plan, status='preview')
        return 0
    before = await api.current(ref)
    if before.get('strategyId') != sid or before.get('state') not in api.active_states:
        raise ValueError('Strategy is not active')
    if before != await api.current(ref):
        raise ValueError('Strategy changed during preflight')
    if deadline is not None:
        active(deadline)
    require_terminal()
    emit(**plan, status='preview', before=before)
    ack: Row = {}
    after: Row | None = None
    status = 'unknown'
    try:
        ack = await api.stop(sid)
        if ack.get('status') == 'rejected':
            status = 'rejected'
        elif ack.get('status') == 'accepted':
            after = await api.current(ref)
            if (
                after.get('state') in api.final_states
                and all(
                    after.get(key) == before.get(key)
                    for key in ('strategyId', 'type', 'side', 'quantity')
                )
                and number(after.get('filled')) >= number(before.get('filled'))
            ):
                status = 'accepted'
    except (
        ValueError,
        TypeError,
        ArithmeticError,
        KeyError,
        IndexError,
        RejectedError,
        OSError,
        EOFError,
        KeyboardInterrupt,
        asyncio.CancelledError,
    ):
        status = 'unknown'
    emit(
        **plan,
        status=status,
        before=before,
        ack=ack,
        after=after,
        terminalVerified=status == 'accepted',
    )
    return receipt_exit(status)
