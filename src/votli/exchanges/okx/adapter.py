import asyncio
import time
from contextlib import AsyncExitStack
from dataclasses import replace
from typing import TYPE_CHECKING
from uuid import NAMESPACE_OID, uuid4, uuid5

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core import transport
from votli.core.errors import RejectedError
from votli.core.events import confirm_handoff, emit, receipt_exit
from votli.core.values import Row, positive
from votli.exchanges.okx import (
    algos,
    history,
    market,
    order_wait,
    plans,
    precheck,
    private,
    queries,
    split,
    streams,
)
from votli.exchanges.okx import client as okx
from votli.exchanges.okx.amend import NativeAmend
from votli.exchanges.okx.capacity import max_size
from votli.exchanges.okx.close import NativeClose
from votli.exchanges.okx.fees import fees
from votli.exchanges.okx.order import (
    delivery_symbol,
    instrument,
    instrument_type,
    inverse_symbol,
    product_name,
    product_terms,
    protection,
)
from votli.exchanges.okx.settings import InverseSettings, NativeSettings
from votli.exchanges.okx.strategy import OKXStrategy
from votli.exchanges.okx.trailing import NativeTrailing
from votli.exchanges.okx.trigger import NativeTrigger
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Contract
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.contracts import native_contract
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.expiry import active
from votli.products.receipts import client_id, identify, references, trade_prefix
from votli.products.strategies import GetStrategy


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


STP = '自成交保护 cancel_taker 可能在部分成交后取消新单余量。'
NOTICE = (
    STP
    + '受理不代表成交或变更生效。开仓按最新价触发市价止盈止损，可能滑点。完全成交前勿假定部分成交已有保护，之后仍需核实保护状态。'
)
UNKNOWN = '提交结果未知，勿重复提交，请按订单标识核查订单、成交及保护状态。'


async def check_account() -> int:
    config = okx.one(await okx.get(okx.CONFIG, okx.credentials('只读核验')))
    mode = config.get('posMode')
    emit(
        authenticated=True,
        perm=okx.account_permissions(config.get('perm')),
        posMode=mode if mode in ('long_short_mode', 'net_mode') else 'unknown',
        supported=mode in ('long_short_mode', 'net_mode'),
    )
    return 0


def caution(args: dm.WriteRequest) -> str:
    action = args.action
    if (
        isinstance(args, dm.PlaceOrder)
        and action == 'open'
        and (args.tp_pct is not None or args.sl_pct is not None)
    ):
        return STP + split.NOTICE
    if action in algos.WRITES:
        return algos.NOTICE
    if isinstance(args, dm.CancelOrder):
        return '仅撤指定订单。受理后请查单核对撤销状态及已成交量。'
    if isinstance(args, dm.AmendOrder):
        return '只改限价开仓单，保持原保护。改单无法指定自成交保护模式。新总张数包含已成交量，受理后请核对订单。'
    if action == 'close':
        return STP + '不保证完成平仓。市价可能滑点，受理后请复核剩余仓位及挂单。'
    return NOTICE


async def strategies(
    args: dm.GetAlgoOrder | dm.GetOpenAlgoOrders | m.GetOpenOrders,
    auth: okx.Auth,
    ordinary: list[Row],
) -> int:
    if isinstance(args, dm.GetAlgoOrder):
        by = (
            {'algoId': args.algo_id} if args.algo_id else {'algoClOrdId': args.algo_client_id or ''}
        )
        row = await algos.detail(args.symbol, auth, **by)
        emit(action=args.action, instId=args.symbol, data=[row], warning=algos.NOTICE)
        return 0
    orders = await algos.pending(args.symbol, auth, args.limit)
    capped = algos.full_groups(orders, args.limit)
    if len(ordinary) >= args.limit:
        capped.append('ordinary')
    counts = {name: sum(r['ordType'] == name for r in orders) for name in algos.ENUMS['ordType']}
    base: Row = {
        'action': args.action,
        'instId': args.symbol,
        'algoCounts': counts,
        'possiblyTruncated': capped,
        'warning': '仅覆盖所列类型，满页可能截断。' + algos.NOTICE,
    }
    if isinstance(args, m.GetOpenOrders):
        base.update(
            data=[queries.summary(r, 'pending') for r in ordinary],
            ordinaryCount=len(ordinary),
            algos=orders,
        )
    else:
        base.update(data=orders)
    emit(**base)
    return 0


