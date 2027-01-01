"""HTX classic swaps use contract accounts. Coin delivery contracts share a base account."""

import re
from asyncio import sleep
from decimal import Decimal

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.rest import decimal_string, fields, one, recent_limit, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.htx import coin_algo, coin_batch, coin_history, market
from votli.exchanges.htx.adapter import HTX
from votli.exchanges.htx.client import DELIVERY, SWAP, Client, envelope, family, public
from votli.exchanges.htx.trade import HTXOrders
from votli.products.derivatives import models as dm
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.contracts import native_contract
from votli.products.derivatives.orders import Leg, Orders
from votli.products.derivatives.trailing import Trailing
from votli.products.derivatives.trigger import CheckedTrigger
from votli.products.fees import rates, schedule
from votli.products.market.expiry import calendar
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.receipts import Ack


ORDER = 'contract_code order_id order_id_str client_order_id direction offset volume price lever_rate status order_price_type trade_volume trade_avg_price created_at tp_trigger_price sl_trigger_price trigger_price order_price'
POSITION = 'contract_code direction volume available frozen cost_open cost_hold profit_unreal lever_rate position_margin last_price'
FILL = 'order_id_str trade_volume trade_price trade_turnover fee_asset trade_fee contract_code direction offset create_date role match_id'


def normalize(symbol: str) -> str:
    if not re.fullmatch(r'[A-Z0-9]{1,24}-USD', symbol):
        raise ValueError('Expected an HTX coin swap')
    return symbol


def delivery_symbol(symbol: str) -> str:
    if not re.fullmatch('[A-Z0-9]{1,24}[0-9]{6}', symbol):
        raise ValueError('Expected an HTX coin delivery contract')
    calendar(symbol[-6:])
    return symbol


def account_key(symbol: str) -> dict[str, str]:
    if family(symbol) == DELIVERY:
        return {'symbol': delivery_symbol(symbol)[:-6]}
    return {'contract_code': symbol}


def parse(item: Row, *, dated: bool = False) -> dm.Instrument:
    name = (delivery_symbol if dated else normalize)(text(item.get('contract_code')))
    base = text(item.get('symbol'))
    if item.get('contract_status') != 1 or (
        name[:-6] != base if dated else name != base + '-USD' or item.get('delivery_time') != ''
    ):
        raise ValueError('Unavailable HTX coin contract')
    return dm.Instrument(
        venue='htx',
        product='coin_futures' if dated else 'coin_perpetual',
        trading_status='1' if dated else None,
        expires_at=market.delivery_terms(item, name) if dated else None,
        symbol=name,
        base=base,
        quote='USD',
        settle=base,
        inverse=True,
        contract_value_currency='USD',
        contract_size=positive(decimal_string(item.get('contract_size'))),
        quantity_unit=m.QuantityUnit.CONTRACT,
        price_tick=positive(decimal_string(item.get('price_tick'))),
        minimum=Decimal(1),
        step=Decimal(1),
        limit_max=None,
        market_step=None,
        market_max=None,
        market_min=None,
    )


def scoped(items: object, symbol: str) -> list[Row]:
    data = rows(items)
    if any(i.get('contract_code') != symbol for i in data):
        raise ValueError('Unexpected HTX coin swap')
    return data


def account(items: object, symbol: str) -> Row:
    item = one(rows(items))
    if any(item.get(k) != v for k, v in account_key(symbol).items()):
        raise ValueError('Unexpected HTX account')
    return item


def select(items: object, symbol: str) -> list[Row]:
    if family(symbol) == SWAP:
        return scoped(items, symbol)
    records = rows(items)
    if any(
        i.get('symbol') != symbol[:-6]
        or delivery_symbol(text(i.get('contract_code')))[:-6] != symbol[:-6]
        for i in records
    ):
        raise ValueError('Unexpected HTX delivery family')
    return [i for i in records if i['contract_code'] == symbol]


async def instrument(symbol: str) -> dm.Instrument:
    raw = await public(family(symbol) + 'contract_info', contract_code=symbol)
    return parse(one(scoped(raw.get('data'), symbol)), dated=family(symbol) == DELIVERY)


async def instruments() -> list[Row]:
    return rows((await public(SWAP + 'contract_info')).get('data'))


