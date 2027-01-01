"""COIN-M contracts. Keep dapi symbols, face values, collateral and identifiers intact."""

import re
import time
from functools import partial
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.rest import decimal_string, one, recent_limit, text
from votli.core.values import Row, number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import (
    fields,
    history,
    intent,
    market,
    preflight,
    read,
    receipt,
    request,
)
from votli.exchanges.binance.adapter import Binance
from votli.exchanges.binance.brackets import brackets
from votli.exchanges.binance.cancel import CoinCancel
from votli.exchanges.binance.fees import fees
from votli.exchanges.binance.ratios import CoinInstrument, long_short
from votli.exchanges.binance.settings import CoinSettings
from votli.exchanges.binance.trailing import NativeTrailing
from votli.exchanges.binance.trigger import NativeTrigger
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Contract
from votli.products.derivatives.contracts import native_contract
from votli.products.derivatives.orders import Leg, Orders, amount
from votli.products.derivatives.positions import net_size
from votli.products.market.candles import arrays, base_turnover
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.expiry import active, expiry
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.market.windows import inclusive
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from decimal import Decimal

    from votli.exchanges.binance.client import BinanceAuth


def normalize(symbol: str) -> str:
    if not re.fullmatch('[A-Z0-9]{1,24}USD_PERP', symbol):
        raise ValueError('Expected a native Binance COIN-M perpetual')
    return symbol


def normalize_future(symbol: str) -> str:
    return market.delivery_symbol(symbol, inverse=True)


def parse(item: Row, *, dated: bool = False) -> dm.Instrument:
    symbol = (normalize_future if dated else normalize)(text(item.get('symbol')))
    deadline = expiry(item.get('deliveryDate'), symbol[-6:]) if dated else None
    pair = symbol.partition('_')[0]
    base = pair[:-3]
    if (
        item.get('pair') != pair
        or item.get('baseAsset') != base
        or item.get('marginAsset') != base
        or item.get('quoteAsset') != 'USD'
        or item.get('contractType') not in (market.QUARTERLY if dated else ('PERPETUAL',))
        or item.get('contractStatus') != 'TRADING'
        or not fields.milliseconds(item.get('onboardDate'))
        <= time.time_ns() // 1_000_000
        < fields.milliseconds(item.get('deliveryDate'))
    ):
        raise ValueError('Wrong or unavailable COIN-M contract')
    filters = api.rows(item.get('filters'))

    def rules(key: str) -> Row:
        return one([i for i in filters if i.get('filterType') == key])

    lot = rules('LOT_SIZE')
    size = rules('MARKET_LOT_SIZE')
    return CoinInstrument(
        contract_type=text(item.get('contractType')),
        venue='binance',
        product='coin_futures' if dated else 'coin_perpetual',
        expires_at=deadline,
        trading_status='TRADING' if dated else None,
        symbol=symbol,
        base=base,
        quote='USD',
        settle=base,
        quantity_unit=m.QuantityUnit.CONTRACT,
        contract_size=positive(decimal_string(item.get('contractSize'))),
        inverse=True,
        contract_value_currency='USD',
        price_tick=positive(rules('PRICE_FILTER').get('tickSize')),
        minimum=positive(lot.get('minQty')),
        step=positive(lot.get('stepSize')),
        limit_max=positive(lot.get('maxQty')),
        market_step=positive(size.get('stepSize')),
        market_min=positive(size.get('minQty')),
        market_max=positive(size.get('maxQty')),
    )


async def instruments() -> list[Row]:
    return api.rows(api.row(await api.get(api.CM_INFO)).get('symbols'))


async def info(symbol: str) -> Row:
    return one([i for i in await instruments() if i.get('symbol') == symbol])


async def instrument(symbol: str, *, dated: bool = False) -> dm.Instrument:
    return parse(await info(symbol), dated=dated)


async def quote(endpoint: api.Endpoint, symbol: str) -> Row:
    return one(api.rows(await api.get(endpoint, symbol=symbol), symbol))