async def query(args: dm.ReadRequest) -> int:
    action = args.action
    if isinstance(args, m.Archive):
        report = await history.fetch(
            args.symbol,
            args.kind,
            okx.credentials('只读查询'),
            window=args.window() if isinstance(args, m.WindowedArchive) else None,
        )
        if product_name(args.symbol).startswith('coin_'):
            report['settle'] = args.symbol.partition('-')[0]
        emit(**report)
        return 0
    if isinstance(args, m.GetBalance):
        return show_query(
            args, [await queries.balance(okx.credentials('只读查询'), args.asset or 'USDT')]
        )
    if isinstance(args, m.GetTicker):
        if instrument_type(args.symbol) == 'FUTURES':
            await queries.product(args.symbol, 'close')
        return show_query(args, [okx.one(await queries.scoped(okx.TICKER, args.symbol))])
    if isinstance(args, m.Recent) and not 1 <= args.limit <= 100:
        raise ValueError('查询数量为 1 至 100')
    auth = okx.credentials('只读查询')
    if isinstance(args, (dm.GetOpenAlgoOrders, dm.GetAlgoOrder)):
        return await strategies(args, auth, [])
    if isinstance(args, m.GetPositions):
        rows = await queries.scoped(okx.POSITIONS, args.symbol, auth)
    elif isinstance(args, m.GetOrder):
        by = {'ordId': args.order_id} if args.order_id else {'clOrdId': args.client_id or ''}
        rows = [(await queries.detail(args.symbol, auth, **by))]
    else:
        path = {'pending': okx.PENDING, 'fills': okx.FILLS}[action]
        rows = await queries.scoped(
            path, args.symbol, auth, instType=instrument_type(args.symbol), limit=str(args.limit)
        )
    if isinstance(args, m.GetOpenOrders) and not args.ordinary_only:
        return await strategies(args, auth, rows)
    return show_query(args, rows)


def show_query(args: dm.ReadRequest, rows: list[Row]) -> int:
    action = args.action
    result: Row = {'action': action, 'data': [queries.summary(r, action) for r in rows]}
    if isinstance(args, m.Symbol):
        result['instId'] = args.symbol
    if isinstance(args, m.GetOpenOrders):
        result['warning'] = '仅普通挂单，未查策略委托。'
    if isinstance(args, m.GetOrder):
        result['warning'] = '保护参数仅表示订单配置，不能证明当前保护有效。'
    emit(**result)
    return 0


def identified(args: dm.WriteRequest, terms: Row, seed: str) -> list[Row]:
    targets = plans.targets(args, terms)
    if isinstance(args, dm.PlaceOrder) and args.client_id is not None:
        # Attached IDs have a 29-character prefix budget. Include the full caller ID
        # in the derivation so similarly prefixed parent orders keep distinct legs.
        seed = uuid5(NAMESPACE_OID, args.client_id).hex
    items = identify(targets, seed)
    if isinstance(args, m.WaitForOrders) and args.wait:
        order_wait.identify_protection(items)
    if isinstance(args, dm.PlaceOrder) and args.client_id is not None:
        items[0]['clOrdId'] = args.client_id
    return items