async def interest(symbol: str) -> Row:
    raw = await public(family(symbol) + 'open_interest', contract_code=symbol)
    data = one(scoped(raw.get('data'), symbol))
    return observation(
        symbol,
        data.get('contract_code'),
        data.get('volume'),
        raw.get('ts'),
        baseAmount=data.get('amount'),
    )


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    limit = req.limit if isinstance(req, m.GetFundingRateHistory) else None
    if limit is None:
        latest = row((await public(SWAP + 'funding_rate', contract_code=symbol)).get('data'))
        data = scoped([latest], symbol)
    else:
        page = row(
            (
                await public(
                    SWAP + 'historical_funding_rate', contract_code=symbol, page_size=limit
                )
            ).get('data')
        )
        data = scoped(page.get('data'), symbol)
    return [
        entry(
            i.get('funding_rate'),
            i.get('funding_time'),
            'funding_rate',
            kind='latest' if limit is None else 'settled',
        )
        for i in data
    ]


async def signed(api: Client, method: str, symbol: str, **params: object) -> object:
    status, reply = await api.request(family(symbol) + method, {**account_key(symbol), **params})
    return envelope(status, reply, v5=False).get('data')


async def fees(symbol: str, *, spot: bool) -> Row:
    if spot:
        raise ValueError('Expected a contract')
    item = account(await signed(Client(), 'fee', symbol), symbol)
    return schedule(
        symbol,
        [
            rates(item.get(k + '_maker_fee'), item.get(k + '_taker_fee')) | {'effect': k}
            for k in ('open', 'close')
        ],
        scope='family' if family(symbol) == DELIVERY else 'instrument',
    )


async def detail(api: Client, symbol: str, oid: str | None, client: str | None = None) -> Row:
    key = 'order_id' if oid else 'client_order_id'
    value = oid or client
    item = one(scoped(await signed(api, 'order_info', symbol, **{key: value}), symbol))
    if str(item.get(key)) != value:
        raise ValueError('Unexpected HTX coin order ID')
    return item


async def query(api: Client, req: dm.ReadRequest, *, dated: bool = False) -> Row:
    if isinstance(req, m.GetBalance):
        if dated:
            raw = await api.request(DELIVERY + 'account_info', {'symbol': req.asset})
            balance = one(rows(envelope(*raw, v5=False).get('data')))
            if balance.get('symbol') != req.asset:
                raise ValueError('Unexpected HTX account')
        else:
            symbol = normalize(text(req.asset) + '-USD')
            balance = account(await signed(api, 'account_info', symbol), symbol)
        return {
            'data': [
                fields(
                    balance,
                    'contract_code symbol margin_balance margin_available margin_position margin_frozen lever_rate',
                )
            ]
        }
    if isinstance(req, m.GetPositions):
        return {
            'data': [
                fields(i, POSITION)
                for i in select(await signed(api, 'position_info', req.symbol), req.symbol)
            ]
        }
    if isinstance(req, m.GetOrder):
        return {'data': [fields(await detail(api, req.symbol, req.order_id, req.client_id), ORDER)]}
    if isinstance(req, m.GetFills):
        limit = recent_limit(req.limit, 50)
        raw = await api.request(
            '/api/v3/contract_matchresults' if dated else '/swap-api/v3/swap_matchresults',
            {
                'contract': req.symbol,
                'trade_type': 0,
                **({'symbol': req.symbol[:-6]} if dated else {}),
            },
        )
        items = scoped(envelope(*raw, v5=True).get('data'), req.symbol)
        return {
            'data': [fields(i, FILL) for i in items[:limit]],
            'possiblyTruncated': len(items) >= limit,
        }
    if isinstance(req, (m.GetOpenOrders, dm.GetOpenAlgoOrders)):
        limit = recent_limit(req.limit, 50)
        path = (
            'openorders'
            if isinstance(req, m.GetOpenOrders)
            else coin_algo.kind(req) + '_openorders'
        )
        extra = (
            {'contract_code': req.symbol} if dated and isinstance(req, dm.GetOpenAlgoOrders) else {}
        )
        page = row(await signed(api, path, req.symbol, page_size=limit, **extra))
        records = rows(page.get('orders'))
        items = select(records, req.symbol)
        if len(records) > limit:
            raise ValueError('Unexpected page')
        return {
            'scope': path,
            'data': [
                coin_algo.project(i, req.symbol, coin_algo.kind(req), closed=False)
                if isinstance(req, dm.GetOpenAlgoOrders)
                else fields(i, ORDER)
                for i in items
            ],
            'possiblyTruncated': len(records) == limit
            or number(decimal_string(page.get('total_page', 1))) > 1,
        }
    raise UnsupportedError(req.operation)


