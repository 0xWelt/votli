"""Derivative modules and request validation."""

from abc import abstractmethod
from decimal import localcontext
from typing import TYPE_CHECKING, ClassVar, Protocol

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.exchange import Exchange, Module, Operation, Registry, Subscription
from votli.core.values import Row, positive
from votli.products import strategies
from votli.products.derivatives import account as accounts
from votli.products.derivatives import models as dm
from votli.products.derivatives.models import side
from votli.products.history import export_history
from votli.products.market.base import BookReads
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.products.cancel import CancelAll
    from votli.products.derivatives.capabilities import DerivativeCapabilities
    from votli.products.derivatives.close import Close
    from votli.products.derivatives.settings import Settings
    from votli.products.derivatives.trailing import Trailing
    from votli.products.derivatives.trigger import Trigger


OPERATIONS: Registry = {
    'market': {'get_instrument': m.GetInstrument},
    'account': dict(accounts.OPERATIONS['account']),
}


class Market(Module['Derivative']):
    _registry = OPERATIONS
    get_funding_rate = Operation(m.GetFundingRate)
    get_funding_rate_history = Operation(m.GetFundingRateHistory)
    get_recent_trades = Operation(m.GetRecentTrades)
    watch_trades = Subscription(m.WatchTrades)
    watch_ticker = Subscription(m.WatchTicker)
    watch_mark_price = Subscription(m.WatchMarkPrice)
    watch_index_price = Subscription(m.WatchIndexPrice)
    watch_funding_rate = Subscription(m.WatchFundingRate)
    watch_candles = Subscription(m.WatchCandles)
    watch_open_interest = Subscription(m.WatchOpenInterest)
    watch_liquidations = Subscription(m.WatchLiquidations)
    watch_order_book = Subscription(m.WatchOrderBook)
    get_order_book = Operation(m.GetOrderBook)
    get_candles = Operation(m.GetCandles)
    get_open_interest = Operation(m.GetOpenInterest)
    get_position_tiers = Operation(dm.GetPositionTiers)
    get_long_short_ratio = Operation(dm.GetLongShortRatio)
    get_mark_price = Operation(m.GetMarkPrice)
    get_index_price = Operation(m.GetIndexPrice)

    async def get_instrument(self, symbol: str) -> dm.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope(), localcontext(prec=80):
            return await self._exchange._instrument(self._exchange.normalize_symbol(symbol))

    get_instruments = Operation(m.GetInstruments)
    get_ticker = Operation(m.GetTicker)


class Account(accounts.Account):
    _registry = OPERATIONS
    get_bills = Operation(m.GetBills)


class Trade(Module):
    _registry = OPERATIONS
    watch_orders = Subscription(m.WatchOrders)
    watch_fills = Subscription(m.WatchFills)
    watch_algo_orders = Subscription(m.WatchAlgoOrders)
    close_position = Operation(dm.ClosePosition)
    cancel_all_orders = Operation(m.CancelAllOrders)
    place_trailing_stop = Operation(dm.PlaceTrailingStop)
    place_trigger_order = Operation(dm.PlaceTriggerOrder)
    get_strategy = Operation(strategies.GetStrategy)
    place_twap_order = Operation(strategies.PlaceTwapOrder)
    place_iceberg_order = Operation(strategies.PlaceIcebergOrder)
    get_strategies = Operation(strategies.GetStrategies)
    cancel_strategy = Operation(strategies.CancelStrategy)
    place_order = Operation(dm.PlaceOrder)
    place_batch_orders = Operation(dm.PlaceBatchOrders)
    place_ladder = Operation(dm.PlaceLadder)
    get_order = Operation(m.GetOrder)
    get_order_history = Operation(m.GetOrderHistory)
    get_algo_order_history = Operation(dm.GetAlgoOrderHistory)
    get_open_orders = Operation(m.GetOpenOrders)
    amend_batch_orders = Operation(dm.AmendBatchOrders)
    amend_order = Operation(dm.AmendOrder)
    cancel_order = Operation(dm.CancelOrder)
    place_batch_algo_orders = Operation(dm.PlaceBatchAlgoOrders)
    place_algo_order = Operation(dm.PlaceAlgoOrder)
    get_algo_order = Operation(dm.GetAlgoOrder)
    get_open_algo_orders = Operation(dm.GetOpenAlgoOrders)
    amend_algo_order = Operation(dm.AmendAlgoOrder)
    cancel_algo_order = Operation(dm.CancelAlgoOrder)
    get_fills = Operation(m.GetFills)
    get_fill_history = Operation(m.GetFillHistory)