async def preflight(args: dm.WriteRequest, items: list[Row], terms: Row, auth: okx.Auth) -> None:
    symbol = args.symbol
    fresh = await queries.product(symbol, args.action)
    if any(fresh.get(k) != v for k, v in terms.items()):
        raise ValueError('合约规格已变化，请重新预览')
    if (
        identified(
            args,
            fresh,
            str(items[0].get('clOrdId') or items[0].get('algoClOrdId', '')),
        )
        != items
    ):
        raise ValueError('订单参数发生变化')
    if (
        not terms
        and fresh.get('ruleType') == 'pre_market'
        and args.action in ('open', 'batch', 'ladder', 'amend')
    ) and fresh != await queries.product(symbol, args.action):
        raise ValueError('盘前规格发生变化')
    terms.update(fresh)
    config = await queries.verify_mode(args, auth)
    if isinstance(args, dm.AlgoWrite):
        old = None
        if isinstance(args, (dm.AmendAlgoOrder, dm.CancelAlgoOrder)):
            old = await algos.existing(args, auth)
            emit(current=old, change=items[0], warning='撤改可能改变持仓保护。' + algos.NOTICE)
            if old != (await algos.existing(args, auth)):
                raise ValueError('策略状态变化，已中止')
        if isinstance(args, dm.PlaceAlgoOrder):
            (await algos.check_capacity(args, auth, algos.target(args, fresh), old))
    elif isinstance(args, dm.PlaceOrder) and args.action == 'close':
        (await queries.check_close(symbol, auth, items[0]))
    elif isinstance(args, dm.AmendOrder):
        snapshot = await queries.amend_snapshot(symbol, auth, items[0], fresh, one_way=args.one_way)
        emit(
            current=snapshot,
            change=items[0],
            warning='保持原附带保护。新张数为含已成交部分的总量。',
        )
        if snapshot != (
            await queries.amend_snapshot(symbol, auth, items[0], fresh, one_way=args.one_way)
        ):
            raise ValueError('订单状态变化，请重新核实')
    elif (
        isinstance(args, dm.PlaceOrder) and args.action == 'open' and (args.order_type == 'market')
    ):
        (await check_market_open(args, config, items[0], fresh))