async def account_terms(
    api: Client, symbol: str, side: str, close_size: m.Amount | None = None
) -> int:
    item = account(await signed(api, 'account_position_info', symbol), symbol)
    leverage = positive(decimal_string(item.get('lever_rate')))
    if leverage % 1:
        raise ValueError('Invalid contract leverage')
    if close_size is not None:
        direction = 'buy' if side == 'long' else 'sell'
        pos = one(
            [i for i in select(item.get('positions'), symbol) if i.get('direction') == direction]
        )
        if number(decimal_string(pos.get('available'))) < positive(close_size):
            raise ValueError('Insufficient HTX contracts')
    return int(leverage)


def contracts(value: object) -> int:
    volume = positive(value)
    if volume % 1:
        raise ValueError('HTX coin volume is a whole number')
    return int(volume)


class CoinOrders(Orders):
    product = 'coin_perpetual'
    venue = 'htx'
    instrument = staticmethod(instrument)
    ticker = staticmethod(market.ticker)
    new_id = staticmethod(HTXOrders.new_id)
    api: Client
    path: str
    data: Row

    def placement(self, req: dm.PlaceOrder | dm.PlaceBatchOrders, leg: Leg) -> Row:
        volume = contracts(leg.quantity)
        kind = 'post_only' if req.post_only else 'limit' if req.tif == 'gtc' else req.tif
        data: Row = {
            'contract_code': self.symbol,
            'direction': req.side,
            'offset': 'open' if isinstance(req, dm.PlaceBatchOrders) else req.action,
            'client_order_id': int(text(leg.client_id)),
            'price': leg.price,
            'volume': volume,
            'order_price_type': kind,
        }
        if isinstance(req, dm.PlaceBatchOrders):
            return data
        for name, level, price in (('tp', req.tp, req.tp_limit), ('sl', req.sl, req.sl_limit)):
            if level:
                data.update(
                    {
                        name + '_trigger_price': level,
                        name + '_order_price': price,
                        name + '_order_price_type': 'limit',
                        'price_protect': False,
                    }
                )
        return data

    def preview(self, terms: Row) -> Row:
        plan = super().preview(terms)
        if isinstance(self.req, dm.PlaceOrder):
            plan.update(
                nativeOrder=self.placement(self.req, self.items[0]),
                leverageSource='current_contract_account',
                orderCeilingChecked=False,
            )
        if isinstance(self.req, dm.PlaceBatchOrders):
            plan.update(
                nativeOrders=[self.placement(self.req, leg) for leg in self.items],
                leverageSource='current_contract_account',
                orderCeilingChecked=False,
            )
        return plan

    async def prepare(self) -> None:
        req = self.req
        self.api = Client()
        if isinstance(req, dm.CancelOrder):
            ids = ','.join(req.order_ids)
            items = scoped(
                await signed(self.api, 'order_info', self.symbol, order_id=ids), self.symbol
            )
            if (
                len(items) != len(req.order_ids)
                or {coin_batch.strict_id(i) for i in items} != set(req.order_ids)
                or any(i.get('status') not in (3, 4) for i in items)
            ):
                raise ValueError('Expected active HTX orders')
            self.path = family(self.symbol) + 'cancel'
            self.data = {**account_key(self.symbol), 'order_id': ids}
            return
        if not isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders)):
            raise UnsupportedError(req.operation)
        leverage = await account_terms(
            self.api,
            self.symbol,
            req.position_side,
            req.quantity if isinstance(req, dm.PlaceOrder) and req.action == 'close' else None,
        )
        if isinstance(req, dm.PlaceBatchOrders):
            self.path = family(self.symbol) + 'batchorder'
            self.data = {
                'orders_data': [
                    self.placement(req, leg) | {'lever_rate': leverage} for leg in self.items
                ]
            }
        else:
            self.path = family(self.symbol) + 'order'
            self.data = self.placement(req, self.items[0]) | {'lever_rate': leverage}
        emit(venue=self.venue, action=req.operation, change=self.data, instId=self.symbol)

    async def send(self) -> list[Ack]:
        status, raw = await self.api.request(self.path, self.data)
        if status != 200 or raw.get('status') != 'ok':
            return []
        data = row(raw.get('data'))
        if isinstance(self.req, dm.CancelOrder):
            receipts = coin_batch.cancellations(data)
            if not receipts.keys() <= set(self.req.order_ids):
                return []
            return [receipts.get(oid, Ack()) for oid in self.req.order_ids]
        if isinstance(self.req, dm.PlaceBatchOrders):
            return coin_batch.batch(data, self.items, self.symbol)
        oid = coin_batch.strict_id(data)
        if str(data.get('client_order_id', self.items[0].client_id)) != self.items[0].client_id:
            return []
        return [Ack('accepted', oid)]


