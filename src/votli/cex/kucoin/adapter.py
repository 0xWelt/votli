"""Native KuCoin perpetual products."""

from functools import partial
from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.base import Derivative
from votli.cex.kucoin import market, read
from votli.cex.kucoin.actions import NativeCancel, NativeClose
from votli.cex.kucoin.client import Client
from votli.cex.kucoin.settings import NativeSettings
from votli.cex.kucoin.trade import KuCoinOrders, NativeBatchStops, NativeTrigger
from votli.cex.products import native_contract
from votli.cex.runtime import UnsupportedError, client_id, emit


if TYPE_CHECKING:
    from votli.cex.common import Row


class KuCoin(Derivative):
    name = 'kucoin'
    quote_currency = 'USDT'
    dated = False
    settings = NativeSettings
    trigger = NativeTrigger
    algo_batch = NativeBatchStops
    cancellation = NativeCancel
    closing = NativeClose
    capabilities = m.Capabilities(
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetOrderBook,
                m.GetRecentTrades,
                m.GetFundingRate,
                m.GetFundingRateHistory,
                m.GetOpenInterest,
                m.GetIndexPrice,
                m.GetMarkPrice,
                m.GetCandles,
                m.GetBalance,
                m.GetFeeRates,
                m.GetPermissions,
                m.GetPositionMode,
                m.SetPositionMode,
                m.GetMarginMode,
                m.SetMarginMode,
                m.GetLeverage,
                m.AdjustIsolatedMargin,
                m.SetLeverage,
                m.GetMaxOrderSize,
                m.GetPositions,
                m.GetOpenAlgoOrders,
                m.GetAlgoOrder,
                m.PlaceAlgoOrder,
                m.PlaceBatchAlgoOrders,
                m.PlaceTriggerOrder,
                m.GetOpenOrders,
                m.GetOrder,
                m.GetFills,
                m.GetFillHistory,
                m.GetOrderHistory,
                m.GetAlgoOrderHistory,
                m.GetBills,
                m.GetPositionHistory,
                m.PlaceOrder,
                m.ClosePosition,
                m.PlaceBatchOrders,
                m.CancelOrder,
                m.CancelAllOrders,
                m.CancelAlgoOrder,
            }
        ),
        native_unit=m.QuantityUnit.CONTRACT,
        position_mode_scope='product',
        position_history_kind='position_history',
        position_modes=('hedge', 'one-way'),
        entry_leverage_required=True,
        leverage_write_modes=('cross',),
        max_size_scope='price_leverage',
        margin_mode_scope='symbol',
        market_order=True,
        limit_order=True,
        post_only=True,
        time_in_force=('gtc', 'ioc', 'fok'),
        reduce_only=True,
        hedge_reduce_only_via='position-side',
        attached_protection=True,
        algo_client_lookup=True,
        trigger_direction='explicit',
        position_limit_protection=True,
        attached_trigger_types=('last', 'mark'),
        cancel_limit=1,
        cancel_all_kinds=('ordinary', 'algo'),
        close_position_method='close-order',
        batch_limit=20,
        algo_batch_limit=20,
        batch_time_in_force=('gtc', 'ioc'),
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=200,
        funding_history_limit=90,
        book_limit=100,
        recent_trades_limit=100,
    )

    def validate(self, request: m.Request) -> None:
        super().validate(request)
        if isinstance(request, m.GetPositionHistory) and self.capabilities.position_history_kind:
            read.check_retention(request)
        if (
            isinstance(request, m.PlaceOrder)
            and request.tp
            and request.sl
            and (request.tp_type or 'last') != (request.sl_type or 'last')
        ):
            raise UnsupportedError(
                'KuCoin uses one trigger source for both prices',
                capability='attached_trigger_types',
            )

    @classmethod
    def normalize_symbol(cls, symbol: str) -> str:
        return market.normalize(symbol, quote_currency=cls.quote_currency, dated=cls.dated)

    validate_client_id = staticmethod(client_id)

    @classmethod
    async def _instrument(cls, symbol: str) -> m.Instrument:
        return await market.instrument(symbol, quote_currency=cls.quote_currency, dated=cls.dated)

    _instruments = staticmethod(market.instruments)

    @classmethod
    def _parse_instrument(cls, data: Row) -> m.Instrument:
        return market.parse(data, quote_currency=cls.quote_currency, dated=cls.dated)

    _candles = staticmethod(market.candles)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _interest = staticmethod(market.interest)
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    _fees = staticmethod(read.fees)
    _max_size = staticmethod(read.max_size)

    @staticmethod
    async def _permissions() -> int:
        emit(venue='kucoin', **await read.permissions())
        return 0

    @classmethod
    async def _read(cls, args: m.ReadRequest) -> int:
        settle = cls.quote_currency
        if isinstance(args, m.GetBalance) and args.asset:
            settle = args.asset
        elif isinstance(args, m.Archive) and settle == 'USD':
            settle = args.symbol[:-4]
        if isinstance(args, m.GetTicker):
            await cls._instrument(args.symbol)
            data = {'data': [await market.ticker(args.symbol)]}
        else:
            data = await read.query(
                Client(),
                args,
                settle=settle,
            )
        emit(
            venue='kucoin',
            **({'action': args.operation, 'instId': getattr(args, 'symbol', None)} | data),
        )
        return 0

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await KuCoinOrders(args).run()