async def ticker(symbol: str) -> Row:
    tick = await quote(api.CM_PRICE, symbol)
    mark = await quote(api.CM_MARK, symbol)
    return {
        'lastPrice': text(tick.get('price')),
        'markPrice': text(mark.get('markPrice')),
        'indexPrice': text(mark.get('indexPrice')),
        'timestamp': fields.milliseconds(tick.get('time')),
        'markTime': fields.milliseconds(mark.get('time')),
    }


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    item = await quote(api.CM_MARK, symbol)
    return item.get('indexPrice' if index else 'markPrice'), item.get('time')


async def candles(req: m.GetCandles) -> list[Row]:
    symbol, interval, limit = req.symbol, req.interval, req.limit
    return base_turnover(
        arrays(
            await api.get(
                api.CM_BARS,
                None,
                symbol=symbol,
                interval=market.INTERVALS[interval],
                limit=limit,
                **inclusive(req, 'start_time', 'end_time'),
            ),
            quote_at=7,
        )
    )


async def interest(symbol: str) -> Row:
    data = api.row(await api.get(api.CM_OPEN_INTEREST, symbol=symbol), symbol)
    return observation(symbol, data.get('symbol'), data.get('openInterest'), data.get('time'))


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    if isinstance(req, m.GetFundingRate):
        item = await quote(api.CM_MARK, symbol)
        return [
            entry(
                item.get('lastFundingRate'),
                item.get('nextFundingTime'),
                'lastFundingRate',
                kind='latest',
            )
        ]
    items = api.rows(
        await api.get(
            api.CM_FUNDING,
            None,
            symbol=symbol,
            limit=req.limit,
            **inclusive(req, 'start_time', 'end_time'),
        ),
        symbol,
    )
    return [entry(i.get('fundingRate'), i.get('fundingTime'), 'fundingRate') for i in items]


async def positions(auth: BinanceAuth, symbol: str) -> list[Row]:
    pair = symbol.partition('_')[0]
    items = api.rows(await api.get(api.CM_POSITIONS, auth, pair=pair))
    if any(text(i.get('symbol')).partition('_')[0] != pair for i in items):
        raise ValueError('COIN-M position pair mismatch')
    selected = [i for i in items if i['symbol'] == symbol]
    if any(i.get('marginAsset', pair[:-3]) != pair[:-3] for i in selected):
        raise ValueError('COIN-M settlement mismatch')
    return selected


async def detail(auth: BinanceAuth, symbol: str, oid: str | None, client: str | None = None) -> Row:
    keys = {'order_id': oid} if oid else {'orig_client_order_id': client}
    item = api.row(await api.get(api.CM_ORDER, auth, symbol=symbol, **keys), symbol)
    if (oid and str(item.get('orderId')) != oid) or (
        client and item.get('clientOrderId') != client
    ):
        raise ValueError('COIN-M order reference mismatch')
    return item


