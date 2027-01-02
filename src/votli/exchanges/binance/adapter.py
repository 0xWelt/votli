"""Binance USDⓈ-M adapter. Never route a request to another exchange."""

import asyncio
import re
from dataclasses import replace
from typing import TYPE_CHECKING

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.values import number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import futures_streams as ws
from votli.exchanges.binance import intent, market, precheck, preflight, read, receipt
from votli.exchanges.binance.amend import NativeAmend
from votli.exchanges.binance.brackets import brackets
from votli.exchanges.binance.cancel import NativeCancel
from votli.exchanges.binance.fees import fees
from votli.exchanges.binance.fields import client_id
from votli.exchanges.binance.ratios import PERIODS, long_short
from votli.exchanges.binance.settings import LinearSettings, NativeSettings
from votli.exchanges.binance.strategy import BinanceStrategy
from votli.exchanges.binance.trailing import NativeTrailing
from votli.exchanges.binance.trigger import NativeTrigger
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Contract
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.contracts import native_contract
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.expiry import active
from votli.products.receipts import references
from votli.products.strategies import CancelStrategy, GetStrategy, PlaceTwapOrder


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.values import Row


def instrument(symbol: str, *, settle: str = 'USDT') -> str:
    if not re.fullmatch(
        r'[A-Z0-9\u3400-\u4dbf\u4e00-\u9fff]{1,24}' + re.escape(settle), symbol
    ) or symbol in (
        'XANTUSDT',
        'ANTHROPICUSDT',
    ):
        raise ValueError('需要 Binance 原生永续代码，不接受别名')
    return symbol


def permissions(result: Row) -> str:
    fields = {
        'enableReading': 'read_only',
        'enableFutures': 'trade',
        'enableWithdrawals': 'withdraw',
    }
    if not all(isinstance(result.get(key), bool) for key in fields):
        return 'unknown'
    return ','.join(perm for key, perm in fields.items() if result[key]) or 'none'


async def check_account() -> int:
    auth = api.credentials('只读核验')
    config = api.row(await api.get(api.CONFIG, auth))
    hedge = config.get('dualSidePosition')
    if hedge is not True and hedge is not False:
        raise ValueError('Binance 账户未返回有效的持仓模式')
    mode = 'long_short_mode' if hedge else 'net_mode'
    try:
        perm = permissions(api.row(await api.get(api.KEY, auth)))
    except ValueError:
        perm = 'unknown'
    emit(
        venue='binance',
        authenticated=True,
        posMode=mode,
        perm=perm,
        supported=True,
        canTrade=config.get('canTrade') if isinstance(config.get('canTrade'), bool) else None,
    )
    return 0


async def query(args: dm.ReadRequest, *, settle: str, product: str) -> int:
    if isinstance(args, m.GetTicker):
        emit(
            venue='binance',
            action='ticker',
            instId=args.symbol,
            data=[(await market.ticker(args.symbol))],
        )
    else:
        read.validate(args)
        emit(
            **(await read.query(args, api.credentials('只读查询'), settle=settle, product=product))
        )
    return 0


def not_sent(args: dm.WriteRequest, items: list[Row]) -> None:
    emit(
        venue='binance',
        action=args.action,
        instId=args.symbol,
        status='not_sent',
        results=references(items, 'not_sent'),
    )


async def trade(args: dm.WriteRequest, *, product: str = 'usdt_perpetual') -> int:
    items = intent.identified(args)
    if not args.submit:
        terms = (await market.check(args.symbol, args.action, items)) if args.check else {}
        emit(**intent.preview(args, items, terms))
        return 0
    try:
        require_terminal()
        terms = await market.check(args.symbol, args.action, items)
        emit(**intent.preview(args, items, terms))
        auth = api.credentials('Binance 实盘')
        prepared, endpoint, params = await preflight.prepare(auth, args, items, terms)
        if product == 'usdt_futures':
            active(terms.get('deliveryDate'))
        require_terminal()
    except UnsupportedError:
        raise
    except ValueError, KeyboardInterrupt, EOFError, OSError, asyncio.CancelledError:
        not_sent(args, items)
        raise
    try:
        reply = await api.request(endpoint, auth, **params)
        result, exit_code = receipt.report(args.action, prepared, reply, product=product)
    except asyncio.CancelledError:
        result, _ = receipt.report(args.action, prepared, None, product=product)
        emit(**result)
        raise
    except api.NotSentError:
        not_sent(args, items)
        raise
    except ValueError, KeyboardInterrupt, EOFError, OSError:
        result, exit_code = receipt.report(args.action, prepared, None, product=product)
    emit(**result)
    return exit_code


