"""The same market, account and trade entry points, with a cash-only command registry."""

import asyncio
import re
from abc import abstractmethod
from dataclasses import dataclass
from shlex import quote as shell_quote
from typing import TYPE_CHECKING, ClassVar, Literal, TypedDict, Unpack
from uuid import uuid4

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.events import emit, receipt_exit
from votli.core.exchange import Exchange, Module, Operation, Subscription
from votli.core.rest import identifier, one, row, rows, text
from votli.core.values import Row, number, positive
from votli.products import strategies
from votli.products.cancel import cancel_all
from votli.products.history import export_history
from votli.products.market import candles
from votli.products.market.base import BookReads
from votli.products.market.catalog import CatalogExclusionError, discover
from votli.products.receipts import Ack, OrderRef, order_id
from votli.products.spot import algos, batch, records
from votli.products.spot import models as s
from votli.products.spot.cancel import CashCancel


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core.exchange import Registry


type SingleWrite = s.PlaceOrder | s.PlaceAlgoOrder | s.CancelOrder | s.AmendOrder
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
    watch_trades = Subscription(m.WatchTrades)
    watch_ticker = Subscription(m.WatchTicker)
    watch_order_book = Subscription(m.WatchOrderBook)
    watch_candles = Subscription(m.WatchCandles)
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
    watch_balance = Subscription(s.WatchBalance)
    get_permissions = Operation(m.GetPermissions)
    get_bills = Operation(s.GetBills)


class Trade(Module['Spot']):
    _registry = OPERATIONS
    get_strategy = Operation(strategies.GetStrategy)
    place_twap_order = Operation(strategies.PlaceTwapOrder)
    place_iceberg_order = Operation(strategies.PlaceIcebergOrder)
    get_strategies = Operation(strategies.GetStrategies)
    cancel_strategy = Operation(strategies.CancelStrategy)
    place_order = Operation(s.PlaceOrder)
    place_algo_order = Operation(s.PlaceAlgoOrder)
    get_algo_order = Operation(s.GetAlgoOrder)
    get_algo_order_history = Operation(s.GetAlgoOrderHistory)
    get_open_algo_orders = Operation(s.GetOpenAlgoOrders)
    cancel_algo_order = Operation(s.CancelAlgoOrder)
    place_batch_orders = Operation(s.PlaceBatchOrders)
    amend_batch_orders = Operation(s.AmendBatchOrders)
    amend_order = Operation(s.AmendOrder)
    cancel_order = Operation(s.CancelOrder)
    cancel_all_orders = Operation(m.CancelAllOrders)
    get_order = Operation(m.GetOrder)
    watch_orders = Subscription(m.WatchOrders)
    watch_algo_orders = Subscription(m.WatchAlgoOrders)
    watch_fills = Subscription(m.WatchFills)
    get_open_orders = Operation(s.GetOpenOrders)
    get_fills = Operation(m.GetFills)
    get_fill_history = Operation(m.GetFillHistory)
    get_order_history = Operation(m.GetOrderHistory)


@dataclass(frozen=True, kw_only=True)
class GroupAck(Ack):
    """A receipt for a native group need not identify which ID is the parent."""

    group_id: str
    member_ids: tuple[str, ...]