async def query(auth: BinanceAuth, req: dm.ReadRequest) -> Row:
    if isinstance(req, m.GetBalance):
        data = api.rows(await api.get(api.CM_BALANCE, auth))
        return {'data': [fields.balance(one([i for i in data if i.get('asset') == req.asset]))]}
    if isinstance(req, m.GetPositions):
        data = await positions(auth, req.symbol)
        return {
            'data': [
                fields.position(i, settle=req.symbol.split('USD_')[0])
                | {'marginType': i.get('marginType')}
                for i in data
            ]
        }
    if isinstance(req, (m.GetOrder, dm.GetAlgoOrder)):
        if isinstance(req, dm.GetAlgoOrder):
            item = await read.detail(
                auth,
                req.symbol,
                strategy=True,
                inverse=True,
                order_id=req.algo_id,
                client_id=req.algo_client_id,
            )
        else:
            item = await read.detail(
                auth, req.symbol, inverse=True, order_id=req.order_id, client_id=req.client_id
            )
        return {'data': [item]}
    if isinstance(req, m.GetFills):
        limit = recent_limit(req.limit, 1000)
        items = api.rows(
            await api.get(api.CM_FILLS, auth, symbol=req.symbol, limit=limit), req.symbol
        )
        return {
            'data': [fields.execution(i) for i in items],
            'possiblyTruncated': len(items) >= limit,
        }
    if isinstance(req, (m.GetOpenOrders, dm.GetOpenAlgoOrders)):
        limit = recent_limit(req.limit, 100)
        if isinstance(req, m.GetOpenOrders):
            items = api.rows(await api.get(api.CM_PENDING, auth, symbol=req.symbol), req.symbol)
            result: Row = {
                'data': [fields.order(i) for i in items[:limit]],
                'possiblyTruncated': len(items) > limit,
            }
            if req.ordinary_only:
                return result
        else:
            result = {}
        algos = api.rows(await api.get(api.CM_ALGOS, auth, symbol=req.symbol), req.symbol)
        result['algos' if isinstance(req, m.GetOpenOrders) else 'data'] = [
            fields.order(i, strategy=True) for i in algos[:limit]
        ]
        result['possiblyTruncated'] = bool(result.get('possiblyTruncated')) or len(algos) > limit
        return result
    raise UnsupportedError(req.operation)


async def permission(auth: BinanceAuth, one_way: bool) -> None:
    config = api.row(await api.get(api.CM_ACCOUNT, auth))
    mode = api.row(await api.get(api.CM_MODE, auth))
    if config.get('canTrade') is not True or mode.get('dualSidePosition') is not (not one_way):
        raise ValueError('Check COIN-M trading access and position mode')


async def position_for(auth: BinanceAuth, req: dm.Directional) -> Row:
    selected = 'BOTH' if req.one_way else req.position_side.upper()
    active = one(
        [i for i in await positions(auth, req.symbol) if i.get('positionSide') == selected]
    )
    if active.get('marginType') != req.margin_mode:
        raise ValueError('COIN-M margin type mismatch')
    amount = text(active.get('positionAmt'))
    if number(amount.removeprefix('-')) and amount.startswith('-') != (
        req.position_side == 'short'
    ):
        raise ValueError('Opposite position')
    return active


def validate_limit(data: Row, price: str, side: str, tif: str, mark: Decimal) -> None:
    types = data.get('orderTypes')
    policies = data.get('timeInForce')
    if (
        not isinstance(types, list)
        or 'LIMIT' not in types
        or not isinstance(policies, list)
        or tif not in policies
    ):
        raise ValueError('Unsupported COIN-M limit or execution policy')
    filters = api.rows(data.get('filters'))
    rule = one([i for i in filters if i.get('filterType') == 'PRICE_FILTER'])
    bands = [i for i in filters if i.get('filterType') == 'PERCENT_PRICE']
    if bands:
        band = one(bands)
        upper, lower = positive(band.get('multiplierUp')), positive(band.get('multiplierDown'))
        px = positive(price)
        if (
            not lower <= 1 <= upper
            or (side == 'buy' and px > mark * upper)
            or (side == 'sell' and px < mark * lower)
        ):
            raise ValueError('Price outside COIN-M mark price limits')
    market.grid(price, rule.get('minPrice'), rule.get('maxPrice'), rule.get('tickSize'))