class Binance(Contract):
    name = 'binance'
    strategy = BinanceStrategy
    network_scope = replace(api.CONTRACT_NETWORK, streams=(ws.MARKET, ws.DEPTH))
    settings = NativeSettings
    cancellation = NativeCancel
    trigger = NativeTrigger
    capabilities = DerivativeCapabilities(
        stream_symbol_limit=32,
        stream_depths=(5, 10, 20),
        stream_intervals=(*market.INTERVALS, '1M'),
        stream_views=(
            (m.WatchOrderBook, 1500),
            (m.WatchMarkPrice, 2500),
            (m.WatchIndexPrice, 2500),
            (m.WatchFundingRate, 2500),
        ),
        twap=strategy.twap,
        strategy=BinanceStrategy.support,
        order_precheck='test_order',
        long_short_samples=tuple(api.RATIOS),
        long_short_periods=PERIODS,
        long_short_limit=500,
        fill_history_window_days=7,
        fill_history_retention_months=3,
        order_history_window_days=7,
        order_history_retention_days=90,
        order_client_input=True,
        position_mode_scope='account',
        position_mode_reference=False,
        margin_mode_scope='symbol',
        isolated_hedge_leverage='shared',
        native_unit=m.QuantityUnit.BASE,
        explicit_unit=True,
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
                m.GetOrderBook,
                m.GetCandles,
                m.GetOpenInterest,
                m.WatchCandles,
                m.WatchOrderBook,
                m.WatchTicker,
                m.WatchTrades,
                m.WatchMarkPrice,
                m.WatchIndexPrice,
                m.WatchFundingRate,
                m.GetMarkPrice,
                m.GetIndexPrice,
                m.GetPermissions,
                m.GetFeeRates,
                dm.GetLeverageBrackets,
                dm.GetLongShortRatio,
                m.GetBalance,
                m.GetPositions,
                m.GetBills,
                dm.PlaceOrder,
                dm.PlaceTrailingStop,
                dm.PlaceTriggerOrder,
                dm.PlaceBatchOrders,
                m.GetOrder,
                m.GetOrderHistory,
                dm.GetAlgoOrderHistory,
                m.GetOpenOrders,
                dm.AmendBatchOrders,
                dm.AmendOrder,
                dm.CancelOrder,
                m.CancelAllOrders,
                dm.PlaceAlgoOrder,
                dm.GetAlgoOrder,
                GetStrategy,
                CancelStrategy,
                PlaceTwapOrder,
                dm.GetOpenAlgoOrders,
                dm.CancelAlgoOrder,
                m.GetFills,
                m.GetFillHistory,
            }
        ),
        candle_window=True,
        funding_history_window=True,
        candle_intervals=tuple(market.INTERVALS),
        funding_history_limit=1000,
        amend_batch_limit=5,
        trailing_scope='quantity',
        trailing_callbacks=('pct',),
        trailing_trigger_types=('last', 'mark'),
        trailing_activation_required=False,
        recent_trades_limit=1000,
        book_limit=1000,
        book_depths=(5, 10, 20, 50, 100, 500, 1000),
        candle_limit=1500,
        position_modes=('hedge', 'one-way'),
        market_order=True,
        partial_amend=True,
        limit_order=True,
        cancel_all_kinds=('ordinary', 'algo'),
        position_limit_protection=True,
        trigger_direction='explicit',
        post_only=True,
        reduce_only=True,
        hedge_reduce_only_via='position-side',
        order_stp_modes=intent.STP_MODES,
        batch_stp_modes=intent.STP_MODES,
        stp_time_in_force=('gtc', 'ioc', 'gtd'),
        limit_price_matches=(
            'opponent',
            'opponent_5',
            'opponent_10',
            'opponent_20',
            'queue',
            'queue_5',
            'queue_10',
            'queue_20',
        ),
        time_in_force=('gtc', 'ioc', 'fok', 'gtd'),
        batch_time_in_force=('gtc', 'ioc', 'fok'),
        algo_client_lookup=True,
        batch_limit=5,
        cancel_limit=10,
    )
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    amend_batch = NativeAmend
    trailing = NativeTrailing
    _fees = staticmethod(fees)
    _brackets = staticmethod(brackets)
    _long_short = staticmethod(long_short)
    _interest = staticmethod(market.interest)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _candles = staticmethod(market.candles)
    settlement = 'USDT'

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is not None and isinstance(request, m.WatchCandles):
            return ws.candles(self.pool.feed(ws.MARKET), request)
        if self.pool is not None and isinstance(request, m.WatchOrderBook):
            return ws.book(self.pool.feed(ws.DEPTH), request)
        if self.pool is not None and isinstance(request, m.WatchTicker):
            return ws.ticker(self.pool.feed(ws.MARKET), request)
        if self.pool is not None and isinstance(request, m.WatchTrades):
            return ws.trades(self.pool.feed(ws.MARKET), request)
        if self.pool is not None and isinstance(
            request, (m.WatchMarkPrice, m.WatchIndexPrice, m.WatchFundingRate)
        ):
            return ws.references(self.pool.feed(ws.MARKET), request)
        return super()._stream(request)

    @classmethod
    def normalize_symbol(cls, symbol: str) -> str:
        return instrument(symbol, settle=cls.settlement)

    validate_client_id = staticmethod(client_id)
    _permissions = staticmethod(check_account)

    @classmethod
    async def _read(cls, args: dm.ReadRequest) -> int:
        return await query(args, settle=cls.settlement, product=cls.product)

    @classmethod
    async def _precheck(cls, request: dm.PlaceOrder) -> Row:
        return await precheck.contract(request, cls.product)

    @classmethod
    async def _write(cls, args: dm.WriteRequest) -> int:
        if isinstance(args, dm.PlaceAlgoOrder) and args.has_limits:
            return await NativeTrigger.protection(args).run(cls)
        return await trade(args, product=cls.product)

    @classmethod
    async def _instrument(cls, symbol: str) -> dm.Instrument:
        return cls._spec(symbol, await market.product(symbol))

    _instruments = staticmethod(market.instruments)

    @classmethod
    def _parse_instrument(cls, data: Row) -> dm.Instrument:
        kind = data.get('contractType')
        if data.get('quoteAsset') != cls.settlement or (kind in market.QUARTERLY) != (
            cls.product == 'usdt_futures'
        ):
            raise CatalogExclusionError('product', 'Different Binance contract family')
        if data.get('status') != 'TRADING':
            raise CatalogExclusionError('unavailable', 'Inactive Binance contract')
        symbol = cls.normalize_symbol(str(data.get('symbol')))
        return cls._spec(symbol, market.validate_product(symbol, data))

    @classmethod
    def _spec(cls, symbol: str, data: Row) -> dm.Instrument:
        t = market.rules(data, 'close')
        return dm.Instrument(
            venue=cls.name,
            product=cls.product,
            quote=str(data['quoteAsset']),
            settle=str(data['marginAsset']),
            symbol=symbol,
            base=str(data['baseAsset']),
            expires_at=active(data.get('deliveryDate')) if cls.product == 'usdt_futures' else None,
            trading_status='TRADING' if cls.product == 'usdt_futures' else None,
            quantity_unit=cls.capabilities.native_unit,
            contract_size=None,
            min_notional=positive(t['notional']),
            price_tick=number(t['tickSize']),
            minimum=positive(t['minQty']),
            step=positive(t['stepSize']),
            limit_max=positive(t['maxQty']),
            market_max=number(t['market_maxQty']) if 'market_maxQty' in t else None,
            market_step=number(t['market_stepSize']) if 'market_stepSize' in t else None,
            market_min=number(t['market_minQty']) if 'market_minQty' in t else None,
        )


