import asyncio
import time
from uuid import uuid4

from votli import envfile
from votli import models as m
from votli.cex.base import Derivative
from votli.cex.common import Row, identify, positive, references
from votli.cex.expiry import active
from votli.cex.okx import algos, history, market, plans, queries, split
from votli.cex.okx import client as okx
from votli.cex.okx.amend import NativeAmend
from votli.cex.okx.capacity import max_size
from votli.cex.okx.close import NativeClose
from votli.cex.okx.fees import fees
from votli.cex.okx.order import (
    delivery_symbol,
    instrument,
    instrument_type,
    inverse_symbol,
    product_name,
    product_terms,
    protection,
)
from votli.cex.okx.settings import NativeSettings
from votli.cex.okx.trailing import NativeTrailing
from votli.cex.okx.trigger import NativeTrigger
from votli.cex.products import native_contract, trade_prefix
from votli.cex.runtime import (
    RejectedError,
    client_id,
    emit,
    hidden_input,
    receipt_exit,
    require_terminal,
)


STP = '自成交保护 cancel_taker 可能在部分成交后取消新单余量。'
NOTICE = (
    STP
    + '受理不代表成交或变更生效。开仓按最新价触发市价止盈止损，可能滑点。完全成交前勿假定部分成交已有保护，之后仍需核实保护状态。'
)
UNKNOWN = '提交结果未知，勿重复提交，请按订单标识核查订单、成交及保护状态。'


def prompt(label: str) -> okx.Auth:
    return okx.Auth(*hidden_input(label, envfile.KEYS))


def credentials(label: str) -> okx.Auth:
    require_terminal()
    return envfile.load() or prompt(label)


def account_permissions(value: object) -> str:
    if not isinstance(value, str):
        return 'unknown'
    permissions = [part.strip() for part in value.split(',')]
    if not set(permissions) <= {'read_only', 'trade', 'withdraw'}:
        return 'unknown'
    return ','.join(dict.fromkeys(permissions))


async def check_account() -> int:
    config = okx.one(await okx.get(okx.CONFIG, credentials('只读核验')))
    mode = config.get('posMode')
    emit(
        authenticated=True,
        perm=account_permissions(config.get('perm')),
        posMode=mode if mode in ('long_short_mode', 'net_mode') else 'unknown',
        supported=mode in ('long_short_mode', 'net_mode'),
    )
    return 0


def caution(args: m.WriteRequest) -> str:
    action = args.action
    if (
        isinstance(args, m.PlaceOrder)
        and action == 'open'
        and (args.tp_pct is not None or args.sl_pct is not None)
    ):
        return STP + split.NOTICE
    if action in algos.WRITES:
        return algos.NOTICE
    if isinstance(args, m.CancelOrder):
        return '仅撤指定订单。受理后请查单核对撤销状态及已成交量。'
    if isinstance(args, m.AmendOrder):
        return '只改限价开仓单，保持原保护。改单无法指定自成交保护模式。新总张数包含已成交量，受理后请核对订单。'
    if action == 'close':
        return STP + '不保证完成平仓。市价可能滑点，受理后请复核剩余仓位及挂单。'
    return NOTICE


async def strategies(
    args: m.GetAlgoOrder | m.GetOpenAlgoOrders | m.GetOpenOrders,
    auth: okx.Auth,
    ordinary: list[Row],
) -> int:
    if isinstance(args, m.GetAlgoOrder):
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


async def query(args: m.ReadRequest) -> int:
    action = args.action
    if isinstance(args, m.Archive):
        report = await history.fetch(
            args.symbol,
            args.kind,
            credentials('只读查询'),
            window=args.window() if isinstance(args, m.GetPositionHistory) else None,
        )
        if product_name(args.symbol).startswith('coin_'):
            report['settle'] = args.symbol.partition('-')[0]
        emit(**report)
        return 0
    if isinstance(args, m.GetBalance):
        return show_query(
            args, [await queries.balance(credentials('只读查询'), args.asset or 'USDT')]
        )
    if isinstance(args, m.GetTicker):
        if instrument_type(args.symbol) == 'FUTURES':
            await product(args.symbol, 'close')
        return show_query(args, [okx.one(await queries.scoped(okx.TICKER, args.symbol))])
    if isinstance(args, m.Recent) and not 1 <= args.limit <= 100:
        raise ValueError('查询数量为 1 至 100')
    auth = credentials('只读查询')
    if isinstance(args, (m.GetOpenAlgoOrders, m.GetAlgoOrder)):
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


def show_query(args: m.ReadRequest, rows: list[Row]) -> int:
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


async def product(symbol: str, action: str) -> Row:
    row = okx.one(await okx.get(okx.INSTRUMENTS, instType=instrument_type(symbol), instId=symbol))
    return product_terms(symbol, row, action=action)


