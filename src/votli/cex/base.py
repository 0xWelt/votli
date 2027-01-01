"""Shared asynchronous CEX lifecycle and request validation."""

from abc import ABC, abstractmethod
from copy import deepcopy
from decimal import localcontext
from inspect import signature
from typing import TYPE_CHECKING, ClassVar, Protocol, Self, overload

from votli import models as m
from votli import transport
from votli.cex.common import Row, export_history, positive, side
from votli.cex.runtime import UnsupportedError, capture, order_id, require_terminal


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextvars import Token

    from votli.cex.cancel import CancelAll
    from votli.cex.close import Close
    from votli.cex.settings import Settings
    from votli.cex.trailing import Trailing
    from votli.cex.trigger import Trigger


class InvalidRequestError(ValueError):
    """A command-level validation failure before any requests are sent."""


Registry = dict[str, dict[str, type[m.Request]]]
OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class CEX(ABC):
    """A session belongs to one exchange. Opening it performs no account lookup."""

    name: ClassVar[str]
    capabilities: ClassVar[m.Capabilities]
    product: ClassVar[str] = 'usdt_perpetual'
    operations: ClassVar[Registry] = OPERATIONS

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        self.sink = sink
        self.pool: transport.Pool | None = None

    async def __aenter__(self) -> Self:
        if self.pool is not None:
            raise RuntimeError('Already open')
        self.pool = transport.Pool(self.name)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self.pool is not None:
            await self.pool.session.close()
            self.pool = None

    @staticmethod
    async def _fees(symbol: str, *, spot: bool) -> Row:
        raise NotImplementedError

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        raise NotImplementedError

    async def _book(self, req: m.GetOrderBook) -> Row:
        raise NotImplementedError

    def scope(self) -> Token[transport.Pool]:
        if self.pool is None:
            raise RuntimeError('Open the exchange with async with')
        return transport.bind(self.pool)

    @abstractmethod
    async def execute(self, request: m.Request) -> m.Result: ...


class Module[T: CEX = CEX]:
    _registry: ClassVar[Registry] = OPERATIONS

    def __init__(self, exchange: T):
        self._exchange = exchange


class Operation[**P]:
    """Expose a validated request as an async method with the same keyword arguments."""

    def __init__(self, model: Callable[P, m.Request]):
        if not isinstance(model, type) or not issubclass(model, m.Request):
            raise TypeError('Expected a request model')
        self.model = model

    def __set_name__(self, owner: type[Module], name: str) -> None:
        self.name = name
        owner._registry.setdefault(owner.__name__.lower(), {})[name] = self.model

    @overload
    def __get__(self, module: None, owner: type[Module]) -> Self: ...

    @overload
    def __get__(self, module: Module, owner: type[Module]) -> Callable[P, Awaitable[m.Result]]: ...

    def __get__(
        self, module: Module | None, owner: type[Module]
    ) -> Self | Callable[P, Awaitable[m.Result]]:
        if module is None:
            return self

        async def call(*args: P.args, **kwargs: P.kwargs) -> m.Result:
            return await module._exchange.execute(self.model(*args, **kwargs))

        call.__name__ = self.name
        vars(call)['__signature__'] = signature(self.model).replace(return_annotation=m.Result)
        return call


class Market(Module['Derivative']):
    get_funding_rate = Operation(m.GetFundingRate)
    get_funding_rate_history = Operation(m.GetFundingRateHistory)
    get_recent_trades = Operation(m.GetRecentTrades)
    get_order_book = Operation(m.GetOrderBook)
    get_candles = Operation(m.GetCandles)
    get_open_interest = Operation(m.GetOpenInterest)
    get_mark_price = Operation(m.GetMarkPrice)
    get_index_price = Operation(m.GetIndexPrice)

    async def get_instrument(self, symbol: str) -> m.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope(), localcontext(prec=80):
            return await self._exchange._instrument(self._exchange.normalize_symbol(symbol))

    get_instruments = Operation(m.GetInstruments)
    get_ticker = Operation(m.GetTicker)