class CoinOrders(Orders):
    venue = 'binance'
    product = 'coin_perpetual'
    instrument = staticmethod(instrument)
    ticker = staticmethod(ticker)
    auth: BinanceAuth
    params: Row
    endpoint: api.Endpoint

    def build(self, req: dm.PlaceOrder) -> Row:
        data: Row = {
            'symbol': self.symbol,
            'side': req.side.upper(),
            'type': req.order_type.upper(),
            'position_side': 'BOTH' if req.one_way else req.position_side.upper(),
            'new_client_order_id': self.items[0].client_id,
            'quantity': req.quantity,
        }
        if req.price:
            data.update(price=req.price, time_in_force='GTX' if req.post_only else req.tif.upper())
        if req.one_way and req.action == 'close':
            data['reduce_only'] = 'true'
        return data

    async def check(self) -> Row:
        data = await info(self.symbol)
        spec = type(self).parse_rules(data)
        tick = await type(self).ticker(self.symbol)
        terms = self.check_terms(spec, tick)
        self.checked = spec
        self.mark = positive(tick['markPrice'])
        if isinstance(self.req, dm.PlaceOrder):
            self.params = self.build(self.req)
            self.check_rules(self.req, data)
        return terms

    async def prepare(self) -> None:
        self.auth = api.credentials()
        req = self.req
        await permission(self.auth, req.one_way)
        if isinstance(req, dm.CancelOrder):
            oid = req.order_ids[0]
            item = await detail(self.auth, self.symbol, oid)
            if item.get('status') not in ('NEW', 'PARTIALLY_FILLED') or item.get(
                'positionSide'
            ) not in (('BOTH',) if req.one_way else ('LONG', 'SHORT')):
                raise ValueError('Expected one active COIN-M order in the requested mode')
            self.endpoint = api.CM_CANCEL
            self.params = {'symbol': self.symbol, 'order_id': oid}
            return
        if not isinstance(req, dm.PlaceOrder):
            raise UnsupportedError(req.operation)
        self.endpoint = api.CM_PLACE
        active = await position_for(self.auth, req)
        qty = number(text(active.get('positionAmt')).removeprefix('-'))
        if req.action == 'close' and positive(req.quantity) > qty:
            raise ValueError('Insufficient position')
        data = await info(self.symbol)
        if type(self).parse_rules(data) != self.checked:
            raise ValueError('COIN-M instrument changed')
        self.check_rules(req, data)

    checked: dm.Instrument
    mark: Decimal

    def check_rules(self, req: dm.PlaceOrder, data: Row) -> None:
        order_types = data.get('orderTypes')
        if not isinstance(order_types, list) or self.params['type'] not in order_types:
            raise ValueError('Unsupported COIN-M order type')
        if req.price:
            validate_limit(
                data, str(req.price), req.side, text(self.params['time_in_force']), self.mark
            )

    @classmethod
    def parse_rules(cls, item: Row) -> dm.Instrument:
        return parse(item, dated=cls.product == 'coin_futures')

    async def send(self) -> list[Ack]:
        res = await api.request(self.endpoint, self.auth, **self.params)
        raw = api.row(res.data)
        if receipt.rejected(raw, res.status):
            return [Ack('rejected', code=str(raw['code']))]
        if res.status != 200 or raw.get('symbol') != self.symbol:
            return []
        oid = fields.identifier(raw.get('orderId'))
        if self.endpoint == api.CM_CANCEL:
            if oid != self.items[0].order_id or raw.get('status') != 'CANCELED':
                return []
        elif raw.get('clientOrderId') != self.items[0].client_id or any(
            raw.get(k) != self.params[v]
            for k, v in [('positionSide', 'position_side'), ('side', 'side'), ('type', 'type')]
        ):
            return []
        return [Ack('accepted', oid)]