class Features(TypedDict, total=False):
    streams: tuple[type[m.Watch], ...]
    stream_intervals: tuple[str, ...]
    stream_symbol_limit: int
    stream_views: tuple[tuple[type[m.PublicWatch], int], ...]
    iceberg_max_children: int
    twap: strategies.Twap
    strategy: strategies.Support
    strategy_actions: tuple[type[strategies.StrategyRequest], ...]
    display: Literal['icebergQty', 'displayvol']
    display_post_only: bool
    display_attached: bool
    candle_window: bool
    candle_retention_limit: int
    candle_page_limit: int | None
    permissions: s.PermissionScope
    fees: bool
    fill_history: bool
    order_history: bool
    bills: bool
    bracket_stop_limit: bool
    bracket_sides: tuple[Literal['buy', 'sell'], ...]
    buy_bracket: bool
    exits: tuple[Literal['market', 'limit'], ...]
    oco: bool
    oco_buy_limit_required: bool
    algo_types: tuple[str, ...]
    algo_operations: tuple[type[s.AlgoQuery | s.CancelAlgoOrder | s.GetAlgoOrderHistory], ...]
    algo_client: bool
    amend_precheck: Literal['edit_preview']
    order_precheck: m.OrderPrecheck
    order_client_input: bool
    attached: Literal['market-or-limit', 'limit']
    attached_tif: tuple[m.TimeInForce, ...]
    attached_buy: tuple[s.Unit, ...]
    attached_sell: tuple[s.Unit, ...]
    amend: Literal['partial', 'both', 'reduce']
    replaces: bool
    batch_protection: bool
    batch_limit: int
    amend_batch_limit: int
    cancel_limit: int | None
    cancel_all_kinds: tuple[m.CancelKind, ...]
    cancel_all_limit: int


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
    book_depths: tuple[int, ...] = (),
    **features: Unpack[Features],
) -> s.Capabilities:
    amend = features.get('amend')
    attached = 'attached' in features
    return s.Capabilities(
        stream_views=features.get('stream_views', ()),
        stream_intervals=features.get('stream_intervals', ()),
        stream_symbol_limit=features.get('stream_symbol_limit', 1),
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetRecentTrades,
                *features.get('streams', ()),
                m.GetOrderBook,
                m.GetCandles,
                *([m.GetFeeRates] if features.get('fees', True) else []),
                s.GetBalance,
                *([m.GetPermissions] if features.get('permissions') else []),
                *([s.GetBills] if features.get('bills') else []),
                s.PlaceOrder,
                *([strategies.GetStrategy] if features.get('strategy') else []),
                *features.get('strategy_actions', ()),
                *([s.PlaceAlgoOrder] if features.get('exits') else []),
                *(
                    features.get(
                        'algo_operations', (s.GetAlgoOrder, s.GetOpenAlgoOrders, s.CancelAlgoOrder)
                    )
                    if features.get('algo_types')
                    else []
                ),
                *([s.PlaceBatchOrders] if features.get('batch_limit') else []),
                *([s.AmendBatchOrders] if features.get('amend_batch_limit') else []),
                *([s.AmendOrder] if amend else []),
                s.CancelOrder,
                *([m.CancelAllOrders] if features.get('cancel_all_kinds') else []),
                m.GetOrder,
                s.GetOpenOrders,
                m.GetFills,
                *([m.GetFillHistory] if features.get('fill_history') else []),
                *([m.GetOrderHistory] if features.get('order_history') else []),
            }
        ),
        twap=features.get('twap'),
        iceberg_max_children=features.get('iceberg_max_children', 0),
        strategy=features.get('strategy'),
        display_quantity_field=features.get('display'),
        display_post_only=features.get('display_post_only', False),
        display_attached=features.get('display_attached', False),
        permission_scope=features.get('permissions'),
        cash_algo_types=features.get('algo_types', ()),
        algo_client_lookup=features.get('algo_client', False),
        order_precheck=features.get('order_precheck'),
        amend_precheck=features.get('amend_precheck'),
        order_client_input=features.get('order_client_input', False),
        exit_order_types=features.get('exits', ()),
        exit_trigger_types=('last',) if features.get('exits') else (),
        oco=features.get('oco', False),
        oco_buy_limit_required=features.get('oco_buy_limit_required', False),
        bracket_stop_limit=features.get('bracket_stop_limit', False),
        bracket_sides=features.get('bracket_sides', ()),
        buy_bracket=features.get('buy_bracket', False),
        attached_protection=attached,
        attached_time_in_force=features.get('attached_tif', tif) if attached else (),
        attached_limit_protection=attached,
        attached_limit_required=features.get('attached') == 'limit',
        attached_trigger_types=('last',) if attached else (),
        attached_market_buy_units=features.get('attached_buy', ()),
        attached_market_sell_units=features.get('attached_sell', ()),
        amend_replaces_order=features.get('replaces', False),
        batch_limit=features.get('batch_limit', 0),
        batch_protection=features.get('batch_protection', False),
        amend_batch_limit=features.get('amend_batch_limit', 0),
        cancel_limit=features.get('cancel_limit', 1),
        cancel_all_kinds=features.get('cancel_all_kinds', ()),
        cancel_all_limit=features.get('cancel_all_limit'),
        partial_amend=amend in ('partial', 'reduce'),
        amend_reduction_only=amend == 'reduce',
        market_buy_units=buy,
        market_sell_units=sell,
        candle_window=features.get('candle_window', False),
        candle_retention_limit=features.get('candle_retention_limit'),
        candle_page_limit=features.get('candle_page_limit'),
        candle_intervals=tuple(intervals),
        candle_limit=limit,
        recent_trades_limit=recent_trades_limit,
        book_limit=book_limit,
        time_in_force=tif,
        post_only=post_only,
        book_depths=book_depths,
    )