class USDCOrders(KuCoinOrders):
    product = 'usdc_perpetual'
    instrument = staticmethod(partial(market.instrument, quote_currency='USDC'))


CONTRACT_MANAGEMENT = (
    m.GetFillHistory,
    m.GetPositionHistory,
    m.GetOrderHistory,
    m.GetAlgoOrderHistory,
    m.GetBills,
    m.PlaceBatchOrders,
    m.PlaceBatchAlgoOrders,
    m.PlaceAlgoOrder,
    m.GetAlgoOrder,
    m.CancelAlgoOrder,
    m.PlaceTriggerOrder,
    m.CancelAllOrders,
    m.ClosePosition,
)


class USDCBatchStops(NativeBatchStops):
    product = USDCOrders.product
    instrument = staticmethod(USDCOrders.instrument)


class KuCoinUSDC(KuCoin):
    algo_batch = USDCBatchStops
    product = 'usdc_perpetual'
    quote_currency = 'USDC'
    capabilities = native_contract(
        KuCoin.capabilities,
        extra=CONTRACT_MANAGEMENT,
    )

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await USDCOrders(args).run()


class CoinOrders(KuCoinOrders):
    product = 'coin_perpetual'
    instrument = staticmethod(partial(market.instrument, quote_currency='USD'))


class CoinBatchStops(NativeBatchStops):
    product = CoinOrders.product
    instrument = staticmethod(CoinOrders.instrument)


class KuCoinInverse(KuCoin):
    algo_batch = CoinBatchStops
    product = 'coin_perpetual'
    quote_currency = 'USD'
    capabilities = native_contract(KuCoin.capabilities, inverse=True, extra=CONTRACT_MANAGEMENT)

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await CoinOrders(args).run()


class CoinFuturesOrders(KuCoinOrders):
    product = 'coin_futures'
    instrument = staticmethod(partial(market.instrument, quote_currency='USD', dated=True))


class CoinFuturesBatchStops(NativeBatchStops):
    product = CoinFuturesOrders.product
    instrument = staticmethod(CoinFuturesOrders.instrument)


class KuCoinFutures(KuCoinInverse):
    algo_batch = CoinFuturesBatchStops
    product = 'coin_futures'
    dated = True
    capabilities = native_contract(
        KuCoin.capabilities, inverse=True, funding=False, extra=CONTRACT_MANAGEMENT
    )

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await CoinFuturesOrders(args).run()