class CoinStops(CoinOrders):
    client_lookup = False

    def __init__(self, req: dm.PlaceAlgoOrder | dm.CancelAlgoOrder):
        super().__init__(req)
        if isinstance(req, dm.CancelAlgoOrder):
            self.path = family(self.symbol) + coin_algo.kind(req) + '_cancel'
            self.data = {**account_key(self.symbol), 'order_id': req.algo_id}
            self.lookup_suffix = (
                ' --trigger' if req.trigger else ' --trailing' if req.trailing else ''
            )
        else:
            leg = self.items[0]
            # Classic does not take a client strategy ID.
            self.items = [Leg(quantity=leg.quantity, tp=leg.tp, sl=leg.sl)]
            self.path = family(self.symbol) + 'tpsl_order'
            self.name = 'tp' if req.tp else 'sl'
            self.data = {
                'contract_code': self.symbol,
                'volume': contracts(req.quantity),
                'direction': 'sell' if req.position_side == 'long' else 'buy',
                self.name + '_trigger_price': req.tp or req.sl,
                self.name + '_order_price': req.tp_limit or req.sl_limit,
                self.name + '_order_price_type': 'limit',
            }

    def preview(self, terms: Row) -> Row:
        plan = super().preview(terms)
        plan.update(nativeOrder=self.data, scope=self.path)
        return plan

    async def prepare(self) -> None:
        self.api = Client()
        if isinstance(self.req, dm.CancelAlgoOrder):
            item = await coin_algo.detail(self.api, self.req)
            if item['status'] != 2:
                raise ValueError('Expected a pending HTX strategy')
        elif isinstance(self.req, dm.PlaceAlgoOrder):
            await account_terms(self.api, self.symbol, self.req.position_side, self.req.quantity)
        else:
            raise UnsupportedError(self.req.operation)

    async def send(self) -> list[Ack]:
        status, raw = await self.api.request(self.path, self.data)
        if status != 200 or raw.get('status') != 'ok' or 'err_code' in raw:
            return []
        data = row(raw.get('data'))
        if isinstance(self.req, dm.CancelAlgoOrder):
            replies = coin_batch.cancellations(data)
            return [replies[self.req.algo_id]] if set(replies) == {self.req.algo_id} else []
        other = 'sl' if self.name == 'tp' else 'tp'
        if data.get(other + '_order') is not None:
            return []
        leg = row(data.get(self.name + '_order'))
        return [Ack('accepted', coin_batch.strict_id(leg))] if 'err_code' not in leg else []


async def submit_strategy(api: Client, path: str, body: Row) -> Ack:
    status, raw = await api.request(path, body)
    if status != 200 or raw.get('status') != 'ok' or 'err_code' in raw:
        return Ack()
    data = row(raw.get('data'))
    if data.get('contract_code', body['contract_code']) != body['contract_code']:
        return Ack()
    return Ack('accepted', coin_batch.strict_id(data))


class CoinTrigger(CheckedTrigger[CoinOrders]):
    lookup_suffix = ' --trigger'

    def __init__(self, req: dm.PlaceTriggerOrder):
        super().__init__(req)
        self.orders = CoinOrders(self.child)
        self.client_id = None
        self.payload = {
            'contract_code': self.symbol,
            'direction': req.side,
            'offset': req.action,
            'volume': contracts(req.quantity),
            'trigger_type': 'ge' if self.up else 'le',
            'trigger_price': self.trigger,
            'order_price_type': 'limit',
            'order_price': req.price,
        }

    async def prepare(self) -> None:
        self.api = Client()
        self.payload['lever_rate'] = await account_terms(
            self.api,
            self.symbol,
            self.req.position_side,
            self.req.quantity if self.req.action == 'close' else None,
        )

    async def send(self) -> Ack:
        return await submit_strategy(self.api, family(self.symbol) + 'trigger_order', self.payload)