async def check_market_open(args: dm.PlaceOrder, config: Row, item: Row, terms: Row) -> None:
    if (args.tp_pct is not None or args.sl_pct is not None) and config.get('acctLv') not in (
        '2',
        '3',
    ):
        raise ValueError('动态比例仅支持合约模式或跨币种保证金模式，未确认支持时停止')
    if 'mark' in (args.tp_type, args.sl_type):
        from votli.core.rest import one, rows

        leg = one(rows(item['attachAlgoOrds']))
        await algos.check_prices(
            leg | {'instId': args.symbol, 'side': 'sell' if args.position_side == 'long' else 'buy'}
        )
        return
    ticker = okx.one(await queries.scoped(okx.TICKER, args.symbol))
    if abs(time.time_ns() // 1_000_000 - positive(ticker.get('ts'))) > 10000:
        raise ValueError('行情时间与本机时间相差超过 10 秒')
    if args.tp_pct is not None or args.sl_pct is not None:
        split.check_spacing(item, positive(ticker.get('last')), positive(terms['tickSz']))
    else:
        protection(args.position_side, args.tp, args.sl, ticker.get('last') or '', terms)


def report(args: dm.WriteRequest, rows: list[Row], receipt: Row) -> int:
    prefix = trade_prefix('okx', product_name(args.symbol))
    statuses = {row['status'] for row in rows}
    status = rows[0]['status'] if len(statuses) == 1 else 'partial'
    if 'unknown' in statuses:
        status = 'unknown'
        for row in rows:
            if row['status'] == 'unknown':
                if isinstance(args, dm.AlgoWrite):
                    flag = '--algo-id' if 'algoId' in row else '--algo-client-id'
                    value = row.get('algoId') or row.get('algoClOrdId')
                    row['lookup'] = f'{prefix} get-algo-order --symbol {args.symbol} {flag} {value}'
                    continue
                option = (
                    f'--client-id {row["clOrdId"]}'
                    if 'clOrdId' in row
                    and not ('acknowledgementStatus' in row and row.get('ordId'))
                    else f'--order-id {row["ordId"]}'
                )
                row['lookup'] = f'{prefix} get-order --symbol {args.symbol} {option}'
    result: Row = {
        'status': status,
        'environment': 'live',
        'action': args.action,
        'instId': args.symbol,
        'warning': UNKNOWN if status == 'unknown' else caution(args),
    }
    if receipt:
        result['rawResponse'] = receipt
    if len(rows) == 1:
        result.update(rows[0])
    else:
        result['results'] = rows
    if (
        status != 'unknown'
        and not (isinstance(args, m.WaitForOrders) and args.wait)
        and args.action in ('open', 'ladder', 'batch')
        and not (isinstance(args, dm.PlaceOrder) and args.order_type == 'market')
    ):
        ids = [str(r['ordId']) for r in rows if r['status'] == 'accepted']
        if ids:
            result['cancelPreview'] = (
                f'{prefix} cancel-order --symbol {args.symbol} --order-ids ' + ' '.join(ids)
            )
    emit(**result)
    return receipt_exit(status)


async def submit(args: dm.WriteRequest, items: list[Row], terms: Row) -> int:
    async with AsyncExitStack() as stack:
        monitor = None
        try:
            auth = okx.credentials('实盘')
            if isinstance(args, m.WaitForOrders) and args.wait:
                monitor = order_wait.Monitor(items)
                await monitor.arm(stack, auth, args.symbol)
            # Check prices and position limits after any socket handshake.
            await preflight(args, items, terms, auth)
            if instrument_type(args.symbol) == 'FUTURES':
                active(terms.get('expTime'))
            if confirm := confirm_handoff.get():
                if monitor is None:
                    raise ValueError('Only monitored orders can be handed off')
                await confirm()
            if monitor is not None:
                monitor.guard()
        except (
            RejectedError,
            ValueError,
            KeyboardInterrupt,
            OSError,
            EOFError,
            asyncio.CancelledError,
        ):
            emit(status='not_sent', results=references(items, 'not_sent'))
            raise
        return await dispatch(args, items, terms, auth, monitor)


async def dispatch(
    args: dm.WriteRequest,
    items: list[Row],
    terms: Row,
    auth: okx.Auth,
    monitor: order_wait.Monitor | None,
) -> int:
    path = plans.route(args.action, len(items))
    receipt: Row = {}
    try:
        with transport.before_write.set(monitor.guard if monitor else None):
            response = await okx.post(path, auth, items, receipt=receipt)
        rows = (
            [algos.outcome(items[0], response)]
            if isinstance(args, dm.AlgoWrite)
            else okx.results(items, response)
        )
    except order_wait.NotReadyError:
        emit(status='not_sent', results=references(items, 'not_sent'))
        raise
    except asyncio.CancelledError:
        report(args, references(items, 'unknown'), {})
        raise
    except ValueError, OSError, KeyboardInterrupt:
        rows = references(items, 'unknown')
    okx.mask_unrelated(receipt, items)
    if monitor is not None and isinstance(args, m.WaitForOrders):
        try:
            await monitor.finish(auth, rows, args.timeout or 30, terms)
        except asyncio.CancelledError:
            report(args, rows, receipt)
            raise
        return report(args, rows, receipt)
    if (
        isinstance(args, dm.PlaceOrder)
        and args.action == 'open'
        and (args.tp_pct is not None or args.sl_pct is not None)
        and rows[0]['status'] == 'accepted'
    ):
        try:
            await split.reconcile(auth, items[0], rows[0], terms)
        except asyncio.CancelledError:
            report(args, rows, receipt)
            raise
    return report(args, rows, receipt)


async def trade(args: dm.WriteRequest) -> int:
    symbol = args.symbol
    terms: Row = {}
    if args.submit:
        require_terminal()
    checked = args.check or (args.submit and isinstance(args, dm.PlaceLadder) and not args.lot)
    if checked:
        terms = await queries.product(symbol, args.action)
    items = identified(args, terms, uuid4().hex)
    preview: Row = {
        'status': 'preview',
        'action': args.action,
        'environment': 'live' if args.submit else ('public' if checked else 'offline'),
        'productChecked': checked,
        'terms': terms,
        'warning': caution(args),
        'count': len(items),
    }
    if isinstance(args, m.WaitForOrders) and args.wait:
        preview.update(
            wait=True, timeout=args.timeout or 30, submitTransport='rest', updateTransport='ws'
        )
    if args.action in ('open', 'batch', 'ladder'):
        protection_modes = [plans.protection_mode(item) for item in items]
        preview['attachedProtection'] = protection_modes
        if 'none' in protection_modes:
            preview['warning'] = '存在无附带止盈止损的开仓单，成交后该单无保护。' + STP
        elif any(mode != 'tp_sl' for mode in protection_modes):
            preview['warning'] = '仅附单侧保护，请核对缺少的保护方向。' + caution(args)
    if not checked:
        preview['warning'] = str(preview['warning']) + '预览未核验交易所实时规格。'
    if len(items) == 1:
        preview['order'] = items[0]
    else:
        preview['orders'] = items
    if 'sz' in items[0]:
        preview['totalSz'] = format(sum(positive(i['sz']) for i in items), 'f')
    emit(**preview)
    return (await submit(args, items, terms)) if args.submit else 0


class OKX(Contract):
    name = 'okx'
    shared_wait = True
    strategy = OKXStrategy
    network_scope = replace(
        okx.NETWORK,
        streams=(streams.PUBLIC, streams.CANDLES),
        private_streams=(private.PRIVATE, private.BUSINESS),
        path_intervals=((okx.ALGOS, 0.11), (okx.ALGO_HISTORY, 0.11), (okx.ALGO, 0.11)),
    )
    settings = NativeSettings
    closing = NativeClose
    trigger = NativeTrigger
    _precheck = staticmethod(precheck.estimate)
    capabilities = DerivativeCapabilities(
        stream_symbol_limit=32,
        stream_intervals=tuple(streams.INTERVALS),
        liquidation_scope='SWAP',
        stream_views=(
            (m.WatchTicker, 1500),
            (m.WatchOrderBook, 1500),
            (m.WatchMarkPrice, 12_000),
            (m.WatchIndexPrice, 65_000),
            (m.WatchFundingRate, 95_000),
            (m.WatchOpenInterest, 5000),
        ),
        wait_for_orders=True,
        private_session=frozenset(
            {
                dm.PlaceOrder,
                dm.PlaceBatchOrders,
                m.GetOrder,
                m.GetOpenOrders,
                m.GetFills,
                m.GetBalance,
                m.GetPositions,
                dm.GetAlgoOrder,
                dm.GetOpenAlgoOrders,
            }
        ),
        strategy=OKXStrategy.support,
        order_precheck='margin_change',
        fill_history_window_days=7,
        fill_history_retention_months=3,
        order_history_window_days=7,
        order_history_retention_days=7,
        order_client_input=True,
        position_mode_scope='account',
        long_short_samples=tuple(market.RATIO_PATHS),
        long_short_periods=market.RATIO_PERIODS,
        long_short_limit=100,
        tier_margin_mode=True,
        position_mode_reference=False,
        margin_mode_scope='order',
        isolated_hedge_leverage='per-side',
        native_unit=m.QuantityUnit.CONTRACT,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                dm.GetPositionMode,
                dm.SetPositionMode,
                dm.GetMarginMode,
                dm.GetLeverage,
                dm.AdjustIsolatedMargin,
                dm.SetLeverage,
                m.GetFundingRate,
                m.GetFundingRateHistory,
                m.GetRecentTrades,
                m.WatchTrades,
                m.WatchCandles,
                m.WatchLiquidations,
                m.WatchOpenInterest,
                m.WatchFundingRate,
                m.WatchIndexPrice,
                m.WatchMarkPrice,
                m.WatchTicker,
                m.WatchOrderBook,
                m.WatchOrders,
                m.WatchFills,
                m.WatchAlgoOrders,
                m.WatchPositions,
                m.WatchBalance,
                m.GetOrderBook,
                m.GetCandles,
                m.GetOpenInterest,
                dm.GetPositionTiers,
                dm.GetLongShortRatio,
                m.GetMarkPrice,
                m.GetIndexPrice,
                m.GetPermissions,
                dm.GetMaxOrderSize,
                m.GetFeeRates,
                m.GetBalance,
                m.GetPositions,
                dm.GetPositionHistory,
                m.GetBills,
                dm.PlaceOrder,
                dm.ClosePosition,
                dm.PlaceTrailingStop,
                dm.PlaceTriggerOrder,
                dm.PlaceBatchOrders,
                dm.PlaceLadder,
                m.GetOrder,
                m.GetOrderHistory,
                dm.GetAlgoOrderHistory,
                m.GetOpenOrders,
                dm.AmendBatchOrders,
                dm.AmendOrder,
                dm.CancelOrder,
                dm.PlaceAlgoOrder,
                dm.GetAlgoOrder,
                GetStrategy,
                dm.GetOpenAlgoOrders,
                dm.AmendAlgoOrder,
                dm.CancelAlgoOrder,
                m.GetFills,
                m.GetFillHistory,
            }
        ),
        position_history_kind='updates',
        candle_window=True,
        funding_history_window=True,
        candle_intervals=tuple(market.INTERVALS),
        funding_history_limit=400,
        max_size_scope='margin_mode',
        amend_batch_limit=20,
        trailing_scope='quantity',
        trailing_callbacks=('distance', 'pct'),
        trailing_trigger_types=('last',),
        trailing_activation_required=False,
        recent_trades_limit=500,
        book_limit=400,
        candle_limit=300,
        position_modes=('hedge', 'one-way'),
        market_order=True,
        limit_order=True,
        close_position_method='close-position',
        position_limit_protection=True,
        attached_limit_protection=True,
        attached_trigger_types=('last', 'mark'),
        paired_protection='oco',
        trigger_direction='inferred',
        post_only=True,
        reduce_only=True,
        hedge_reduce_only_via='position-side',
        time_in_force=('gtc', 'ioc', 'fok'),
        algo_client_lookup=True,
        attached_protection=True,
        batch_protection=True,
        dynamic_protection=True,
        split_take_profit=True,
        oco=True,
        amend_oco=True,
        partial_amend=True,
        batch_limit=20,
        cancel_limit=20,
    )
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    _max_size = staticmethod(max_size)
    amend_batch = NativeAmend
    trailing = NativeTrailing
    _fees = staticmethod(fees)
    _interest = staticmethod(market.interest)
    _tiers = staticmethod(market.tiers)
    _long_short = staticmethod(market.long_short)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _candles = staticmethod(market.candles)
    normalize_symbol = staticmethod(instrument)
    validate_client_id = staticmethod(client_id)
    _permissions = staticmethod(check_account)
    _read = staticmethod(query)
    _write = staticmethod(trade)

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is not None and (tracker := private.tracker_for(request)):
            return private.observe(self.pool, tracker)
        if self.pool is not None and isinstance(request, m.WatchLiquidations):
            return streams.liquidations(self.pool.feed(streams.PUBLIC))
        if self.pool is not None and isinstance(request, m.WatchCandles):
            return streams.candles(self.pool.feed(streams.CANDLES), request)
        if self.pool is not None and isinstance(request, m.PublicWatch):
            return streams.public_stream(self.pool.feed(streams.PUBLIC), request)
        return super()._stream(request)

    @classmethod
    async def _instrument(cls, symbol: str) -> dm.Instrument:
        return cls._spec(symbol, await queries.product(symbol, 'close'))

    @staticmethod
    async def _instruments() -> list[Row]:
        return await okx.get(okx.INSTRUMENTS, instType='SWAP')

    @classmethod
    def _parse_instrument(cls, data: Row) -> dm.Instrument:
        kind = 'inverse' if cls.product.startswith('coin_') else 'linear'
        if data.get('ctType') != kind:
            raise CatalogExclusionError('product', 'Different OKX contract family')
        if data.get('state') != 'live':
            raise CatalogExclusionError('unavailable', 'Inactive OKX contract')
        symbol = cls.normalize_symbol(str(data.get('instId')))
        return cls._spec(symbol, product_terms(symbol, data))

    @classmethod
    def _spec(cls, symbol: str, t: Row) -> dm.Instrument:
        inverse = cls.product.startswith('coin_')
        dated = cls.product == 'coin_futures'
        return dm.Instrument(
            venue=cls.name,
            product=cls.product,
            expires_at=active(t['expTime']) if dated else None,
            trading_status='live' if dated else None,
            inverse=inverse,
            contract_value_currency='USD' if inverse else None,
            settle=symbol.partition('-')[0] if inverse else 'USDT',
            quote='USD' if inverse else 'USDT',
            symbol=symbol,
            base=symbol.split('-', maxsplit=1)[0],
            quantity_unit=cls.capabilities.native_unit,
            contract_size=positive(t['ctVal']) * positive(t['ctMult']),
            price_tick=positive(t['tickSz']),
            minimum=positive(t['minSz']),
            step=positive(t['lotSz']),
            limit_max=positive(t['maxLmtSz']),
            stop_max=positive(t['maxStopSz']),
            market_max=positive(t['maxMktSz']),
            market_step=positive(t['lotSz']),
            market_min=positive(t['minSz']),
        )

    def validate(self, request: m.Request) -> None:
        super().validate(request)
        if isinstance(request, dm.PlaceBatchOrders):
            if any(len(row) not in (2, 4) for row in request.order):
                raise ValueError('Invalid OKX batch')
        elif isinstance(request, dm.PlaceOrder):
            if request.tp_pct is None and request.sl_pct is None:
                if request.trigger_type is not None or request.tp_quantities is not None:
                    raise ValueError('Missing percentage protection')
            elif (
                request.order_type != 'market'
                or request.trigger_type != 'last'
                or request.tp is not None
                or request.sl is not None
                or (request.tp_quantities is not None and not request.tp_pct)
                or request.tp_pct == ()
            ):
                raise ValueError('Invalid percentage protection')