class Spot(Exchange, BookReads):
    capabilities: s.Capabilities
    strategy: ClassVar[type[strategies.Strategy]]
    product = 'spot'
    operations = OPERATIONS
    separator: ClassVar[str] = ''
    fill_warning: ClassVar[str] = ''
    order_retention_days: ClassVar[int | None] = None
    fill_retention_days: ClassVar[int | None] = None
    batch_read_delay: ClassVar[float] = 0.0
    base_asset = staticmethod(s.asset)
    validate_id = staticmethod(order_id)
    validate_algo_id = staticmethod(identifier)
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
            raise CatalogExclusionError('symbol', 'Expected the native cash trading pair')
        return value

    @classmethod
    def pair(cls, raw: Row, symbol: str, base: str, quote: str) -> Pair:
        name = cls.normalize(text(raw.get(symbol)))
        lhs = cls.base_asset(raw.get(base))
        rhs = s.asset(raw.get(quote))
        if name != (lhs + cls.separator + rhs).upper() or lhs.upper() == rhs.upper():
            raise CatalogExclusionError('symbol', 'Spot pair identity mismatch')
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

    async def permissions(self) -> Row:
        raise NotImplementedError

    async def bills(self, asset: str) -> Row:
        raise NotImplementedError

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        raise NotImplementedError

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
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
        if isinstance(req, (m.GetOrderHistory, m.GetFillHistory)):
            req.check_window(
                records.now_ms(),
                7,
                self.order_retention_days if req.kind == 'orders' else self.fill_retention_days,
            )
        if isinstance(req, (s.GetBalance, s.WatchBalance)) and req.asset is not None:
            self.base_asset(req.asset)
        if isinstance(req, m.Symbol):
            self.normalize(req.symbol)
        if isinstance(req, (s.GetOpenAlgoOrders, s.GetAlgoOrder, s.CancelAlgoOrder)):
            algos.validate(self, req)
        if isinstance(req, s.PlaceOrder) and req.client_id is not None:
            self.validate_client(req.client_id)
        if isinstance(req, (s.PlaceOrder, s.PlaceAlgoOrder)):
            req.validate_order()
        if isinstance(req, s.AmendOrder):
            self.validate_id(req.order_id)
            req.validate_change()
        if isinstance(req, (s.CancelOrder, s.PlaceBatchOrders, s.AmendBatchOrders)):
            batch.validate(self, req)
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
            result = await candles.fetch(req, self.bars, self.candle_grid)
            if self.capabilities.candle_retention_limit:
                result['retentionLimit'] = self.capabilities.candle_retention_limit
            return result | {
                'quoteUnit': spec.quote,
                'baseUnit': spec.base,
            }
        return await self._private_read(req)

    async def _account_terms(self, req: m.GetPermissions | m.GetFeeRates) -> Row:
        if isinstance(req, m.GetFeeRates):
            await self.instrument(req.symbol)
            return await self._fees(req.symbol, spot=True)
        self.authorize()
        # Never forward key identity, account IDs, IP restrictions or arbitrary metadata.
        flags = await self.permissions()
        result: Row = {
            'scope': 'api_key',
            'authenticated': True,
            'tradeScope': self.capabilities.permission_scope,
            'productEligibilityVerified': False,
            'canTrade': None,
        }
        for name in (
            'active',
            'readOnly',
            'canRead',
            'canReadOrders',
            'canReadOpenOrders',
            'canReadFunds',
            'canTrade',
            'canWithdraw',
            'canTransfer',
            'canCancel',
        ):
            if name in flags:
                value = flags[name]
                result[name] = value if isinstance(value, bool) else None
        return result

    async def _private_read(self, req: m.Request) -> Row:
        require_terminal()
        if isinstance(req, (m.GetPermissions, m.GetFeeRates)):
            return await self._account_terms(req)
        self.authorize()
        if isinstance(req, s.GetBills):
            return await self.bills(req.asset.upper())
        if isinstance(req, m.GetOrderHistory):
            return await self.order_history(req.symbol, req.window())
        if isinstance(req, m.GetFillHistory):
            archive = await self.fill_history(req.symbol, req.window())
            if self.fill_warning:
                archive.update(fundingModeVerified=False, warning=self.fill_warning)
            return archive
        if isinstance(req, s.GetBalance):
            balances = await self.balance(req.asset)
            assets = [self.base_asset(i.get('asset')) for i in balances]
            if len(set(assets)) != len(assets) or (
                req.asset and any(i.upper() != req.asset.upper() for i in assets)
            ):
                raise ValueError('Wrong spot asset in balance response')
            return {'data': balances}
        return await self._order_read(req)

    async def _order_read(self, req: m.Request) -> Row:
        if isinstance(req, s.GetAlgoOrderHistory):
            return await self.algo_history(req)
        if isinstance(req, (s.GetOpenAlgoOrders, s.GetAlgoOrder)):
            return await algos.read(self, req)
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

    def amendment(self, req: s.AmendOrder, current: Row | None, /) -> Row:
        raise NotImplementedError

    async def amend(self, req: s.AmendOrder, payload: Row, /) -> Ack:
        raise NotImplementedError

    def limit_terms(self, current: Row) -> tuple[str, bool]:
        """Confirm the native order is an editable limit. Return price and maker flag."""
        raise NotImplementedError

    async def active(self, symbol: str, oid: str) -> Row:
        lookup = m.GetOrder(symbol=symbol, order_id=oid)
        current = one(await self.orders(lookup))
        verify(current, lookup)
        if current.get('state') not in ('live', 'partially_filled'):
            raise ValueError('Expected an active cash order')
        return current

    async def check_change(self, spec: s.Instrument, req: s.AmendOrder) -> Row:
        current = await self.active(req.symbol, req.order_id)
        if current.get('quantityUnit') != 'base' or current.get('fillUnit') != 'base':
            raise ValueError('Expected base units for a spot limit')
        px, post = self.limit_terms(current)
        original = text(current.get('sz'))
        filled = number(current.get('accFillSz'))
        side = current.get('side')
        if side not in ('buy', 'sell') or filled >= positive(original):
            raise ValueError('Inconsistent active spot order')
        total = req.quantity or original
        if positive(total) <= filled:
            raise ValueError(
                'New total must exceed executed size. Cancellation is a separate action.'
            )
        if self.capabilities.amend_reduction_only and positive(total) >= positive(original):
            raise ValueError('Amendment must reduce the order total')
        spec.validate_order(
            s.PlaceOrder(
                symbol=req.symbol,
                side='buy' if side == 'buy' else 'sell',
                price=req.price or px,
                quantity=total,
                order_type='limit',
                unit='base',
                post_only=post,
            )
        )
        return current

    async def preflight(self, req: SingleWrite, plan: Row) -> None:
        if not (req.submit or req.check or (isinstance(req, m.Precheck) and req.precheck)):
            return
        spec = await self.instrument(req.symbol)
        plan.update(base=spec.base, quote=spec.quote)
        if isinstance(req, s.PlaceOrder):
            spec.validate_order(req)
        elif isinstance(req, s.PlaceAlgoOrder):
            spec.validate_algo(req)
        elif isinstance(req, s.AmendOrder):
            spec.validate_amend(req)
        else:
            spec.require_order_rules()
        if isinstance(req, s.PlaceAlgoOrder) or (
            isinstance(req, s.PlaceOrder) and req.attached and req.order_type == 'market'
        ):
            last = text((await self.ticker(req.symbol)).get('lastPrice'))
            req.check_triggers(last)
            plan['referenceLastPrice'] = last
        if not req.submit and not (isinstance(req, s.AmendOrder) and req.precheck):
            return
        self.authorize()
        if isinstance(req, s.CancelOrder):
            plan['current'] = await self.active(req.symbol, req.order_ids[0])
        elif isinstance(req, s.AmendOrder):
            plan['current'] = await self.check_change(spec, req)

    async def cancellation_ids(self, req: m.CancelAllOrders) -> tuple[list[str], bool]:
        limit = 50
        entries = await self.orders(s.GetOpenOrders(symbol=req.symbol, limit=limit))
        if len(entries) > limit or any(
            item.get('instId') != req.symbol
            or item.get('state') not in ('live', 'partially_filled', 'pending')
            for item in entries
        ):
            raise ValueError('Unexpected cash cancellation scope')
        ids = [self.validate_id(text(item.get('ordId'))) for item in entries]
        return ids, len(ids) == limit

    def cancellation(self, req: m.CancelAllOrders) -> CashCancel:
        self.authorize()
        return CashCancel(self, req)

    async def cancel_pair(self, req: m.CancelAllOrders, observed: set[str], /) -> str:
        raise NotImplementedError

    def cancel_payload(self, symbol: str, oid: str) -> Row:
        return {'symbol': symbol, 'orderId': oid}

    async def check_cancellations(self, req: s.CancelOrder) -> None:
        for index, oid in enumerate(req.order_ids):
            if index and self.batch_read_delay:
                await asyncio.sleep(self.batch_read_delay)
            await self.active(req.symbol, oid)

    async def prepare_batch(self, _req: s.Batch) -> None:
        self.authorize()

    async def submit_batch(
        self, req: s.Batch, legs: list[OrderRef], bodies: list[Row], /
    ) -> list[Ack]:
        raise NotImplementedError

    def replacement_client(self, payload: Row, current: Row | None, /) -> str | None:
        raise NotImplementedError

    async def replace(self, req: s.AmendOrder, payload: Row, client: str, /) -> Ack:
        raise NotImplementedError

    def plan_change(self, req: s.AmendOrder, plan: Row) -> tuple[Row, str | None]:
        current = row(plan['current']) if req.submit else None
        payload = self.amendment(req, current)
        plan.update(
            ordId=req.order_id,
            amendment=self.preview_order(payload),
            price=req.price,
            newTotal=req.quantity,
            quantityUnit='base',
            amendReplacesOrder=self.capabilities.amend_replaces_order,
            warning='A fill can race this edit. Verify the final order and cumulative fills.',
        )
        client = None
        if self.capabilities.amend_replaces_order:
            client = self.replacement_client(payload, current)
            if client is not None or req.submit:
                self.validate_client(text(client))
            plan.update(replacementClientId=client, warning=batch.REPLACEMENT)
        return payload, client

    def replacement_report(self, req: s.AmendOrder, ack: Ack, client: str | None) -> int:
        if ack.status != 'accepted' or not ack.order_id or ack.order_id == req.order_id:
            ack = Ack()
        prefix = f'vt --venue {self.name} --product spot trade get-order --symbol {shell_quote(req.symbol)} '
        lookup = prefix + (
            f'--order-id {ack.order_id}' if ack.order_id else f'--client-id {client}'
        )
        emit(
            instId=req.symbol,
            originalOrdId=req.order_id,
            ordId=ack.order_id,
            clOrdId=client,
            status=ack.status,
            code=ack.code,
            amendReplacesOrder=True,
            originalLookup=prefix + f'--order-id {req.order_id}',
            lookup=lookup,
            warning=batch.REPLACEMENT,
        )
        return receipt_exit(ack.status)

    def algo_kind(self, _req: s.PlaceAlgoOrder, /) -> str | None:
        return None

    async def algo_history(self, req: s.GetAlgoOrderHistory, /) -> Row:
        raise NotImplementedError

    async def algo_orders(self, req: s.AlgoQuery, /) -> list[Row]:
        raise NotImplementedError

    async def active_algo(self, req: s.CancelAlgoOrder) -> Row:
        lookup = s.GetAlgoOrder(symbol=req.symbol, algo_type=req.algo_type, algo_id=req.algo_id)
        return one(rows((await algos.read(self, lookup))['data']))

    async def cancel_algo(self, req: s.CancelAlgoOrder, current: Row, /) -> Ack:
        raise NotImplementedError

    def algo_payload(self, req: s.PlaceAlgoOrder, client: str, /) -> Row:
        raise NotImplementedError

    async def place_algo(self, req: s.PlaceAlgoOrder, payload: Row, client: str, /) -> Ack:
        raise NotImplementedError

    def prepare_order(self, req: s.PlaceOrder | s.PlaceAlgoOrder, client: str, plan: Row) -> Row:
        if isinstance(req, s.PlaceAlgoOrder):
            payload = self.algo_payload(req, client)
            plan.update(
                protection='standalone',
                warning='An independent cash exit can use existing assets. Check available funds and other orders.',
            )
        else:
            payload = self.payload(req, client)
            if req.display_quantity is not None:
                plan['displayQuantity'] = req.display_quantity
            plan['protection'] = (
                'bracket' if req.bracket else 'attached' if req.attached else 'none'
            )
        if req.bracket and len(req.bracket) == 3:
            plan['warning'] = (
                'A resting limit and stop limit are linked. Verify both members after fills and cancellations.'
            )
        elif req.bracket:
            plan['warning'] = (
                'The resting limit and stop are linked. A limit fill disables the stop. Stop repricing can leave the exit unfilled.'
            )
        plan.update(
            order=self.preview_order(payload),
            quantityUnit=req.unit,
            side=req.side,
            quantity=req.quantity,
            clOrdId=client,
        )
        if isinstance(req, s.PlaceAlgoOrder) and (kind := self.algo_kind(req)):
            plan['algoType'] = kind
            plan.pop('clOrdId')
            if self.capabilities.algo_client_lookup:
                plan['algoClOrdId'] = client
        return payload

    async def write(self, req: SingleWrite) -> int:
        client = req.client_id if isinstance(req, s.PlaceOrder) else None
        if client is None and isinstance(req, (s.PlaceOrder, s.PlaceAlgoOrder)):
            client = self.new_id()
        oid = req.order_ids[0] if isinstance(req, s.CancelOrder) else None
        plan: Row = {
            'scope': 'cash',
            'instId': req.symbol,
            'environment': 'live' if req.submit else 'public' if req.check else 'offline',
            'productChecked': req.submit or req.check,
        }
        if req.submit:
            require_terminal()
        await self.preflight(req, plan)
        if isinstance(req, (s.PlaceOrder, s.PlaceAlgoOrder)):
            payload = self.prepare_order(req, text(client), plan)
        elif isinstance(req, s.AmendOrder):
            oid = req.order_id
            payload, client = self.plan_change(req, plan)
        else:
            plan['ordId'] = oid
        emit(**plan, status='preview')
        if not req.submit:
            return 0
        try:
            require_terminal()
            if isinstance(req, s.PlaceOrder):
                ack = await self.place(req, payload, text(client))
            elif isinstance(req, s.PlaceAlgoOrder):
                ack = await self.place_algo(req, payload, text(client))
            elif isinstance(req, s.AmendOrder):
                ack = (
                    await self.replace(req, payload, client)
                    if client
                    else await self.amend(req, payload)
                )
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

    def group_lookups(self, symbol: str, members: tuple[str, ...]) -> list[str]:
        prefix = (
            f'vt --venue {self.name} --product spot trade get-order --symbol {shell_quote(symbol)}'
        )
        return [f'{prefix} --order-id {member}' for member in members]

    def group_fields(self, symbol: str, ack: Ack) -> Row:
        if not isinstance(ack, GroupAck):
            return {}
        return {
            'groupId': ack.group_id,
            'groupOrderIds': ack.member_ids,
            'groupLookups': self.group_lookups(symbol, ack.member_ids),
        }

    def report(self, req: SingleWrite, ack: Ack, oid: str | None, client: str | None) -> int:
        if isinstance(req, s.PlaceAlgoOrder) and (kind := self.algo_kind(req)):
            return algos.report(self, req.symbol, kind, ack, client=client)
        if isinstance(req, s.AmendOrder) and self.capabilities.amend_replaces_order:
            return self.replacement_report(req, ack, client)
        if isinstance(req, s.AmendOrder) and ack.status == 'accepted' and ack.order_id != oid:
            ack = Ack()
        oid = ack.order_id or oid
        lookup = f'vt --venue {self.name} --product spot trade get-order --symbol {shell_quote(req.symbol)} '
        lookup += f'--order-id {oid}' if oid else f'--client-id {shell_quote(text(client))}'
        emit(
            instId=req.symbol,
            ordId=oid,
            clOrdId=client,
            status=ack.status,
            code=ack.code,
            **self.group_fields(req.symbol, ack),
            **({'amendId': ack.amend_id} if ack.amend_id else {}),
            lookup=lookup,
            warning='Verify fills, balances and any requested exits separately. Never automatically retry an uncertain order.',
            **(
                {'protectionVerified': False}
                if isinstance(req, s.PlaceAlgoOrder)
                or (isinstance(req, s.PlaceOrder) and req.attached)
                else {}
            ),
        )
        return receipt_exit(ack.status)

    def _validate_request(self, request: m.Request) -> m.Request:
        if isinstance(request, m.PublicWatch):
            symbols = tuple(self.normalize(symbol) for symbol in request.symbols)
            request = request.model_copy(
                update={'symbol': symbols[0] if len(symbols) == 1 else symbols}
            )
        self.validate(request)
        self.capabilities.check(request)
        return request

    def _event(self, request: m.Request, data: Row) -> Row:
        event = super()._event(request, data)
        if isinstance(request, (m.Archive, s.GetBills)):
            event = export_history(event, request.export_dir)
        if isinstance(request, (s.PlaceOrder, s.PlaceAlgoOrder)):
            event['quantityUnit'] = request.unit
        if isinstance(request, s.PlaceBatchOrders):
            requested = [i.attached for i in request.rows()]
            if event.get('status') == 'preview':
                event['attachedByRow'] = requested
            elif any(requested):
                event['protectionVerified'] = False
        return event

    async def _precheck(self, _request: s.PlaceOrder, /) -> Row:
        raise UnsupportedError('order_precheck')

    async def _amend_precheck(self, _request: s.AmendOrder, _current: Row, /) -> Row:
        raise UnsupportedError('amend_precheck')

    async def _dispatch(self, request: m.Request) -> int:
        if isinstance(request, strategies.StrategyRequest):
            return await strategies.execute(self, request)
        if isinstance(request, (s.PlaceOrder, s.AmendOrder)) and request.precheck:
            require_terminal()
            plan: Row = {'scope': 'cash', 'instId': request.symbol}
            await self.preflight(request, plan)
            if isinstance(request, s.AmendOrder):
                result = await self._amend_precheck(request, row(plan.pop('current')))
            else:
                if request.attached:
                    plan['protectionVerified'] = False
                result = await self._precheck(request)
            emit(
                status='prechecked',
                submitted=False,
                precheckKind=self.capabilities.precheck_kind(type(request)),
                **plan,
                **result,
            )
        elif isinstance(request, m.CancelAllOrders):
            return await cancel_all(self, request)
        elif isinstance(request, s.CancelAlgoOrder):
            return await algos.cancel(self, request)
        elif isinstance(request, (s.PlaceBatchOrders, s.AmendBatchOrders)) or (
            isinstance(request, s.CancelOrder) and len(request.order_ids) > 1
        ):
            return await batch.run(self, request)
        elif isinstance(request, (s.PlaceOrder, s.PlaceAlgoOrder, s.CancelOrder, s.AmendOrder)):
            return await self.write(request)
        else:
            emit(**await self.read(request))
        return 0


def verify(item: Row, req: m.GetOrder) -> None:
    if (
        item.get('instId') != req.symbol
        or not item.get('ordId')
        or (req.order_id is not None and item.get('ordId') != req.order_id)
        or (req.client_id is not None and item.get('clOrdId') != req.client_id)
    ):
        raise ValueError('Mismatched cash order reference')