class Management(
    Orders[
        dm.PlaceBatchOrders
        | dm.AmendOrder
        | dm.AmendBatchOrders
        | dm.CancelOrder
        | dm.CancelAlgoOrder
    ]
):
    venue = 'binance'
    product = 'coin_perpetual'
    changes: list[Row]
    endpoint: api.Endpoint
    params: Row
    auth: BinanceAuth
    checked: dm.Instrument

    async def check(self) -> Row:
        data = await info(self.symbol)
        self.checked = parse(data, dated=self.product == 'coin_futures')
        tick = await ticker(self.symbol)
        if isinstance(self.req, dm.PlaceBatchOrders):
            self.changes = [
                entry | {'clOrdId': leg.client_id}
                for entry, leg in zip(intent.entry(self.req), self.items, strict=True)
            ]
            for item in self.changes:
                item.pop('selfTradePreventionMode', None)
                check_price(item, data, positive(tick['markPrice']))
        elif isinstance(self.req, dm.AmendBatchOrders):
            self.changes = [intent.amendment(change) for change in self.req.changes()]
        else:
            self.changes = intent.targets(self.req)
        return self.check_terms(self.checked, tick)

    async def prepare(self) -> None:
        start = time.monotonic()
        req = self.req
        self.auth = api.credentials()
        await permission(self.auth, req.one_way)
        if isinstance(req, dm.PlaceBatchOrders):
            await position_for(self.auth, req)
            self.endpoint = api.CM_BATCH
            _, self.params = request.build('batch', self.changes)
        else:
            action = (
                'amend' if isinstance(req, (dm.AmendOrder, dm.AmendBatchOrders)) else req.action
            )
            self.changes = await preflight.changing(
                self.auth, self.symbol, action, self.changes, net=req.one_way, inverse=True
            )
            if isinstance(req, dm.CancelAlgoOrder):
                self.endpoint = api.CM_CANCEL_ALGO
                _, self.params = request.single('cancel-algo', self.changes[0])
                return
            if isinstance(req, dm.CancelOrder):
                self.endpoint = api.CM_CANCEL_BATCH
                _, self.params = request.build('cancel', self.changes)
                return
            if req.one_way:
                current = one(await positions(self.auth, self.symbol))
                if current.get('positionSide') != 'BOTH':
                    raise ValueError('Inconsistent COIN-M mode')
                for change in self.changes:
                    net_size(
                        current.get('positionAmt'), 'long' if change['side'] == 'buy' else 'short'
                    )
            if isinstance(req, dm.AmendOrder):
                self.endpoint = api.CM_AMEND
                _, self.params = request.single('amend', self.changes[0])
            else:
                self.endpoint = api.CM_AMEND_BATCH
                self.params = {
                    'batch_orders': [
                        {
                            'orderId': int(str(i['ordId'])),
                            'symbol': self.symbol,
                            'price': i['newPx'],
                            'quantity': i['newSz'],
                            'side': str(i['side']).upper(),
                        }
                        for i in self.changes
                    ]
                }
        data = await info(self.symbol)
        if parse(data, dated=self.product == 'coin_futures') != self.checked:
            raise ValueError('COIN-M rules changed')
        mark = positive((await quote(api.CM_MARK, self.symbol))['markPrice'])
        for item in self.changes:
            check_price(item, data, mark)
        if time.monotonic() - start > 10:
            raise ValueError('Stale COIN-M preflight')

    async def send(self) -> list[Ack]:
        reply = await api.request(self.endpoint, self.auth, **self.params)
        action = 'amend' if isinstance(self.req, dm.AmendBatchOrders) else self.req.action
        results, _ = receipt.classify(action, self.changes, reply)
        return [
            Ack(
                str(r['status']),
                str(r['ordId']) if 'ordId' in r else None,
                str(r['code']) if 'code' in r else None,
            )
            for r in results
        ]


def check_price(change: Row, data: Row, mark: Decimal) -> None:
    px = text(change.get('newPx', change.get('px')))
    qty = text(change.get('newSz', change.get('sz')))
    filters = api.rows(data.get('filters'))
    lot = one([row for row in filters if row.get('filterType') == 'LOT_SIZE'])
    market.grid(qty, lot.get('minQty'), lot.get('maxQty'), lot.get('stepSize'))
    validate_limit(data, px, text(change['side']), text(change.get('timeInForce', 'GTC')), mark)


