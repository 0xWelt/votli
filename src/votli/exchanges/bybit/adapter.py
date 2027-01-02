"""Native Bybit perpetual products."""

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, ClassVar

from votli.core import models as m
from votli.core.events import emit
from votli.core.rest import identifier
from votli.exchanges.bybit import market, read, streams
from votli.exchanges.bybit.cancel import NativeCancel
from votli.exchanges.bybit.client import NETWORK, Client
from votli.exchanges.bybit.close import NativeClose
from votli.exchanges.bybit.fees import fees
from votli.exchanges.bybit.settings import ContractSettings, InverseSettings, NativeSettings
from votli.exchanges.bybit.strategy import BybitStrategy
from votli.exchanges.bybit.trade import BybitOrders
from votli.exchanges.bybit.trailing import NativeTrailing
from votli.exchanges.bybit.trigger import NativeTrigger
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Contract
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.contracts import native_contract
from votli.products.market.catalog import CatalogExclusionError
from votli.products.strategies import (
    CancelStrategy,
    GetStrategies,
    GetStrategy,
    PlaceIcebergOrder,
    PlaceTwapOrder,
)


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.values import Row


class Bybit(Contract):
    name = 'bybit'
    strategy = BybitStrategy
    network_scope = replace(NETWORK, streams=(streams.LINEAR,))
    quote_currency = 'USDT'
    dated = False
    settings = NativeSettings
    closing = NativeClose
    cancellation = NativeCancel
    trigger = NativeTrigger
    capabilities = DerivativeCapabilities(
        stream_symbol_limit=32,
        stream_depths=streams.DEPTHS,
        liquidation_scope='symbol',
        stream_intervals=tuple(streams.INTERVALS),
        stream_views=(
            (m.WatchOrderBook, 1500),
            (m.WatchTicker, 1500),
            (m.WatchMarkPrice, 1500),
            (m.WatchIndexPrice, 1500),
            (m.WatchFundingRate, 1500),
            (m.WatchOpenInterest, 1500),
        ),
        twap=strategy.twap,
        iceberg_max_children=strategy.iceberg_max_children,
        strategy=BybitStrategy.support,
        order_precheck='margin_rates',
        precheck_margin_modes=('cross', 'portfolio'),
        long_short_samples=('accounts',),
        long_short_periods=('5min', '15min', '30min', '1h', '4h', '1d'),
        long_short_limit=500,
        fill_history_window_days=7,
        order_history_window_days=7,
        order_client_input=True,
        position_mode_scope='symbol',
        position_mode_reference=False,
        margin_mode_scope='account',
        isolated_hedge_leverage='both-or-side',
        native_unit=m.QuantityUnit.BASE,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                dm.GetPositionMode,
                dm.SetPositionMode,
                dm.GetMarginMode,
                dm.SetMarginMode,
                dm.GetLeverage,
                dm.AdjustIsolatedMargin,
                dm.SetLeverage,
                m.GetFundingRate,
                m.GetFundingRateHistory,
                m.GetRecentTrades,
                m.WatchTrades,
                m.WatchOrderBook,
                m.WatchCandles,
                m.WatchLiquidations,
                m.WatchTicker,
                m.WatchMarkPrice,
                m.WatchIndexPrice,
                m.WatchFundingRate,
                m.WatchOpenInterest,
                m.GetOrderBook,
                m.GetCandles,
                m.GetOpenInterest,
                dm.GetPositionTiers,
                dm.GetLongShortRatio,
                m.GetMarkPrice,
                m.GetIndexPrice,
                m.GetPermissions,
                m.GetFeeRates,
                m.GetBalance,
                m.GetPositions,
                dm.GetPositionHistory,
                m.GetBills,
                m.GetOrder,
                m.GetOpenOrders,
                dm.GetAlgoOrder,
                GetStrategy,
                GetStrategies,
                CancelStrategy,
                PlaceTwapOrder,
                PlaceIcebergOrder,
                dm.GetOpenAlgoOrders,
                m.GetFills,
                m.GetFillHistory,
                m.GetOrderHistory,
                dm.GetAlgoOrderHistory,
                dm.PlaceOrder,
                dm.ClosePosition,
                dm.PlaceTrailingStop,
                dm.PlaceTriggerOrder,
                dm.PlaceBatchOrders,
                dm.AmendBatchOrders,
                dm.AmendOrder,
                dm.CancelOrder,
                m.CancelAllOrders,
                dm.PlaceBatchAlgoOrders,
                dm.PlaceAlgoOrder,
                dm.AmendAlgoOrder,
                dm.CancelAlgoOrder,
            }
        ),
        algo_client_lookup=True,
        position_history_kind='closed_pnl',
        candle_window=True,
        funding_history_window=True,
        candle_intervals=tuple(market.INTERVALS),
        funding_history_limit=200,
        # V5 accepts 20 batch rows but allows only 10 active conditionals per symbol.
        algo_batch_limit=10,
        amend_batch_limit=20,
        trailing_scope='position',
        trailing_callbacks=('distance',),
        trailing_trigger_types=('last',),
        trailing_activation_required=False,
        recent_trades_limit=1000,
        book_limit=1000,
        candle_limit=1000,
        position_modes=('hedge', 'one-way'),
        market_order=True,
        partial_amend=True,
        limit_order=True,
        close_position_method='zero-quantity',
        cancel_all_limit=500,
        cancel_all_kinds=('ordinary', 'algo', 'all'),
        position_limit_protection=True,
        attached_limit_protection=True,
        attached_trigger_types=('last', 'mark'),
        paired_protection='partial',
        trigger_direction='explicit',
        post_only=True,
        reduce_only=True,
        hedge_reduce_only_via='flag',
        time_in_force=('gtc', 'ioc', 'fok'),
        attached_protection=True,
        batch_protection=True,
        oco=True,
        batch_limit=20,
        cancel_limit=20,
    )
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    orders: ClassVar[type[BybitOrders]] = BybitOrders
    amend_batch = orders
    algo_batch = orders
    trailing = NativeTrailing
    _fees = staticmethod(fees)
    _interest = staticmethod(market.interest)
    _tiers = staticmethod(market.tiers)
    _long_short = staticmethod(market.long_short)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _candles = staticmethod(market.candles)

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is not None and isinstance(request, m.WatchTrades):
            return streams.trades(self.pool.feed(streams.LINEAR), request)
        if self.pool is not None and isinstance(request, streams.Ticker):
            return streams.tickers(self.pool.feed(streams.LINEAR), request)
        if self.pool is not None and isinstance(request, m.WatchOrderBook):
            return streams.books(self.pool.feed(streams.LINEAR), request)
        if self.pool is not None and isinstance(request, m.WatchCandles):
            return streams.candles(self.pool.feed(streams.LINEAR), request)
        if (
            self.pool is not None
            and isinstance(request, m.WatchLiquidations)
            and isinstance(request.symbol, str)
        ):
            return streams.liquidations(self.pool.feed(streams.LINEAR), request.symbol)
        return super()._stream(request)

    @classmethod
    def normalize_symbol(cls, symbol: str) -> str:
        return market.normalize(symbol, quote_currency=cls.quote_currency, dated=cls.dated)

    validate_order_id = staticmethod(identifier)
    validate_client_id = staticmethod(identifier)

    @classmethod
    async def _instrument(cls, symbol: str) -> dm.Instrument:
        return await market.instrument(symbol, quote_currency=cls.quote_currency, dated=cls.dated)

    @classmethod
    async def _instruments(cls) -> list[Row]:
        return await market.instruments(
            category='inverse' if cls.quote_currency == 'USD' else 'linear'
        )

    @classmethod
    def _parse_instrument(cls, data: Row) -> dm.Instrument:
        kind = 'Futures' if cls.dated else 'Perpetual'
        if data.get('quoteCoin') != cls.quote_currency or not str(
            data.get('contractType')
        ).endswith(kind):
            raise CatalogExclusionError('product', 'Different Bybit contract family')
        if data.get('status') != 'Trading' or (not cls.dated and data.get('deliveryTime') != '0'):
            raise CatalogExclusionError(
                'unavailable', 'Bybit contract is not active for this product'
            )
        return market.parse_instrument(data, quote_currency=cls.quote_currency, dated=cls.dated)

    @staticmethod
    async def _permissions() -> int:
        emit(venue='bybit', **await read.permissions(Client()))
        return 0

    @classmethod
    async def _read(cls, args: dm.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await cls._instrument(args.symbol)
            result = {'data': [await market.ticker(args.symbol)]}
        else:
            settle = cls.quote_currency
            if isinstance(args, m.GetBalance) and args.asset:
                settle = args.asset
            elif isinstance(args, m.Archive) and settle == 'USD':
                settle = args.symbol[:-6] if cls.dated else args.symbol[:-3]
            result = await read.query(Client(), args, settle=settle)
        emit(
            venue='bybit',
            **({'action': args.action, 'instId': getattr(args, 'symbol', None)} | result),
        )
        return 0

    @classmethod
    async def _write(cls, args: dm.WriteRequest) -> int:
        return await cls.orders(args).run()

    @classmethod
    async def _precheck(cls, request: dm.PlaceOrder) -> Row:
        return await cls.orders(request).estimate(request)

    def validate(self, request: m.Request) -> None:
        super().validate(request)
        if (
            isinstance(request, dm.GetPositionHistory)
            and (window := request.window())
            and window[1] - window[0] > 7 * 86_400_000
        ):
            raise ValueError('Bybit closed PnL accepts at most seven days per query')


class USDCOrders(BybitOrders):
    product = 'usdc_perpetual'
    instrument = staticmethod(partial(market.instrument, quote_currency='USDC'))


CONTRACT_MANAGEMENT = (
    dm.GetLeverage,
    dm.GetMarginMode,
    dm.GetPositionTiers,
    m.GetFillHistory,
    m.GetBills,
    dm.GetPositionHistory,
    m.GetOrderHistory,
    dm.GetAlgoOrderHistory,
    dm.AmendOrder,
    dm.PlaceBatchOrders,
    dm.AmendBatchOrders,
    m.CancelAllOrders,
    dm.ClosePosition,
    dm.PlaceAlgoOrder,
    dm.GetAlgoOrder,
    GetStrategy,
    GetStrategies,
    CancelStrategy,
    dm.AmendAlgoOrder,
    dm.CancelAlgoOrder,
    dm.PlaceBatchAlgoOrders,
    dm.PlaceTriggerOrder,
    dm.PlaceTrailingStop,
)


class BybitUSDC(Bybit):
    settings = ContractSettings
    orders = USDCOrders
    amend_batch = orders
    algo_batch = orders
    product = 'usdc_perpetual'
    quote_currency = 'USDC'
    capabilities = native_contract(
        Bybit.capabilities,
        precheck=True,
        multi_cancel=True,
        extra=(*CONTRACT_MANAGEMENT, PlaceTwapOrder, PlaceIcebergOrder),
    )


RATIO_CONTRACTS = (*CONTRACT_MANAGEMENT, dm.GetLongShortRatio)


class CoinOrders(BybitOrders):
    product = 'coin_perpetual'
    instrument = staticmethod(partial(market.instrument, quote_currency='USD'))


class BybitInverse(Bybit):
    settings = InverseSettings
    orders = CoinOrders
    amend_batch = orders
    algo_batch = orders
    product = 'coin_perpetual'
    quote_currency = 'USD'
    capabilities = native_contract(
        Bybit.capabilities,
        precheck=True,
        precheck_margin_modes=('portfolio',),
        inverse=True,
        extra=RATIO_CONTRACTS,
        multi_cancel=True,
    )


class CoinFuturesOrders(BybitOrders):
    product = 'coin_futures'
    instrument = staticmethod(partial(market.instrument, quote_currency='USD', dated=True))


class BybitCoinFutures(BybitInverse):
    product = 'coin_futures'
    dated = True
    orders = CoinFuturesOrders
    amend_batch = orders
    algo_batch = orders
    capabilities = native_contract(
        Bybit.capabilities,
        precheck=True,
        precheck_margin_modes=('portfolio',),
        inverse=True,
        funding=False,
        extra=RATIO_CONTRACTS,
        multi_cancel=True,
    )


class FuturesOrders(BybitOrders):
    product = 'usdt_futures'
    instrument = staticmethod(partial(market.instrument, quote_currency='USDT', dated=True))


class BybitFutures(Bybit):
    settings = ContractSettings
    product = 'usdt_futures'
    dated = True
    orders = FuturesOrders
    amend_batch = orders
    algo_batch = orders
    capabilities = native_contract(
        Bybit.capabilities,
        precheck=True,
        funding=False,
        multi_cancel=True,
        extra=(*RATIO_CONTRACTS, PlaceTwapOrder, PlaceIcebergOrder),
    )
