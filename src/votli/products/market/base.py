"""Market and fee queries shared by cash and derivative order books."""

from typing import TYPE_CHECKING, ClassVar


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row
    from votli.products.market.candles import Grid


class BookReads:
    candle_grid: ClassVar[Grid | None] = None

    @staticmethod
    async def _fees(symbol: str, *, spot: bool) -> Row:
        raise NotImplementedError

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        raise NotImplementedError

    async def _book(self, req: m.GetOrderBook) -> Row:
        raise NotImplementedError