class Account(Module):
    adjust_isolated_margin = Operation(m.AdjustIsolatedMargin)
    get_position_mode = Operation(m.GetPositionMode)
    set_position_mode = Operation(m.SetPositionMode)
    get_margin_mode = Operation(m.GetMarginMode)
    set_margin_mode = Operation(m.SetMarginMode)
    get_leverage = Operation(m.GetLeverage)
    set_leverage = Operation(m.SetLeverage)
    get_max_order_size = Operation(m.GetMaxOrderSize)
    get_fee_rates = Operation(m.GetFeeRates)
    get_permissions = Operation(m.GetPermissions)
    get_balance = Operation(m.GetBalance)
    get_positions = Operation(m.GetPositions)
    get_position_history = Operation(m.GetPositionHistory)
    get_bills = Operation(m.GetBills)


class Trade(Module):
    close_position = Operation(m.ClosePosition)
    cancel_all_orders = Operation(m.CancelAllOrders)
    place_trailing_stop = Operation(m.PlaceTrailingStop)
    place_trigger_order = Operation(m.PlaceTriggerOrder)
    place_order = Operation(m.PlaceOrder)
    place_batch_orders = Operation(m.PlaceBatchOrders)
    place_ladder = Operation(m.PlaceLadder)
    get_order = Operation(m.GetOrder)
    get_order_history = Operation(m.GetOrderHistory)
    get_algo_order_history = Operation(m.GetAlgoOrderHistory)
    get_open_orders = Operation(m.GetOpenOrders)
    amend_batch_orders = Operation(m.AmendBatchOrders)
    amend_order = Operation(m.AmendOrder)
    cancel_order = Operation(m.CancelOrder)
    place_batch_algo_orders = Operation(m.PlaceBatchAlgoOrders)
    place_algo_order = Operation(m.PlaceAlgoOrder)
    get_algo_order = Operation(m.GetAlgoOrder)
    get_open_algo_orders = Operation(m.GetOpenAlgoOrders)
    amend_algo_order = Operation(m.AmendAlgoOrder)
    cancel_algo_order = Operation(m.CancelAlgoOrder)
    get_fills = Operation(m.GetFills)
    get_fill_history = Operation(m.GetFillHistory)


class NativeBatch(Protocol):
    async def run(self) -> int: ...


