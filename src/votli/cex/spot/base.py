"""The same market, account and trade entry points, with a cash-only command registry."""

import asyncio
import re
from abc import abstractmethod
from copy import deepcopy
from decimal import localcontext
from typing import TYPE_CHECKING, ClassVar, TypedDict
from uuid import uuid4

from votli import models as m
from votli.cex import candles
from votli.cex.base import CEX, InvalidRequestError, Module, Operation
from votli.cex.catalog import discover
from votli.cex.common import Row, export_history, positive
from votli.cex.orders import Ack
from votli.cex.rest import identifier, one, text
from votli.cex.runtime import (
    RejectedError,
    UnsupportedError,
    capture,
    emit,
    order_id,
    receipt_exit,
    require_terminal,
)
from votli.cex.spot import models as s


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.base import Registry

OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Pair(TypedDict):
    venue: str
    symbol: str
    base: str
    quote: str


class Market(Module['Spot']):
    _registry = OPERATIONS
    get_instruments = Operation(m.GetInstruments)
    get_ticker = Operation(m.GetTicker)
    get_recent_trades = Operation(m.GetRecentTrades)
    get_order_book = Operation(m.GetOrderBook)
    get_candles = Operation(m.GetCandles)

    async def get_instrument(self, symbol: str) -> s.Instrument:
        venue = self._exchange
        venue.capabilities.require(m.GetInstrument)
        with venue.scope():
            return await venue.instrument(venue.normalize(symbol))


class Account(Module['Spot']):
    _registry = OPERATIONS
    get_fee_rates = Operation(m.GetFeeRates)
    get_balance = Operation(s.GetBalance)
    get_bills = Operation(s.GetBills)


class Trade(Module['Spot']):
    _registry = OPERATIONS
    place_order = Operation(s.PlaceOrder)
    cancel_order = Operation(s.CancelOrder)
    get_order = Operation(m.GetOrder)
    get_open_orders = Operation(s.GetOpenOrders)
    get_fills = Operation(m.GetFills)
    get_fill_history = Operation(m.GetFillHistory)
    get_order_history = Operation(m.GetOrderHistory)


def supported(
    *,
    recent_trades_limit: int,
    book_limit: int,
    intervals: dict[str, str],
    limit: int,
    buy: tuple[s.Unit, ...],
    sell: tuple[s.Unit, ...],
    tif: tuple[m.TimeInForce, ...] = ('gtc', 'ioc', 'fok'),
    post_only: bool = True,
    fees: bool = True,
    fill_history: bool = False,
    order_history: bool = False,
    bills: bool = False,
    book_depths: tuple[int, ...] = (),
) -> s.Capabilities:
    return s.Capabilities(
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetRecentTrades,
                m.GetOrderBook,
                m.GetCandles,
                *([m.GetFeeRates] if fees else []),
                s.GetBalance,
                *([s.GetBills] if bills else []),
                s.PlaceOrder,
                s.CancelOrder,
                m.GetOrder,
                s.GetOpenOrders,
                m.GetFills,
                *([m.GetFillHistory] if fill_history else []),
                *([m.GetOrderHistory] if order_history else []),
            }
        ),
        market_buy_units=buy,
        market_sell_units=sell,
        candle_intervals=tuple(intervals),
        candle_limit=limit,
        recent_trades_limit=recent_trades_limit,
        book_limit=book_limit,
        time_in_force=tif,
        post_only=post_only,
        book_depths=book_depths,
    )