async def conditional_terms(
    req: dm.PlaceTriggerOrder | dm.PlaceTrailingStop,
    product: str,
    kind: str,
    previous: dm.Instrument | None,
) -> tuple[dm.Instrument, Row]:
    data = await info(req.symbol)
    spec = parse(data, dated=product == 'coin_futures')
    if previous is not None and spec != previous:
        raise ValueError('COIN-M conditional terms changed')
    types = data.get('orderTypes')
    if not isinstance(types, list) or kind not in types:
        raise UnsupportedError(
            'Unsupported COIN-M conditional type', capability='trigger_order_type'
        )
    tick = await ticker(req.symbol)
    limit = req.price if isinstance(req, dm.PlaceTriggerOrder) else None
    leg = Leg(quantity=amount(req.quantity), price=str(limit) if limit else None)
    leg.check_size(
        spec,
        market=not limit,
        close=not isinstance(req, dm.PlaceTriggerOrder) or req.action != 'open',
        reference=positive(tick['lastPrice']),
    )
    price = one(
        [
            entry
            for entry in api.rows(data.get('filters'))
            if entry.get('filterType') == 'PRICE_FILTER'
        ]
    )
    trigger = req.trigger_price if isinstance(req, dm.PlaceTriggerOrder) else req.activation_price
    if trigger is not None:
        market.grid(trigger, price.get('minPrice'), price.get('maxPrice'), price.get('tickSize'))
    if isinstance(req, dm.PlaceTriggerOrder) and limit is not None:
        validate_limit(data, str(limit), req.side, 'GTC', positive(tick['markPrice']))
    if spec.expires_at is not None:
        active(spec.expires_at)
    return spec, tick


async def prepare_conditional(
    req: dm.PlaceTriggerOrder | dm.PlaceTrailingStop, item: Row
) -> BinanceAuth:
    auth = api.credentials()
    await permission(auth, req.one_way)
    selected = req if isinstance(req, dm.PlaceTriggerOrder) else req.close()
    pos = await position_for(auth, selected)
    if selected.action == 'close':
        available = positive(text(pos.get('positionAmt')).removeprefix('-'))
        pending = await read.pending(auth, req.symbol, inverse=True)
        strategies = await read.pending(auth, req.symbol, inverse=True, strategy=True)
        available = preflight.after_reservations(
            available, pending + strategies, item, net=req.one_way
        )
        fresh = await position_for(auth, selected)
        if fresh.get('positionAmt') != pos.get('positionAmt') or positive(req.quantity) > available:
            raise ValueError('COIN-M position changed or insufficient capacity')
    return auth


class CoinTrigger(NativeTrigger):
    endpoint = api.CM_PROTECT
    checked: dm.Instrument | None = None

    async def check(self) -> str:
        self.checked, tick = await conditional_terms(
            self.req, self.exchange.product, self.kind, self.checked
        )
        self.expires_at = self.checked.expires_at
        return self.check_direction(tick['markPrice' if self.mark else 'lastPrice'])

    async def prepare(self) -> None:
        self.auth = await prepare_conditional(self.req, self.item)


class CoinTrail(NativeTrailing):
    endpoint = api.CM_PROTECT
    checked: dm.Instrument | None = None

    async def check(self) -> str:
        self.checked, tick = await conditional_terms(
            self.req, self.exchange.product, 'TRAILING_STOP_MARKET', self.checked
        )
        self.expires_at = self.checked.expires_at
        return self.validate_prices(
            self.checked.price_tick,
            tick['markPrice' if self.req.trigger_type == 'mark' else 'lastPrice'],
            direction=True,
        )

    async def prepare(self) -> None:
        self.auth = await prepare_conditional(self.req, self.item)


INVERSE_SOURCE = Binance.capabilities.model_copy(update={'batch_stp_modes': ()})
INVERSE_MANAGEMENT = (
    dm.GetPositionMode,
    dm.GetLongShortRatio,
    dm.GetLeverageBrackets,
    dm.AmendBatchOrders,
    dm.PlaceBatchOrders,
    dm.AmendOrder,
    m.CancelAllOrders,
    m.GetBills,
    m.GetFillHistory,
    m.GetOrderHistory,
    dm.GetAlgoOrderHistory,
    dm.GetAlgoOrder,
    dm.PlaceTriggerOrder,
    dm.PlaceTrailingStop,
    dm.CancelAlgoOrder,
    dm.PlaceAlgoOrder,
)