class NativeBatch(Protocol):
    async def run(self) -> int: ...


class Derivative[AccountT: accounts.Account = accounts.Account](Exchange, BookReads):
    product = 'usdt_perpetual'
    operations = OPERATIONS
    market_type: ClassVar[type[Market]] = Market
    _account_type: type[AccountT]
    trade_type: ClassVar[type[Trade]] = Trade
    capabilities: DerivativeCapabilities
    algo_batch: ClassVar[Callable[[dm.PlaceBatchAlgoOrders], NativeBatch]]
    amend_batch: ClassVar[Callable[[dm.AmendBatchOrders], NativeBatch]]
    strategy: ClassVar[type[strategies.Strategy]]
    settings: ClassVar[type[Settings]]
    cancellation: ClassVar[type[CancelAll]]
    closing: ClassVar[type[Close]]
    trigger: ClassVar[type[Trigger]]
    trailing: ClassVar[type[Trailing]]
    validate_order_id = staticmethod(order_id)

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = self.market_type(self)
        self._account = self._account_type(self)
        self.trade = self.trade_type(self)

    @property
    def account(self) -> AccountT:
        return self._account

    @staticmethod
    @abstractmethod
    def normalize_symbol(symbol: str) -> str: ...

    @staticmethod
    @abstractmethod
    def validate_client_id(value: str) -> str: ...

    @staticmethod
    @abstractmethod
    async def _instrument(symbol: str) -> dm.Instrument: ...

    @staticmethod
    async def _candles(req: m.GetCandles) -> list[Row]:
        raise NotImplementedError

    @staticmethod
    async def _funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
        raise NotImplementedError

    @staticmethod
    async def _brackets(spec: dm.Instrument) -> Row:
        raise NotImplementedError

    @staticmethod
    async def _max_size(req: dm.GetMaxOrderSize) -> Row:
        raise NotImplementedError

    @staticmethod
    async def _long_short(spec: dm.Instrument, sample: str, period: str, limit: int) -> Row:
        raise NotImplementedError

    @staticmethod
    async def _tiers(req: dm.GetPositionTiers, spec: dm.Instrument) -> Row:
        raise NotImplementedError

    @staticmethod
    async def _interest(symbol: str) -> Row:
        raise NotImplementedError

    @staticmethod
    async def _reference(symbol: str, *, index: bool) -> tuple[object, object]:
        raise NotImplementedError

    @staticmethod
    def _parse_instrument(data: Row, /) -> dm.Instrument:
        raise NotImplementedError

    @staticmethod
    async def _instruments() -> list[Row]:
        raise NotImplementedError

    @staticmethod
    @abstractmethod
    async def _permissions() -> int: ...

    @staticmethod
    @abstractmethod
    async def _read(args: dm.ReadRequest) -> int: ...

    @staticmethod
    @abstractmethod
    async def _write(args: dm.WriteRequest) -> int: ...

    def validate(self, request: m.Request) -> None:
        """Reject contradictory intent before transport or credential access."""
        if isinstance(request, m.FixedProtection):
            request.validate_legs()
        if isinstance(request, dm.PlaceTriggerOrder):
            self.validate(request.underlying())
        if isinstance(request, dm.GetMaxOrderSize):
            request.validate_terms()
        if isinstance(request, dm.GetPositionHistory):
            request.window()
        if isinstance(request, m.LimitPolicy) and request.post_only and request.time_in_force:
            raise ValueError('Choose post-only or time in force')
        if isinstance(request, dm.PlaceOrder):
            request.validate_order()
            if request.client_id is not None:
                self.validate_client_id(request.client_id)
        if isinstance(request, (dm.PlaceBatchOrders, dm.PlaceLadder)) and request.side != side(
            request.position_side, opening=True
        ):
            raise ValueError('Only opening orders are supported for batches and ladders')
        if isinstance(request, dm.Sized):
            request.quantities(
                self.capabilities.native_unit, explicit=self.capabilities.explicit_unit
            )
        self._validate_ids(request)

    def _validate_ids(self, request: m.Request) -> None:
        if isinstance(request, dm.CancelOrder):
            for value in request.order_ids:
                self.validate_order_id(value)
        if isinstance(request, dm.AmendBatchOrders):
            for change in request.changes():
                self.validate_order_id(change.order_id)
        if isinstance(request, dm.AmendOrder):
            self.validate_order_id(request.order_id)
        if isinstance(request, (dm.AmendAlgoOrder, dm.CancelAlgoOrder)):
            self.validate_order_id(request.algo_id)
        if isinstance(request, (m.GetOrder, dm.GetAlgoOrder)):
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

    async def _statistics(
        self,
        request: m.GetOpenInterest | dm.GetPositionTiers | dm.GetLongShortRatio,
        spec: dm.Instrument,
    ) -> Row:
        if isinstance(request, dm.GetPositionTiers):
            return await self._tiers(request, spec) | {'instId': spec.symbol}
        if isinstance(request, dm.GetLongShortRatio):
            caps = self.capabilities
            return await self._long_short(
                spec,
                request.sample or caps.long_short_samples[0],
                request.period or caps.long_short_periods[0],
                request.limit,
            )
        return {
            'action': request.operation,
            'instId': request.symbol,
            'baseUnit': spec.base,
            'quoteUnit': spec.quote,
            'data': [await self._interest(request.symbol)],
        }

    async def _market_read(self, request: dm.MarketRead) -> Row:
        from votli.products.market.candles import fetch
        from votli.products.market.funding import report
        from votli.products.market.prices import reference_price

        spec = await self._instrument(request.symbol)
        if isinstance(request, (m.GetOpenInterest, dm.GetPositionTiers, dm.GetLongShortRatio)):
            return await self._statistics(request, spec)
        if isinstance(request, (m.GetRecentTrades, m.GetOrderBook)):
            report_data = await (
                self._trades(request)
                if isinstance(request, m.GetRecentTrades)
                else self._book(request)
            )
            return report_data | {'baseUnit': spec.base, 'quoteUnit': spec.quote}
        if isinstance(request, (m.GetFundingRate, m.GetFundingRateHistory)):
            return report(request, await self._funding(request))
        if isinstance(request, m.GetCandles):
            return await fetch(request, self._candles, self.candle_grid) | {
                'quoteUnit': spec.quote,
                **({'baseUnit': spec.base} if spec.inverse else {}),
            }
        price, timestamp = await self._reference(
            request.symbol, index=isinstance(request, m.GetIndexPrice)
        )
        return reference_price(request, price, timestamp)

    async def _account_read(
        self, request: m.GetFeeRates | dm.GetMaxOrderSize | dm.GetLeverageBrackets
    ) -> Row:
        require_terminal()
        spec = await self._instrument(request.symbol)
        if isinstance(request, dm.GetLeverageBrackets):
            return await self._brackets(spec)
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
        if isinstance(request, dm.PlaceBatchAlgoOrders):
            return await type(self).algo_batch(request).run()
        if isinstance(request, dm.AmendBatchOrders):
            return await type(self).amend_batch(request).run()
        if isinstance(request, dm.ClosePosition):
            return await self.closing(request).run(self)
        if isinstance(request, m.CancelAllOrders):
            from votli.products.cancel import cancel_all

            return await cancel_all(self, request)
        if isinstance(request, dm.PlaceTrailingStop):
            return await self.trailing(request).run(type(self))
        if isinstance(request, dm.PlaceTriggerOrder):
            trigger = self.trigger(request)
            trigger.inferred_direction = self.capabilities.trigger_direction == 'inferred'
            return await trigger.run(type(self))
        raise TypeError('Unsupported request')

    async def _catalog(self, request: m.GetInstruments) -> Row:
        from votli.products.market.catalog import discover

        return discover(self._parse_instrument, request, await self._instruments())

    @staticmethod
    async def _precheck(_request: dm.PlaceOrder, /) -> Row:
        raise UnsupportedError('order_precheck')

    async def _dispatch(self, request: m.Request) -> int:
        if isinstance(request, strategies.StrategyRequest):
            return await strategies.execute(self, request)
        if isinstance(request, dm.PlaceOrder) and request.precheck:
            require_terminal()
            emit(
                venue=self.name,
                action=request.operation,
                instId=request.symbol,
                status='prechecked',
                submitted=False,
                precheckKind=self.capabilities.order_precheck,
                **await self._precheck(request),
            )
            return 0
        if isinstance(request, m.GetInstrument):
            spec = await self._instrument(request.symbol)
            emit(**spec.model_dump(mode='json'))
            return 0
        if isinstance(request, dm.SettingRequest):
            from votli.products.derivatives.settings import setting

            return await setting(self, request)
        if isinstance(request, m.GetInstruments):
            emit(**await self._catalog(request))
            code = 0
        elif isinstance(request, dm.MarketRead):
            emit(**await self._market_read(request))
            code = 0
        elif isinstance(request, (m.GetFeeRates, dm.GetMaxOrderSize, dm.GetLeverageBrackets)):
            emit(**await self._account_read(request))
            code = 0
        elif isinstance(request, m.GetPermissions):
            code = await self._permissions()
        elif isinstance(request, dm.WriteRequest):
            code = await self._write(request)
        elif isinstance(request, dm.ReadRequest):
            code = await self._read(request)
        else:
            code = await self._trade_action(request)
        return code

    def _order_context(self, request: m.Request, event: Row) -> None:
        if isinstance(request, dm.PositionedWrite) and request.one_way:
            event['positionMode'] = request.position_mode
            if isinstance(preview := event.get('cancelPreview'), str):
                event['cancelPreview'] = preview + ' --position-mode one-way'
        if isinstance(request, (dm.PlaceOrder, dm.PlaceTriggerOrder)):
            event['effect'] = request.action
            if request.reduce_only:
                event['reduceOnlyRequested'] = True
                event['reduceOnlyVia'] = (
                    'flag' if request.one_way else self.capabilities.hedge_reduce_only_via
                )
        if isinstance(request, m.FixedProtection) and (
            request.tp or request.sl or isinstance(request, dm.PlaceAlgoOrder)
        ):
            event['protectionScope'] = (
                'position' if isinstance(request, dm.PlaceAlgoOrder) else 'attached'
            )
            event['protectionVerified'] = (
                isinstance(request, m.WaitForOrders)
                and request.wait
                and event.get('protectionStatus') == 'live'
            )
        if isinstance(request, m.LimitPolicy):
            if request.post_only:
                event['postOnly'] = True
            elif request.time_in_force:
                event['timeInForce'] = request.time_in_force

    def _validate_request(self, request: m.Request) -> m.Request:
        self.validate(request)
        if isinstance(request, m.PublicWatch):
            symbols = tuple(self.normalize_symbol(symbol) for symbol in request.symbols)
            request = request.model_copy(
                update={'symbol': symbols[0] if len(symbols) == 1 else symbols}
            )
        elif isinstance(request, m.Symbol):
            request = request.model_copy(update={'symbol': self.normalize_symbol(request.symbol)})
        self.capabilities.check(request)
        if isinstance(request, m.WatchLiquidations) and request.symbol is not None:
            symbols = tuple(self.normalize_symbol(s) for s in request.symbols)
            request = request.model_copy(
                update={'symbol': symbols[0] if len(symbols) == 1 else symbols}
            )
        if (
            isinstance(request, dm.PositionedWrite)
            and request.position_mode not in self.capabilities.position_modes
        ):
            raise UnsupportedError('Unsupported position mode', capability='position_mode')
        return request

    def _event(self, request: m.Request, event: Row) -> Row:
        if isinstance(request, m.GetInstrument):
            return event
        if self.product != 'usdt_perpetual':
            event['product'] = self.product
        if not isinstance(
            request,
            (
                m.GetPermissions,
                m.WatchBalance,
                m.GetFeeRates,
                dm.GetLeverageBrackets,
                dm.GetLongShortRatio,
                dm.SettingRequest,
                m.CancelAllOrders,
            ),
        ):
            event['quantityUnit'] = self.capabilities.native_unit.value
        if 'action' in event:
            event['action'] = request.operation
        self._order_context(request, event)
        if isinstance(request, m.Archive):
            if isinstance(request, dm.GetPositionHistory):
                from votli.products.derivatives.positions import position_history

                event = position_history(request, event, self.capabilities.position_history_kind)
            event = export_history(event, request.export_dir)
        return event


class Contract(Derivative[Account]):
    """Perpetual and delivery contracts share instrument-scoped bills."""

    _account_type = Account