async def verify_mode(args: m.WriteRequest, auth: okx.Auth) -> Row:
    config = okx.one(await okx.get(okx.CONFIG, auth))
    if config.get('posMode') != ('net_mode' if args.one_way else 'long_short_mode'):
        raise ValueError('账户持仓模式不符，未修改账户模式')
    if (
        args.one_way
        and isinstance(args, (m.PlaceOrder, m.PlaceBatchOrders, m.PlaceLadder))
        and args.action != 'close'
    ):
        await queries.check_entry(args.symbol, auth, args.position_side, args.margin_mode)
    return config


async def preflight(args: m.WriteRequest, items: list[Row], terms: Row) -> okx.Auth:
    auth = credentials('实盘')
    symbol = args.symbol
    fresh = await product(symbol, args.action)
    if any(fresh.get(k) != v for k, v in terms.items()):
        raise ValueError('合约规格已变化，请重新预览')
    if (
        identify(
            plans.targets(args, fresh),
            str(items[0].get('clOrdId') or items[0].get('algoClOrdId', '')),
        )
        != items
    ):
        raise ValueError('订单参数发生变化')
    if (
        not terms
        and fresh.get('ruleType') == 'pre_market'
        and args.action in ('open', 'batch', 'ladder', 'amend')
    ) and fresh != await product(symbol, args.action):
        raise ValueError('盘前规格发生变化')
    terms.update(fresh)
    config = await verify_mode(args, auth)
    if isinstance(args, m.AlgoWrite):
        old = None
        if isinstance(args, (m.AmendAlgoOrder, m.CancelAlgoOrder)):
            old = await algos.existing(args, auth)
            emit(current=old, change=items[0], warning='撤改可能改变持仓保护。' + algos.NOTICE)
            if old != (await algos.existing(args, auth)):
                raise ValueError('策略状态变化，已中止')
        if isinstance(args, m.PlaceAlgoOrder):
            (await algos.check_capacity(args, auth, algos.target(args, fresh), old))
    elif isinstance(args, m.PlaceOrder) and args.action == 'close':
        (await queries.check_close(symbol, auth, items[0]))
    elif isinstance(args, m.AmendOrder):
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
    elif isinstance(args, m.PlaceOrder) and args.action == 'open' and (args.order_type == 'market'):
        (await check_market_open(args, config, items[0], fresh))
    return auth


async def check_market_open(args: m.PlaceOrder, config: Row, item: Row, terms: Row) -> None:
    if (args.tp_pct is not None or args.sl_pct is not None) and config.get('acctLv') not in (
        '2',
        '3',
    ):
        raise ValueError('动态比例仅支持合约模式或跨币种保证金模式，未确认支持时停止')
    if 'mark' in (args.tp_type, args.sl_type):
        from votli.cex.rest import one, rows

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


def report(args: m.WriteRequest, rows: list[Row], receipt: Row) -> int:
    prefix = trade_prefix('okx', product_name(args.symbol))
    statuses = {row['status'] for row in rows}
    status = rows[0]['status'] if len(statuses) == 1 else 'partial'
    if 'unknown' in statuses:
        status = 'unknown'
        for row in rows:
            if row['status'] == 'unknown':
                if isinstance(args, m.AlgoWrite):
                    flag = '--algo-id' if 'algoId' in row else '--algo-client-id'
                    value = row.get('algoId') or row.get('algoClOrdId')
                    row['lookup'] = f'{prefix} get-algo-order --symbol {args.symbol} {flag} {value}'
                    continue
                option = (
                    f'--client-id {row["clOrdId"]}'
                    if 'clOrdId' in row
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
        and args.action in ('open', 'ladder', 'batch')
        and not (isinstance(args, m.PlaceOrder) and args.order_type == 'market')
    ):
        ids = [str(r['ordId']) for r in rows if r['status'] == 'accepted']
        if ids:
            result['cancelPreview'] = (
                f'{prefix} cancel-order --symbol {args.symbol} --order-ids ' + ' '.join(ids)
            )
    emit(**result)
    return receipt_exit(status)


