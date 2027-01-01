"""Native MEXC perpetual products."""

from functools import partial
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.events import emit
from votli.exchanges.mexc import market, read
from votli.exchanges.mexc.batch import STP, NativeBatch
from votli.exchanges.mexc.cancel import NativeCancel
from votli.exchanges.mexc.client import NETWORK, Client
from votli.exchanges.mexc.settings import NativeSettings
from votli.exchanges.mexc.trade import MEXCOrders
from votli.exchanges.mexc.trigger import CYCLES, NativeTrailing, NativeTrigger
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Contract
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.contracts import native_contract
from votli.products.market.candles import Grid
from votli.products.market.catalog import CatalogExclusionError
from votli.products.receipts import client_id


if TYPE_CHECKING:
    from votli.core.values import Row


class MEXC(Contract):
    candle_grid = Grid()
    name = 'mexc'
    network_scope = NETWORK
    quote_currency = 'USDT'
    settings = NativeSettings
    trigger = NativeTrigger
    cancellation = NativeCancel
    trailing = NativeTrailing
    capabilities = DerivativeCapabilities(
        fill_history_window_days=7,
        order_history_window_days=7,
        order_client_input=True,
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
                dm.GetPositionMode,
                dm.SetPositionMode,
                dm.GetMarginMode,
                dm.GetLeverage,
                dm.AdjustIsolatedMargin,
                m.GetPositions,
                dm.GetOpenAlgoOrders,
                dm.GetAlgoOrder,
                dm.PlaceTriggerOrder,
                dm.PlaceTrailingStop,
                m.GetOpenOrders,
                m.GetOrder,
                m.GetFills,
                m.GetFillHistory,
                m.GetOrderHistory,
                dm.GetAlgoOrderHistory,
                dm.GetPositionHistory,
                dm.PlaceOrder,
                dm.PlaceBatchOrders,
                dm.CancelOrder,
                m.CancelAllOrders,
                dm.CancelAlgoOrder,
                dm.PlaceAlgoOrder,
                dm.AmendAlgoOrder,
                dm.AmendOrder,
            }
        ),
        native_unit=m.QuantityUnit.CONTRACT,
        position_mode_scope='product',
        margin_mode_scope='order',
        position_history_kind='position_history',
        position_modes=('hedge', 'one-way'),
        market_order=True,
        limit_order=True,
        post_only=True,
        time_in_force=('gtc', 'ioc', 'fok'),
        reduce_only=True,
        hedge_reduce_only_via='trade-side',
        attached_protection=True,
        position_limit_protection=True,
        trigger_filter=True,
        trailing_filter=True,
        trailing_scope='quantity',
        trailing_callbacks=('distance',),
        trailing_trigger_types=('last', 'mark', 'index'),
        trigger_direction='explicit',
        trigger_validity_hours=tuple(CYCLES),
        attached_trigger_types=('last', 'mark'),
        cancel_limit=50,
        cancel_all_kinds=('ordinary', 'tp-sl'),
        batch_limit=50,
        batch_stp_modes=tuple(STP),
        batch_stp_required=True,
        batch_account='market-maker',
        candle_window=True,
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=1000,
        funding_history_limit=1000,
        book_limit=100,
        recent_trades_limit=100,
    )

    @classmethod
    def normalize_symbol(cls, symbol: str) -> str:
        return market.normalize(symbol, quote_currency=cls.quote_currency)

    validate_client_id = staticmethod(client_id)

    @classmethod
    async def _instrument(cls, symbol: str) -> dm.Instrument:
        return await market.instrument(symbol, quote_currency=cls.quote_currency)

    _instruments = staticmethod(market.instruments)

    @classmethod
    def _parse_instrument(cls, data: Row) -> dm.Instrument:
        if data.get('quoteCoin') != cls.quote_currency:
            raise CatalogExclusionError('product', 'Different MEXC quote currency')
        return market.parse(data, quote_currency=cls.quote_currency)

    _candles = staticmethod(market.candles)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _interest = staticmethod(market.interest)
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    _fees = staticmethod(read.fees)

    @staticmethod
    async def _permissions() -> int:
        emit(venue='mexc', **await read.permissions(Client()))
        return 0

    @classmethod
    async def _read(cls, args: dm.ReadRequest) -> int:
        settle = cls.quote_currency
        if isinstance(args, m.GetBalance) and args.asset:
            settle = args.asset
        elif isinstance(args, m.Archive) and settle == 'USD':
            settle = args.symbol[:-4]
        if isinstance(args, (m.GetOrderHistory, dm.GetAlgoOrderHistory)):
            emit(
                venue=cls.name,
                **await read.order_archive(Client(), args, settle, cls.product),
            )
            return 0
        if isinstance(args, m.GetTicker):
            await cls._instrument(args.symbol)
            data = {'data': [await market.ticker(args.symbol)]}
        else:
            data = await read.query(
                Client(),
                args,
                settle=settle,
            )
        emit(venue='mexc', action=args.operation, instId=getattr(args, 'symbol', None), **data)
        return 0

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        if isinstance(args, dm.PlaceBatchOrders):
            return await NativeBatch(args).run()
        return await MEXCOrders(args).run()


class USDCOrders(MEXCOrders):
    product = 'usdc_perpetual'
    instrument = staticmethod(partial(market.instrument, quote_currency='USDC'))


CONTRACT_MANAGEMENT = (
    m.GetFillHistory,
    dm.GetPositionHistory,
    m.GetOrderHistory,
    dm.GetAlgoOrderHistory,
    dm.PlaceBatchOrders,
    dm.AmendOrder,
    m.CancelAllOrders,
    dm.PlaceAlgoOrder,
    dm.AmendAlgoOrder,
    dm.GetAlgoOrder,
    dm.CancelAlgoOrder,
    dm.PlaceTriggerOrder,
    dm.PlaceTrailingStop,
)


class USDCBatch(NativeBatch):
    product = USDCOrders.product
    instrument = staticmethod(USDCOrders.instrument)


class MEXCUSDC(MEXC):
    product = 'usdc_perpetual'
    quote_currency = 'USDC'
    capabilities = native_contract(
        MEXC.capabilities,
        multi_cancel=True,
        extra=CONTRACT_MANAGEMENT,
    )

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        if isinstance(args, dm.PlaceBatchOrders):
            return await USDCBatch(args).run()
        return await USDCOrders(args).run()


class CoinOrders(MEXCOrders):
    product = 'coin_perpetual'
    instrument = staticmethod(partial(market.instrument, quote_currency='USD'))


class CoinBatch(NativeBatch):
    product = CoinOrders.product
    instrument = staticmethod(CoinOrders.instrument)


class MEXCInverse(MEXC):
    product = 'coin_perpetual'
    quote_currency = 'USD'
    capabilities = native_contract(
        MEXC.capabilities, inverse=True, extra=CONTRACT_MANAGEMENT, multi_cancel=True
    )

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        if isinstance(args, dm.PlaceBatchOrders):
            return await CoinBatch(args).run()
        return await CoinOrders(args).run()