LINEAR_MANAGEMENT = (
    dm.GetLeverage,
    dm.GetMarginMode,
    dm.GetPositionMode,
    dm.GetLongShortRatio,
    dm.GetLeverageBrackets,
    m.GetBills,
    m.GetFillHistory,
    m.GetOrderHistory,
    dm.GetAlgoOrderHistory,
    dm.AmendOrder,
    dm.AmendBatchOrders,
    dm.PlaceBatchOrders,
    m.CancelAllOrders,
    dm.PlaceAlgoOrder,
    dm.GetAlgoOrder,
    GetStrategy,
    CancelStrategy,
    dm.CancelAlgoOrder,
    dm.PlaceTriggerOrder,
    dm.PlaceTrailingStop,
)


class USDCAmend(NativeAmend):
    product = 'usdc_perpetual'


class BinanceUSDC(Binance):
    settings = LinearSettings
    amend_batch = USDCAmend
    product = 'usdc_perpetual'
    capabilities = native_contract(
        Binance.capabilities,
        precheck=True,
        multi_cancel=True,
        extra=LINEAR_MANAGEMENT,
    )
    settlement = 'USDC'


class FuturesAmend(NativeAmend):
    product = 'usdt_futures'


class BinanceFutures(Binance):
    settings = LinearSettings
    amend_batch = FuturesAmend
    product = 'usdt_futures'
    normalize_symbol = staticmethod(market.delivery_symbol)
    capabilities = native_contract(
        Binance.capabilities,
        precheck=True,
        funding=False,
        extra=(*LINEAR_MANAGEMENT, PlaceTwapOrder),
        multi_cancel=True,
    )