class Derivative(CEX):
    algo_batch: ClassVar[Callable[[m.PlaceBatchAlgoOrders], NativeBatch]]
    amend_batch: ClassVar[Callable[[m.AmendBatchOrders], NativeBatch]]
    settings: ClassVar[type[Settings]]
    cancellation: ClassVar[type[CancelAll]]
    closing: ClassVar[type[Close]]
    trigger: ClassVar[type[Trigger]]
    trailing: ClassVar[type[Trailing]]
    validate_order_id = staticmethod(order_id)

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @staticmethod
    @abstractmethod
    def normalize_symbol(symbol: str) -> str: ...

    @staticmethod
    @abstractmethod
    def validate_client_id(value: str) -> str: ...

    @staticmethod
    @abstractmethod
    async def _instrument(symbol: str) -> m.Instrument: ...

    @staticmethod
    async def _candles(symbol: str, interval: str, limit: int) -> list[Row]:
        raise NotImplementedError

    @staticmethod
    async def _funding(symbol: str, limit: int | None) -> list[Row]:
        raise NotImplementedError

    @staticmethod
    async def _max_size(req: m.GetMaxOrderSize) -> Row:
        raise NotImplementedError

    @staticmethod
    async def _interest(symbol: str) -> Row:
        raise NotImplementedError

    @staticmethod
    async def _reference(symbol: str, *, index: bool) -> tuple[object, object]:
        raise NotImplementedError

    @staticmethod
    def _parse_instrument(data: Row, /) -> m.Instrument:
        raise NotImplementedError

    @staticmethod
    async def _instruments() -> list[Row]:
        raise NotImplementedError

    @staticmethod
    @abstractmethod
    async def _permissions() -> int: ...

    @staticmethod
    @abstractmethod
    async def _read(args: m.ReadRequest) -> int: ...

    @staticmethod
    @abstractmethod
    async def _write(args: m.WriteRequest) -> int: ...

    def validate(self, request: m.Request) -> None:
        """Reject contradictory intent before transport or credential access."""
        if isinstance(request, m.FixedProtection):
            request.validate_legs()
        if isinstance(request, m.PlaceTriggerOrder):
            self.validate(request.underlying())
        if isinstance(request, m.GetMaxOrderSize):
            request.validate_terms()
        if isinstance(request, m.GetPositionHistory):
            request.window()
        if isinstance(request, m.Write) and request.submit and request.check:
            raise ValueError('Cannot submit and check together')
        if isinstance(request, m.LimitPolicy) and request.post_only and request.time_in_force:
            raise ValueError('Choose post-only or time in force')
        if isinstance(request, m.PlaceOrder):
            request.validate_order()
        if isinstance(request, (m.PlaceBatchOrders, m.PlaceLadder)) and request.side != side(
            request.position_side, opening=True
        ):
            raise ValueError('Only opening orders are supported for batches and ladders')
        if isinstance(request, m.Sized):
            request.validate_unit(
                self.capabilities.native_unit, explicit=self.capabilities.explicit_unit
            )
        self._validate_ids(request)

    def _validate_ids(self, request: m.Request) -> None:
        if isinstance(request, m.CancelOrder):
            for value in request.order_ids:
                self.validate_order_id(value)
        if isinstance(request, m.AmendBatchOrders):
            for change in request.changes():
                self.validate_order_id(change.order_id)
        if isinstance(request, m.AmendOrder):
            self.validate_order_id(request.order_id)
        if isinstance(request, (m.AmendAlgoOrder, m.CancelAlgoOrder)):
            self.validate_order_id(request.algo_id)
        if isinstance(request, (m.GetOrder, m.GetAlgoOrder)):
            if isinstance(request, m.GetOrder):
                identifier, client = request.order_id, request.client_id
            else:
                identifier, client = request.algo_id, request.algo_client_id
            if (identifier is None) == (client is None):
                raise ValueError('Specify one order reference')
            if identifier is not None:
                self.validate_order_id(identifier)
            elif client is not None:
                self.validate_client_id(client)

    async def _market_read(self, request: m.MarketRead) -> Row:
        from votli.cex.candles import series
        from votli.cex.funding import report
        from votli.cex.prices import reference_price

        spec = await self._instrument(request.symbol)
        if isinstance(request, m.GetOpenInterest):
            return {
                'action': request.operation,
                'instId': request.symbol,
                'baseUnit': spec.base,
                'quoteUnit': spec.quote,
                'data': [await self._interest(request.symbol)],
            }
        if isinstance(request, m.GetRecentTrades):
            return await self._trades(request) | {'baseUnit': spec.base, 'quoteUnit': spec.quote}
        if isinstance(request, m.GetOrderBook):
            return await self._book(request) | {'baseUnit': spec.base, 'quoteUnit': spec.quote}
        if isinstance(request, (m.GetFundingRate, m.GetFundingRateHistory)):
            limit = request.limit if isinstance(request, m.GetFundingRateHistory) else None
            return report(request, await self._funding(request.symbol, limit))
        if isinstance(request, m.GetCandles):
            return series(
                request, await self._candles(request.symbol, request.interval, request.limit)
            ) | {'quoteUnit': spec.quote, **({'baseUnit': spec.base} if spec.inverse else {})}
        price, timestamp = await self._reference(
            request.symbol, index=isinstance(request, m.GetIndexPrice)
        )
        return reference_price(request, price, timestamp)

    async def _account_read(self, request: m.GetFeeRates | m.GetMaxOrderSize) -> Row:
        require_terminal()
        spec = await self._instrument(request.symbol)
        if isinstance(request, m.GetFeeRates):
            return await self._fees(request.symbol, spot=False)
        if request.price is not None and positive(request.price) % spec.price_tick:
            raise ValueError('Price does not match tick')
        return {
            'instId': spec.symbol,
            'estimate': self.capabilities.max_size_scope != 'order_price_type',
            'data': [await self._max_size(request)],
        }

    async def _trade_action(self, request: m.Request) -> int:
        if isinstance(request, m.PlaceBatchAlgoOrders):
            return await type(self).algo_batch(request).run()
        if isinstance(request, m.AmendBatchOrders):
            return await type(self).amend_batch(request).run()
        if isinstance(request, m.ClosePosition):
            return await self.closing(request).run(self)
        if isinstance(request, m.CancelAllOrders):
            from votli.cex.cancel import cancel_all

            return await cancel_all(self, request)
        if isinstance(request, m.PlaceTrailingStop):
            return await self.trailing(request).run(self.name, self.product)
        if isinstance(request, m.PlaceTriggerOrder):
            trigger = self.trigger(request)
            trigger.inferred_direction = self.capabilities.trigger_direction == 'inferred'
            return await trigger.run(self.name, self.product)
        raise TypeError('Unsupported request')

    async def _catalog(self, request: m.GetInstruments) -> Row:
        from votli.cex.catalog import discover

        return discover(self._parse_instrument, request, await self._instruments())

    async def _dispatch(self, request: m.Request, record: Callable[[Row], None]) -> int:
        if isinstance(request, m.SettingRequest):
            from votli.cex.settings import setting

            return await setting(self, request)
        if isinstance(request, m.GetInstruments):
            record(await self._catalog(request))
            code = 0
        elif isinstance(request, m.MarketRead):
            record(await self._market_read(request))
            code = 0
        elif isinstance(request, (m.GetFeeRates, m.GetMaxOrderSize)):
            record(await self._account_read(request))
            code = 0
        elif isinstance(request, m.GetPermissions):
            code = await self._permissions()
        elif isinstance(request, m.WriteRequest):
            code = await self._write(request)
        elif isinstance(request, m.ReadRequest):
            code = await self._read(request)
        else:
            code = await self._trade_action(request)
        return code

    def _order_context(self, request: m.Request, event: Row) -> None:
        if isinstance(request, m.PositionedWrite) and request.one_way:
            event['positionMode'] = request.position_mode
            if isinstance(preview := event.get('cancelPreview'), str):
                event['cancelPreview'] = preview + ' --position-mode one-way'
        if isinstance(request, (m.PlaceOrder, m.PlaceTriggerOrder)):
            event['effect'] = request.action
            if request.reduce_only:
                event['reduceOnlyRequested'] = True
                event['reduceOnlyVia'] = (
                    'flag' if request.one_way else self.capabilities.hedge_reduce_only_via
                )
        if isinstance(request, m.FixedProtection) and (
            request.tp or request.sl or isinstance(request, m.PlaceAlgoOrder)
        ):
            event['protectionScope'] = (
                'position' if isinstance(request, m.PlaceAlgoOrder) else 'attached'
            )
            event['protectionVerified'] = False
        if isinstance(request, m.LimitPolicy):
            if request.post_only:
                event['postOnly'] = True
            elif request.time_in_force:
                event['timeInForce'] = request.time_in_force

    async def execute(self, request: m.Request) -> m.Result:
        # Pydantic model_copy and model_construct intentionally skip field validation.
        request = type(request).model_validate(request)
        try:
            self.validate(request)
            if isinstance(request, m.Symbol):
                request = request.model_copy(
                    update={'symbol': self.normalize_symbol(request.symbol)}
                )
            self.capabilities.check(request)
        except UnsupportedError:
            raise
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from None
        if (
            isinstance(request, m.PositionedWrite)
            and request.position_mode not in self.capabilities.position_modes
        ):
            raise UnsupportedError('Unsupported position mode', capability='position_mode')
        if isinstance(request, m.GetInstrument):
            with self.scope(), localcontext(prec=80):
                spec = await self._instrument(request.symbol)
            data = spec.model_dump(mode='json')
            if self.sink:
                self.sink(deepcopy(data))
            return m.Result(venue=self.name, action=request.operation, code=0, events=(data,))
        if isinstance(request, m.Sized):
            request.quantities(self.capabilities.native_unit)
        events: list[Row] = []

        def record(event: Row) -> None:
            if self.product != 'usdt_perpetual':
                event['product'] = self.product
            if not isinstance(
                request, (m.GetPermissions, m.GetFeeRates, m.SettingRequest, m.CancelAllOrders)
            ):
                event['quantityUnit'] = self.capabilities.native_unit.value
            if 'action' in event:
                event['action'] = request.operation
            self._order_context(request, event)
            if isinstance(request, m.Archive):
                if isinstance(request, m.GetPositionHistory):
                    from votli.cex.positions import position_history

                    event = position_history(
                        request, event, self.capabilities.position_history_kind
                    )
                event = export_history(event, request.export_dir)
            events.append(deepcopy(event))
            if self.sink:
                self.sink(deepcopy(event))

        with self.scope(), capture.set(record), localcontext(prec=80):
            code = await self._dispatch(request, record)
        return m.Result(venue=self.name, action=request.operation, code=code, events=tuple(events))