class Spot(CEX):
    product = 'spot'
    operations = OPERATIONS
    separator: ClassVar[str] = ''
    fill_warning: ClassVar[str] = ''
    validate_id = staticmethod(order_id)
    validate_client = staticmethod(identifier)

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def normalize(cls, value: str) -> str:
        coin = r'[A-Z0-9\u3400-\u9fff]{1,32}'
        if not re.fullmatch(coin + re.escape(cls.separator) + coin, value):
            raise ValueError('Expected the native cash trading pair')
        return value

    @classmethod
    def pair(cls, raw: Row, symbol: str, base: str, quote: str) -> Pair:
        name = cls.normalize(text(raw.get(symbol)))
        lhs = s.asset(raw.get(base))
        rhs = s.asset(raw.get(quote))
        if name != (lhs + cls.separator + rhs).upper() or lhs.upper() == rhs.upper():
            raise ValueError('Spot pair identity mismatch')
        return {'venue': cls.name, 'symbol': name, 'base': lhs, 'quote': rhs}

    @classmethod
    @abstractmethod
    def parse(cls, entry: Row) -> s.Instrument: ...

    @abstractmethod
    async def catalog(self, symbol: str | None) -> list[Row]: ...

    async def instrument(self, symbol: str) -> s.Instrument:
        spec = self.parse(one(await self.catalog(symbol)))
        if spec.symbol != symbol:
            raise ValueError('Unexpected spot instrument')
        return spec

    @abstractmethod
    async def ticker(self, symbol: str) -> Row: ...

    @abstractmethod
    async def bars(self, req: m.GetCandles) -> list[Row]: ...

    @abstractmethod
    def authorize(self) -> None: ...

    @abstractmethod
    async def balance(self, asset: str | None) -> list[Row]: ...

    @abstractmethod
    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]: ...

    async def bills(self, asset: str) -> Row:
        raise NotImplementedError

    async def order_history(self, symbol: str) -> Row:
        raise NotImplementedError

    async def fill_history(self, symbol: str) -> Row:
        raise NotImplementedError

    @staticmethod
    def new_id() -> str:
        return uuid4().hex

    @abstractmethod
    def payload(self, req: s.PlaceOrder, client: str) -> Row: ...

    @staticmethod
    def preview_order(payload: Row) -> Row:
        return payload

    @abstractmethod
    async def place(self, req: s.PlaceOrder, payload: Row, client: str, /) -> Ack: ...

    @abstractmethod
    async def cancel(self, symbol: str, oid: str) -> Ack: ...

    def validate(self, req: m.Request) -> None:
        if isinstance(req, m.Symbol):
            self.normalize(req.symbol)
        if isinstance(req, m.Write) and req.submit and req.check:
            raise ValueError('Cannot submit and check together')
        if isinstance(req, s.PlaceOrder):
            req.validate_order()
        if isinstance(req, s.CancelOrder):
            for oid in req.order_ids:
                self.validate_id(oid)
        if isinstance(req, m.GetOrder):
            if (req.order_id is None) == (req.client_id is None):
                raise ValueError('Specify one spot order reference')
            if req.order_id is not None:
                self.validate_id(req.order_id)
            if req.client_id is not None:
                self.validate_client(req.client_id)

    async def read(self, req: m.Request) -> Row:
        if isinstance(req, m.GetInstruments):
            return discover(self.parse, req, await self.catalog(None))
        if isinstance(req, m.GetInstrument):
            return (await self.instrument(req.symbol)).model_dump(mode='json')
        if isinstance(req, m.GetTicker):
            spec = await self.instrument(req.symbol)
            tick = await self.ticker(req.symbol)
            positive(tick.get('lastPrice'))
            return {'instId': req.symbol, 'data': [tick], 'base': spec.base, 'quote': spec.quote}
        if isinstance(req, (m.GetOrderBook, m.GetRecentTrades)):
            spec = await self.instrument(req.symbol)
            result = (
                await self._book(req)
                if isinstance(req, m.GetOrderBook)
                else await self._trades(req)
            )
            return result | {
                'quantityUnit': 'base',
                'baseUnit': spec.base,
                'quoteUnit': spec.quote,
            }
        if isinstance(req, m.GetCandles):
            spec = await self.instrument(req.symbol)
            return candles.series(req, await self.bars(req)) | {
                'quoteUnit': spec.quote,
                'baseUnit': spec.base,
            }
        return await self._private_read(req)

    async def _private_read(self, req: m.Request) -> Row:
        require_terminal()
        if isinstance(req, m.GetFeeRates):
            await self.instrument(req.symbol)
            return await self._fees(req.symbol, spot=True)
        self.authorize()
        if isinstance(req, s.GetBills):
            return await self.bills(req.asset.upper())
        if isinstance(req, m.GetOrderHistory):
            return await self.order_history(req.symbol)
        if isinstance(req, m.GetFillHistory):
            archive = await self.fill_history(req.symbol)
            if self.fill_warning:
                archive.update(fundingModeVerified=False, warning=self.fill_warning)
            return archive
        if isinstance(req, s.GetBalance):
            balances = await self.balance(req.asset)
            assets = [s.asset(i.get('asset')) for i in balances]
            if len(set(assets)) != len(assets) or (
                req.asset and any(i.upper() != req.asset.upper() for i in assets)
            ):
                raise ValueError('Wrong spot asset in balance response')
            return {'data': balances}
        if isinstance(req, (m.GetOrder, s.GetOpenOrders, m.GetFills)):
            entries = await self.orders(req)
            output: Row = {'instId': req.symbol, 'data': entries}
            if isinstance(req, m.GetFills) and self.fill_warning:
                output.update(fundingModeVerified=False, warning=self.fill_warning)
            if isinstance(req, m.GetOrder):
                verify(one(entries), req)
            else:
                if len(entries) > req.limit:
                    raise ValueError('Too many spot records')
                output['possiblyTruncated'] = len(entries) == req.limit
            return output
        raise UnsupportedError('Operation unavailable on spot')

    async def preflight(self, req: s.PlaceOrder | s.CancelOrder, plan: Row) -> None:
        if req.submit or req.check:
            spec = await self.instrument(req.symbol)
            plan.update(base=spec.base, quote=spec.quote)
            if isinstance(req, s.PlaceOrder):
                spec.validate_order(req)
        if req.submit:
            self.authorize()
        if req.submit and isinstance(req, s.CancelOrder):
            lookup = m.GetOrder(symbol=req.symbol, order_id=req.order_ids[0])
            current = one(await self.orders(lookup))
            verify(current, lookup)
            if current.get('state') not in ('live', 'partially_filled'):
                raise ValueError('Expected an active cash order')
            plan['current'] = current

    async def write(self, req: s.PlaceOrder | s.CancelOrder) -> int:
        placing = isinstance(req, s.PlaceOrder)
        client = self.new_id() if placing else None
        oid = req.order_ids[0] if isinstance(req, s.CancelOrder) else None
        plan: Row = {
            'scope': 'cash',
            'instId': req.symbol,
            'environment': 'live' if req.submit else 'public' if req.check else 'offline',
            'productChecked': req.submit or req.check,
        }
        if req.submit:
            require_terminal()
        if isinstance(req, s.PlaceOrder):
            payload = self.payload(req, text(client))
            plan.update(
                order=self.preview_order(payload),
                quantityUnit=req.unit,
                side=req.side,
                quantity=req.quantity,
                clOrdId=client,
            )
        else:
            plan['ordId'] = oid
        await self.preflight(req, plan)
        emit(**plan, status='preview')
        if not req.submit:
            return 0
        try:
            require_terminal()
            if isinstance(req, s.PlaceOrder):
                ack = await self.place(req, payload, text(client))
            else:
                ack = await self.cancel(req.symbol, text(oid))
        except asyncio.CancelledError:
            self.report(req, Ack(), oid, client)
            raise
        except (
            ValueError,
            KeyError,
            RejectedError,
            OSError,
            EOFError,
            TypeError,
            ArithmeticError,
            IndexError,
            KeyboardInterrupt,
        ):
            ack = Ack()
        return self.report(req, ack, oid, client)

    def report(
        self, req: s.PlaceOrder | s.CancelOrder, ack: Ack, oid: str | None, client: str | None
    ) -> int:
        oid = ack.order_id or oid
        lookup = f'vt --venue {self.name} --product spot trade get-order --symbol {req.symbol} '
        lookup += f'--order-id {oid}' if oid else f'--client-id {client}'
        emit(
            instId=req.symbol,
            ordId=oid,
            clOrdId=client,
            status=ack.status,
            code=ack.code,
            lookup=lookup,
            warning='Verify fills and balances separately. Never automatically retry an uncertain order.',
        )
        return receipt_exit(ack.status)

    async def execute(self, request: m.Request) -> m.Result:
        request = type(request).model_validate(request)
        self.capabilities.require(type(request))
        try:
            self.validate(request)
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from None
        self.capabilities.check(request)
        events = []

        def record(event: Row) -> None:
            event.update(venue=self.name, product=self.product, action=request.operation)
            if isinstance(request, (m.Archive, s.GetBills)):
                event = export_history(event, request.export_dir)
            if isinstance(request, s.PlaceOrder):
                event['quantityUnit'] = request.unit
            events.append(deepcopy(event))
            if self.sink:
                self.sink(deepcopy(event))

        with self.scope(), capture.set(record), localcontext(prec=80):
            if isinstance(request, (s.PlaceOrder, s.CancelOrder)):
                code = await self.write(request)
            else:
                record(await self.read(request))
                code = 0
        return m.Result(venue=self.name, action=request.operation, code=code, events=tuple(events))


def verify(item: Row, req: m.GetOrder) -> None:
    if (
        item.get('instId') != req.symbol
        or not item.get('ordId')
        or (req.order_id is not None and item.get('ordId') != req.order_id)
        or (req.client_id is not None and item.get('clOrdId') != req.client_id)
    ):
        raise ValueError('Mismatched cash order reference')