INVERSE_MANAGEMENT = (
    dm.GetMaxOrderSize,
    dm.GetLeverage,
    dm.GetPositionMode,
    dm.GetLongShortRatio,
    dm.GetPositionTiers,
    m.GetBills,
    dm.GetPositionHistory,
    m.GetFillHistory,
    m.GetOrderHistory,
    dm.GetAlgoOrderHistory,
    dm.PlaceBatchOrders,
    dm.AmendBatchOrders,
    dm.AmendOrder,
    dm.ClosePosition,
    dm.PlaceAlgoOrder,
    dm.GetAlgoOrder,
    GetStrategy,
    dm.CancelAlgoOrder,
    dm.AmendAlgoOrder,
    dm.PlaceTriggerOrder,
    dm.PlaceTrailingStop,
)


class CoinAmend(NativeAmend):
    product = 'coin_perpetual'


class OKXInverse(OKX):
    network_scope = okx.NETWORK
    settings = InverseSettings
    amend_batch = CoinAmend
    product = 'coin_perpetual'
    normalize_symbol = staticmethod(inverse_symbol)
    capabilities = native_contract(
        OKX.capabilities,
        inverse=True,
        extra=INVERSE_MANAGEMENT,
        multi_cancel=True,
        ratios=True,
        precheck=True,
    )


class DeliveryAmend(NativeAmend):
    product = 'coin_futures'


class OKXFutures(OKXInverse):
    amend_batch = DeliveryAmend
    product = 'coin_futures'
    normalize_symbol = staticmethod(delivery_symbol)
    capabilities = native_contract(
        OKX.capabilities,
        inverse=True,
        funding=False,
        extra=INVERSE_MANAGEMENT,
        multi_cancel=True,
        ratios=True,
        precheck=True,
    )

    @staticmethod
    async def _instruments() -> list[Row]:
        return await okx.get(okx.INSTRUMENTS, instType='FUTURES')