class CoinTrail(Trailing):
    lookup_suffix = ' --trailing'

    def __init__(self, req: dm.PlaceTrailingStop):
        super().__init__(req)
        self.client_id = None
        pct = positive(req.callback_pct)
        if pct < Decimal('0.1'):
            raise ValueError('HTX Classic requires at least 0.1 percent')
        self.payload = {
            'contract_code': self.symbol,
            'direction': req.close().side,
            'offset': 'close',
            'volume': contracts(req.quantity),
            'order_price_type': req.price_match,
            'callback_rate': format(pct / 100, 'f'),
            'active_price': req.activation_price,
        }

    async def check(self) -> str:
        spec = await self.instrument()
        tick = await market.ticker(self.symbol)
        # Classic optimal-N orders use the contract lot size.
        Leg(quantity=str(self.req.quantity)).check_size(
            spec, market=False, close=True, reference=positive(tick['lastPrice'])
        )
        return self.validate_prices(spec.price_tick, tick['lastPrice'], direction=True)

    async def prepare(self) -> None:
        self.api = Client()
        await account_terms(self.api, self.symbol, self.req.position_side, self.req.quantity)

    async def send(self) -> Ack:
        return await submit_strategy(self.api, family(self.symbol) + 'track_order', self.payload)


class HTXInverse(HTX):
    trigger = CoinTrigger
    trailing = CoinTrail
    cancellation = coin_batch.SwapCancel
    product = 'coin_perpetual'
    capabilities = DerivativeCapabilities(
        long_short_samples=('top-accounts', 'top-positions'),
        long_short_periods=market.RATIO_PERIODS,
        long_short_limit=30,
        fill_history_window_days=7,
        order_history_window_days=7,
        order_history_retention_days=90,
        order_client_input=True,
        native_unit=m.QuantityUnit.CONTRACT,
        order_margin_modes=('native',),
        balance_asset_required=True,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetOpenInterest,
                dm.GetLongShortRatio,
                m.GetCandles,
                m.GetIndexPrice,
                m.GetMarkPrice,
                m.GetOrderBook,
                m.GetRecentTrades,
                m.GetFundingRate,
                m.GetFundingRateHistory,
                m.GetOrder,
                m.GetOpenOrders,
                dm.GetOpenAlgoOrders,
                dm.GetAlgoOrder,
                dm.CancelAlgoOrder,
                dm.PlaceAlgoOrder,
                dm.PlaceTriggerOrder,
                dm.PlaceTrailingStop,
                dm.GetAlgoOrderHistory,
                m.GetFills,
                m.GetFillHistory,
                m.GetBills,
                m.GetOrderHistory,
                m.GetPositions,
                m.GetBalance,
                m.GetFeeRates,
                m.GetPermissions,
                dm.PlaceOrder,
                dm.CancelOrder,
                m.CancelAllOrders,
                dm.PlaceBatchOrders,
            }
        ),
        position_modes=('hedge',),
        limit_order=True,
        reduce_only=True,
        hedge_reduce_only_via='trade-side',
        time_in_force=('gtc', 'ioc', 'fok'),
        post_only=True,
        attached_protection=True,
        attached_limit_protection=True,
        attached_limit_required=True,
        position_limit_required=True,
        position_trigger_types=('last',),
        cancel_limit=10,
        batch_limit=10,
        cancel_all_kinds=('ordinary', 'trigger', 'tp-sl'),
        position_limit_protection=True,
        trigger_filter=True,
        trigger_direction='explicit',
        trigger_price_types=('last',),
        trigger_order_types=('limit',),
        trigger_close_modes=('hedge',),
        trailing_scope='quantity',
        trailing_callbacks=('pct',),
        trailing_trigger_types=('native',),
        trailing_price_matches=('optimal_5', 'optimal_10', 'optimal_20'),
        trailing_activation_required=True,
        trailing_filter=True,
        candle_window=True,
        candle_page_days=HTX.capabilities.candle_page_days,
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=1000,
        book_limit=100,
        recent_trades_limit=100,
        funding_history_limit=50,
    )
    normalize_symbol = staticmethod(normalize)
    _instrument = staticmethod(instrument)

    @classmethod
    def _parse_instrument(cls, item: Row) -> dm.Instrument:
        return parse(item, dated=cls.product == 'coin_futures')

    @staticmethod
    async def _instruments() -> list[Row]:
        return await instruments()

    _fees = staticmethod(fees)
    _funding = staticmethod(funding)
    _interest = staticmethod(interest)

    @classmethod
    async def _read(cls, args: dm.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await instrument(args.symbol)
            result = {'data': [await market.ticker(args.symbol)]}
        elif isinstance(args, dm.GetAlgoOrderHistory):
            result = await coin_algo.archive(Client(), args)
        elif isinstance(args, dm.GetAlgoOrder):
            result = {
                'scope': coin_algo.kind(args),
                'data': [await coin_algo.detail(Client(), args)],
            }
        elif isinstance(args, (m.GetOrderHistory, m.GetFillHistory, m.GetBills)):
            result = await coin_history.fetch(Client(), args)
        else:
            result = await query(Client(), args, dated=cls.product == 'coin_futures')
        emit(venue='htx', action=args.operation, instId=getattr(args, 'symbol', None), **result)
        return 0

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        if isinstance(args, (dm.PlaceAlgoOrder, dm.CancelAlgoOrder)):
            return await CoinStops(args).run()
        return await CoinOrders(args).run()


class DeliveryOrders(CoinOrders):
    product = 'coin_futures'


class DeliveryStops(CoinStops):
    product = 'coin_futures'


class DeliveryCancel(coin_batch.SwapCancel):
    def __init__(self, req: m.CancelAllOrders):
        super().__init__(req)
        self.prefix = (
            DELIVERY + {'ordinary': '', 'tp-sl': 'tpsl_', 'trigger': 'trigger_'}[self.kind]
        )
        self.target = {'contract_code': self.symbol}
        if self.kind != 'tp-sl':
            self.target['symbol'] = delivery_symbol(self.symbol)[:-6]

    async def pending(self) -> tuple[list[str], bool]:
        if self.kind != 'ordinary':
            records = await coin_algo.scan(
                self.api, self.symbol, 'trigger' if self.kind == 'trigger' else 'tpsl'
            )
            if any(item.get('status') != 2 for item in records):
                raise ValueError('Expected pending HTX strategies')
            ids = [text(item['algoId']) for item in records]
        else:
            ids = await self.ordinary()
        self.observed = set(ids)
        return ids, False

    async def ordinary(self) -> list[str]:
        # This read is family-wide. Inspect all pages before deciding the requested series is empty.
        ids = []
        seen: set[str] = set()
        total = None
        for index in range(1, 101):
            if index > 1:
                await sleep(0.11)
            page = row(
                await signed(self.api, 'openorders', self.symbol, page_index=index, page_size=50)
            )
            count = page.get('total_size')
            records = rows(page.get('orders'))
            if (
                type(count) is not int
                or count < 0
                or (total is not None and count != total)
                or page.get('current_page') != index
                or len(records) != min(count - len(seen), 50)
            ):
                raise ValueError('HTX delivery list changed during pagination')
            total = count
            for item in records:
                oid = coin_batch.strict_id(item)
                if oid in seen or item.get('status') not in (3, 4):
                    raise ValueError('Unexpected HTX pending delivery order')
                seen.add(oid)
            ids.extend(coin_batch.strict_id(i) for i in select(records, self.symbol))
            if len(seen) == total:
                return ids
        raise ValueError('Excessive delivery order pages')


class HTXCoinFutures(HTXInverse):
    cancellation = DeliveryCancel
    product = 'coin_futures'
    normalize_symbol = staticmethod(delivery_symbol)
    capabilities = native_contract(
        HTXInverse.capabilities,
        inverse=True,
        funding=False,
        multi_cancel=True,
        extra=(
            dm.GetLongShortRatio,
            m.GetOrderHistory,
            dm.GetAlgoOrderHistory,
            dm.GetAlgoOrder,
            m.GetFillHistory,
            m.GetBills,
            dm.PlaceBatchOrders,
            dm.PlaceAlgoOrder,
            dm.CancelAlgoOrder,
            m.CancelAllOrders,
            dm.PlaceTriggerOrder,
            dm.PlaceTrailingStop,
        ),
    )

    @staticmethod
    async def _instruments() -> list[Row]:
        return rows((await public(DELIVERY + 'contract_info')).get('data'))

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        if isinstance(args, (dm.PlaceAlgoOrder, dm.CancelAlgoOrder)):
            return await DeliveryStops(args).run()
        return await DeliveryOrders(args).run()
