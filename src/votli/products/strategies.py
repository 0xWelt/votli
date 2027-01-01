"""Native execution strategies. A parent state alone cannot establish child fills."""

from abc import ABC, abstractmethod
from typing import Literal

from pydantic import Field

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.capabilities import OrderFeatures, require_feature
from votli.core.events import emit
from votli.core.values import Row, number, positive


class GetStrategy(m.Symbol):
    strategy_id: str | None = Field(default=None, min_length=1, max_length=64)
    strategy_client_id: str | None = Field(default=None, min_length=1, max_length=64)
    child_order_id: str | None = Field(default=None, min_length=1, max_length=64)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)
    history_page: int | None = Field(default=None, ge=1)


class Support(m.Model):
    types: tuple[str, ...]
    children: Literal['order_ids', 'cursor', 'page']
    client: bool = False


class StrategyFeatures(OrderFeatures):
    strategy: Support | None = Field(default=None, exclude_if=lambda v: v is None)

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


def next_cursor(req: GetStrategy, value: object) -> str | None:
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

    async def run(self, req: GetStrategy) -> int:
        require_terminal()
        data = await self.inspect(req)
        if data.get('type') not in self.support.types:
            raise ValueError('Unexpected strategy type')
        if self.product == 'spot':
            data['quantityUnit'] = 'base'
        emit(venue=self.venue, action=req.operation, instId=req.symbol, **data)
        return 0