class BinanceInverse(Contract):
    settings = CoinSettings
    orders = CoinOrders
    trigger = CoinTrigger
    trailing = CoinTrail
    management = Management
    amend_batch = management
    cancellation = CoinCancel
    name = 'binance'
    network_scope = api.COIN_NETWORK
    validate_client_id = staticmethod(fields.client_id)
    _fees = staticmethod(fees)
    _brackets = staticmethod(brackets)
    _long_short = staticmethod(long_short)
    product = 'coin_perpetual'
    capabilities = native_contract(
        INVERSE_SOURCE,
        candle_window_days=200,
        inverse=True,
        multi_cancel=True,
        extra=INVERSE_MANAGEMENT,
    )

    @classmethod
    async def _instrument(cls, symbol: str) -> dm.Instrument:
        return cls._parse_instrument(await info(symbol))

    @classmethod
    def _parse_instrument(cls, item: Row) -> dm.Instrument:
        dated = cls.product == 'coin_futures'
        if (item.get('contractType') in market.QUARTERLY) != dated:
            raise CatalogExclusionError('product', 'Different COIN-M contract family')
        return parse(item, dated=dated)

    _instruments = staticmethod(instruments)
    _reference = staticmethod(reference)
    _candles = staticmethod(candles)
    _funding = staticmethod(funding)
    _interest = staticmethod(interest)
    _book = staticmethod(partial(market.book, coin=True))
    _trades = staticmethod(partial(market.trades, coin=True))

    @classmethod
    def normalize_symbol(cls, symbol: str) -> str:
        return normalize(symbol)

    @staticmethod
    async def _permissions() -> int:
        auth = api.credentials()
        data = api.row(await api.get(api.CM_ACCOUNT, auth))
        mode = api.row(await api.get(api.CM_MODE, auth))
        emit(
            venue='binance',
            authenticated=True,
            canTrade=fields.flag(data.get('canTrade')),
            posMode='long_short_mode' if fields.flag(mode.get('dualSidePosition')) else 'net_mode',
        )
        return 0

    @classmethod
    async def _read(cls, args: dm.ReadRequest) -> int:
        if isinstance(args, m.Archive):
            settle = args.symbol.partition('_')[0][:-3]
            result = await history.fetch(
                api.credentials(), args, product=cls.product, settle=settle
            )
            emit(
                venue=cls.name,
                **({'action': args.action, 'instId': args.symbol, 'settle': settle} | result),
            )
            return 0
        if isinstance(args, m.GetTicker):
            await cls._instrument(args.symbol)
            result = {'data': [await ticker(args.symbol)]}
        else:
            result = await query(api.credentials(), args)
        emit(venue='binance', action=args.operation, instId=getattr(args, 'symbol', None), **result)
        return 0

    @classmethod
    async def _write(cls, args: dm.WriteRequest) -> int:
        if isinstance(args, dm.PlaceAlgoOrder):
            return await CoinTrigger.protection(args).run(cls)
        if isinstance(args, (dm.AmendOrder, dm.PlaceBatchOrders, dm.CancelAlgoOrder)) or (
            isinstance(args, dm.CancelOrder) and len(args.order_ids) > 1
        ):
            return await cls.management(args).run()
        return await cls.orders(args).run()


class DeliveryOrders(CoinOrders):
    product = 'coin_futures'
    instrument = staticmethod(partial(instrument, dated=True))


class DeliveryManagement(Management):
    product = 'coin_futures'


class BinanceCoinFutures(BinanceInverse):
    orders = DeliveryOrders
    management = DeliveryManagement
    amend_batch = management
    product = 'coin_futures'
    capabilities = native_contract(
        INVERSE_SOURCE,
        candle_window_days=200,
        inverse=True,
        funding=False,
        extra=INVERSE_MANAGEMENT,
        multi_cancel=True,
    )
    normalize_symbol = staticmethod(normalize_future)