async def submit(args: m.WriteRequest, items: list[Row], terms: Row) -> int:
    try:
        auth = await preflight(args, items, terms)
        if instrument_type(args.symbol) == 'FUTURES':
            active(terms.get('expTime'))
    except RejectedError, ValueError, KeyboardInterrupt, OSError, EOFError, asyncio.CancelledError:
        emit(status='not_sent', results=references(items, 'not_sent'))
        raise
    path = plans.route(args.action, len(items))
    receipt: Row = {}
    try:
        response = await okx.post(path, auth, items, receipt=receipt)
        rows = (
            [algos.outcome(items[0], response)]
            if isinstance(args, m.AlgoWrite)
            else okx.results(items, response)
        )
    except asyncio.CancelledError:
        report(args, references(items, 'unknown'), {})
        raise
    except ValueError, OSError, KeyboardInterrupt:
        rows = references(items, 'unknown')
    okx.mask_unrelated(receipt, items)
    if (
        isinstance(args, m.PlaceOrder)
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


async def trade(args: m.WriteRequest) -> int:
    symbol = args.symbol
    terms: Row = {}
    if args.submit:
        require_terminal()
    checked = args.check or (args.submit and isinstance(args, m.PlaceLadder) and not args.lot)
    if checked:
        terms = await product(symbol, args.action)
    items = identify(plans.targets(args, terms), uuid4().hex)
    preview: Row = {
        'status': 'preview',
        'action': args.action,
        'environment': 'live' if args.submit else ('public' if checked else 'offline'),
        'productChecked': checked,
        'terms': terms,
        'warning': caution(args),
        'count': len(items),
    }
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


class OKX(Derivative):
    name = 'okx'
    settings = NativeSettings
    closing = NativeClose
    trigger = NativeTrigger
    capabilities = m.DerivativeCapabilities(
        position_mode_scope='account',
        position_mode_reference=False,
        margin_mode_scope='order',
        isolated_hedge_leverage='per-side',
        native_unit=m.QuantityUnit.CONTRACT,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetPositionMode,
                m.SetPositionMode,
                m.GetMarginMode,
                m.GetLeverage,
                m.AdjustIsolatedMargin,
                m.SetLeverage,
                m.GetFundingRate,
                m.GetFundingRateHistory,
                m.GetRecentTrades,
                m.GetOrderBook,
                m.GetCandles,
                m.GetOpenInterest,
                m.GetMarkPrice,
                m.GetIndexPrice,
                m.GetPermissions,
                m.GetMaxOrderSize,
                m.GetFeeRates,
                m.GetBalance,
                m.GetPositions,
                m.GetPositionHistory,
                m.GetBills,
                m.PlaceOrder,
                m.ClosePosition,
                m.PlaceTrailingStop,
                m.PlaceTriggerOrder,
                m.PlaceBatchOrders,
                m.PlaceLadder,
                m.GetOrder,
                m.GetOrderHistory,
                m.GetAlgoOrderHistory,
                m.GetOpenOrders,
                m.AmendBatchOrders,
                m.AmendOrder,
                m.CancelOrder,
                m.PlaceAlgoOrder,
                m.GetAlgoOrder,
                m.GetOpenAlgoOrders,
                m.AmendAlgoOrder,
                m.CancelAlgoOrder,
                m.GetFills,
                m.GetFillHistory,
            }
        ),
        position_history_kind='updates',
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
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _candles = staticmethod(market.candles)
    normalize_symbol = staticmethod(instrument)
    validate_client_id = staticmethod(client_id)
    _permissions = staticmethod(check_account)
    _read = staticmethod(query)
    _write = staticmethod(trade)

    @classmethod
    async def _instrument(cls, symbol: str) -> m.Instrument:
        return cls._spec(symbol, await product(symbol, 'close'))

    @staticmethod
    async def _instruments() -> list[Row]:
        return await okx.get(okx.INSTRUMENTS, instType='SWAP')

    @classmethod
    def _parse_instrument(cls, data: Row) -> m.Instrument:
        symbol = cls.normalize_symbol(str(data.get('instId')))
        return cls._spec(symbol, product_terms(symbol, data))

    @classmethod
    def _spec(cls, symbol: str, t: Row) -> m.Instrument:
        inverse = cls.product.startswith('coin_')
        dated = cls.product == 'coin_futures'
        return m.Instrument(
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
        if isinstance(request, m.PlaceBatchOrders):
            if any(len(row) not in (2, 4) for row in request.order):
                raise ValueError('Invalid OKX batch')
        elif isinstance(request, m.PlaceOrder):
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
    m.GetBills,
    m.GetPositionHistory,
    m.GetFillHistory,
    m.GetOrderHistory,
    m.GetAlgoOrderHistory,
    m.PlaceBatchOrders,
    m.AmendBatchOrders,
    m.AmendOrder,
    m.ClosePosition,
    m.PlaceAlgoOrder,
    m.GetAlgoOrder,
    m.CancelAlgoOrder,
    m.AmendAlgoOrder,
    m.PlaceTriggerOrder,
    m.PlaceTrailingStop,
)


class CoinAmend(NativeAmend):
    product = 'coin_perpetual'


class OKXInverse(OKX):
    amend_batch = CoinAmend
    product = 'coin_perpetual'
    normalize_symbol = staticmethod(inverse_symbol)
    capabilities = native_contract(
        OKX.capabilities, inverse=True, extra=INVERSE_MANAGEMENT, multi_cancel=True, ratios=True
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
    )

    @staticmethod
    async def _instruments() -> list[Row]:
        return await okx.get(okx.INSTRUMENTS, instType='FUTURES')
