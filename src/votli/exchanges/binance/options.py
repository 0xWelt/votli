"""Binance Options eapi. Contract filters, premium and position direction are native."""

from typing import TYPE_CHECKING

from pydantic.alias_generators import to_camel

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.rest import decimal_string, fields, one, recent_limit, text
from votli.core.values import Row, number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import market, option_history, receipt
from votli.exchanges.binance.fields import client_id, flag, identifier
from votli.products.cancel import CancelAll
from votli.products.derivatives import models as dm
from votli.products.derivatives import options
from votli.products.fees import rates, schedule
from votli.products.market.book import snapshot
from votli.products.market.candles import arrays
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.interest import observation
from votli.products.market.prints import report, trade
from votli.products.market.windows import inclusive
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.exchanges.binance.client import BinanceAuth
    from votli.products.derivatives.orders import Leg


ORDER = 'symbol orderId clientOrderId status price quantity executedQty avgPrice side type timeInForce reduceOnly postOnly createTime updateTime'
POSITION = (
    'symbol side quantity entryPrice markPrice markValue unrealizedPNL strikePrice expiryDate'
)
FILL = 'symbol tradeId orderId price quantity side fee realizedProfit time optionSide quoteAsset'
DEPTHS = (10, 20, 50, 100, 500, 1000)


async def chain(_base: str) -> list[Row]:
    raw = api.row(await api.get(api.OPT_INFO))
    assets: dict[str, Row] = {}
    for item in api.rows(raw.get('optionContracts')):
        family = text(item.get('underlying'))
        if family in assets:
            raise ValueError('Duplicate Binance option family')
        assets[family] = item
    return [
        i | {'terms': assets.get(text(i.get('underlying')))}
        for i in api.rows(raw.get('optionSymbols'))
    ]


def parse(item: Row) -> dm.OptionInstrument:
    if item.get('status') != 'TRADING':
        raise CatalogExclusionError('unavailable', 'Inactive option series')
    code = options.series('binance', text(item.get('symbol')))
    underlying = api.row(item.get('terms'))
    short = underlying.get('nakedSell')
    if (
        item.get('underlying') != code.family
        or item.get('contractType') not in ('CRYPTO_OPTIONS', 'TRADFI_OPTIONS')
        or underlying.get('baseAsset') != code.base
        or underlying.get('underlying') != code.family
        or underlying.get('quoteAsset') != 'USDT'
        or underlying.get('settleAsset') != 'USDT'
        or item.get('quoteAsset') != 'USDT'
        or type(short) is not bool
    ):
        raise ValueError('Unexpected Binance option series')
    when = code.verify(
        item.get('expiryDate'),
        item.get('strikePrice'),
        {'CALL': 'call', 'PUT': 'put'}.get(text(item.get('side'))),
    )
    filters = api.rows(item.get('filters'))
    prices = one([i for i in filters if i.get('filterType') == 'PRICE_FILTER'])
    lot = one([i for i in filters if i.get('filterType') == 'LOT_SIZE'])
    return dm.OptionInstrument(
        venue='binance',
        symbol=code.symbol,
        base=code.base,
        quote=code.premium,
        settle=code.premium,
        underlying=code.family,
        option_type=code.kind,
        strike_price=code.strike,
        strike_currency=code.strike_currency,
        premium_currency=code.premium,
        expires_at=when,
        trading_status='TRADING',
        short_entry=short,
        quantity_unit=m.QuantityUnit.CONTRACT,
        contract_size=positive(decimal_string(item.get('unit'))),
        contract_value_currency=code.base,
        minimum=positive(lot.get('minQty')),
        step=positive(lot.get('stepSize')),
        limit_max=positive(lot.get('maxQty')),
        market_min=None,
        market_step=None,
        market_max=None,
        price_tick=positive(prices.get('tickSize')),
        minimum_price=number(prices.get('minPrice')),
        maximum_price=positive(prices.get('maxPrice')),
    )


async def instrument(symbol: str) -> dm.OptionInstrument:
    return parse(one([i for i in await chain('') if i.get('symbol') == symbol]))


async def quote(endpoint: api.Endpoint, symbol: str) -> Row:
    return one(api.rows(await api.get(endpoint, symbol=symbol), symbol))


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    if index:
        item = api.row(
            await api.get(api.OPT_INDEX, underlying=options.series('binance', symbol).family)
        )
        return item.get('indexPrice'), item.get('time')
    item = await quote(api.OPT_MARK, symbol)
    return item.get('markPrice'), None


async def interest(symbol: str) -> Row:
    series = options.series('binance', symbol)
    data = api.rows(
        await api.get(api.OPT_INTEREST, underlying_asset=series.base, expiration=series.date)
    )
    item = one([i for i in data if i.get('symbol') == symbol])
    return observation(
        symbol,
        item.get('symbol'),
        item.get('sumOpenInterest'),
        item.get('timestamp'),
        usdValue=item.get('sumOpenInterestUsd'),
    )


async def book(req: m.GetOrderBook) -> Row:
    depth = next(d for d in DEPTHS if d >= req.limit)
    item = api.row(await api.get(api.OPT_BOOK, symbol=req.symbol, limit=depth))
    bids, asks = item.get('bids'), item.get('asks')
    if (
        not isinstance(bids, list)
        or not isinstance(asks, list)
        or max(len(bids), len(asks)) > depth
    ):
        raise ValueError('Invalid Binance option depth')
    return snapshot(
        req, bids[: req.limit], asks[: req.limit], item.get('T'), item.get('lastUpdateId')
    ) | {'nativeDepth': depth}


async def candles(req: m.GetCandles) -> list[Row]:
    symbol, interval, limit = req.symbol, req.interval, req.limit
    return arrays(
        await api.get(
            api.OPT_BARS,
            None,
            symbol=symbol,
            interval=interval,
            limit=limit,
            **inclusive(req, 'start_time', 'end_time'),
        ),
        quote_at=7,
    )


async def trades(req: m.GetRecentTrades) -> Row:
    items = api.rows(await api.get(api.OPT_TRADES, symbol=req.symbol, limit=req.limit), req.symbol)
    result = []
    for item in items:
        direction = item.get('side')
        size = text(item.get('qty'))
        if (
            type(direction) is not int
            or direction not in (1, -1)
            or (size.startswith('-') and direction == 1)
        ):
            raise ValueError('Unexpected Binance option trade side')
        result.append(
            trade(
                req,
                item.get('symbol'),
                item.get('tradeId'),
                item.get('price'),
                size.removeprefix('-'),
                'buy' if direction == 1 else 'sell',
                item.get('time'),
            )
        )
    return report(req, result)


async def fees(symbol: str, *, spot: bool) -> Row:
    if spot:
        raise ValueError('Expected an option')
    family = options.series('binance', symbol).family
    raw = api.row(await api.get(api.OPT_FEES, api.credentials()))
    item = one([i for i in api.rows(raw.get('commissions')) if i.get('underlying') == family])
    return schedule(
        symbol,
        [rates(item.get('makerFee'), item.get('takerFee'))],
        scope='underlying',
        underlying=family,
    )


async def positions(auth: BinanceAuth, symbol: str) -> list[Row]:
    return api.rows(await api.get(api.OPT_POSITIONS, auth, symbol=symbol), symbol)


async def detail(auth: BinanceAuth, symbol: str, oid: str | None, cid: str | None = None) -> Row:
    args = {'order_id': oid} if oid else {'client_order_id': cid}
    item = api.row(await api.get(api.OPT_ORDER, auth, symbol=symbol, **args), symbol)
    if (oid and identifier(item.get('orderId')) != oid) or (
        cid and item.get('clientOrderId') != cid
    ):
        raise ValueError('Wrong option order identifier')
    return item


async def pending(auth: BinanceAuth, symbol: str) -> list[Row]:
    code = options.series('binance', symbol)
    records = api.rows(await api.get(api.OPT_OPEN, auth, symbol=symbol), symbol)
    for item in records:
        identifier(item.get('orderId'))
        if (
            item.get('status') not in ('NEW', 'PARTIALLY_FILLED', 'ACCEPTED')
            or item.get('optionSide', code.kind.upper()) != code.kind.upper()
            or item.get('quoteAsset', 'USDT') != 'USDT'
        ):
            raise ValueError('Unexpected Binance open option')
    return records


class OptionCancel(CancelAll):
    def __init__(self, req: m.CancelAllOrders):
        super().__init__(req)
        self.auth = api.credentials()

    async def pending(self) -> tuple[list[str], bool]:
        return [identifier(i['orderId']) for i in await pending(self.auth, self.symbol)], False

    async def send(self) -> str:
        response = await api.request(api.OPT_CANCEL_ALL, self.auth, symbol=self.symbol)
        data = api.row(response.data)
        if data.get('symbol', self.symbol) != self.symbol:
            return 'unknown'
        if response.status == 200 and str(data.get('code')) == '0' and data.get('msg') == 'success':
            return 'accepted'
        return 'rejected' if receipt.rejected(data, response.status) else 'unknown'


async def query(auth: BinanceAuth, req: dm.ReadRequest) -> Row:
    if isinstance(req, (m.GetFillHistory, m.GetOrderHistory, m.GetBills)):
        return await option_history.fetch(auth, req)
    if isinstance(req, m.GetBalance):
        data = api.row(await api.get(api.OPT_BALANCE, auth))
        item = one([i for i in api.rows(data.get('asset')) if i.get('asset') == 'USDT'])
        return {
            'data': [
                fields(
                    item,
                    'asset marginBalance equity available initialMargin maintMargin unrealizedPNL',
                )
            ]
        }
    if isinstance(req, m.GetPositions):
        return {'data': [fields(i, POSITION) for i in await positions(auth, req.symbol)]}
    if isinstance(req, m.GetOrder):
        return {
            'data': [fields(await detail(auth, req.symbol, req.order_id, req.client_id), ORDER)]
        }
    if not isinstance(req, (m.GetOpenOrders, m.GetFills)):
        raise UnsupportedError(req.operation)
    fills = isinstance(req, m.GetFills)
    limit = recent_limit(req.limit, 100)
    items = (
        api.rows(await api.get(api.OPT_FILLS, auth, symbol=req.symbol, limit=limit), req.symbol)
        if fills
        else await pending(auth, req.symbol)
    )
    return {
        'data': [fields(i, FILL if fills else ORDER) for i in items[:limit]],
        'possiblyTruncated': len(items) >= limit,
    }


class OptionOrders(options.OptionOrders):
    venue = 'binance'
    instrument = staticmethod(instrument)
    auth: BinanceAuth
    endpoint: api.Endpoint
    params: Row

    def payload(self, req: dm.PlaceOrder) -> Row:
        return self.entry(req, self.items[0])

    def entry(self, req: dm.PlaceOrder | dm.PlaceBatchOrders, leg: Leg) -> Row:
        data: Row = {
            'symbol': self.symbol,
            'side': req.side.upper(),
            'type': 'LIMIT',
            'price': leg.price,
            'quantity': leg.quantity,
            'client_order_id': leg.client_id,
            'time_in_force': req.tif.upper(),
            'new_order_resp_type': 'RESULT',
        }
        if req.post_only:
            data['post_only'] = 'true'
        if req.action == 'close':
            data['reduce_only'] = 'true'
        return data

    def batch(self, req: dm.PlaceBatchOrders) -> list[Row]:
        return [
            {
                to_camel(name): True if name == 'post_only' else value
                for name, value in self.entry(req, leg).items()
            }
            for leg in self.items
        ]

    def preview(self, terms: Row) -> Row:
        result = super().preview(terms)
        if isinstance(self.req, dm.PlaceBatchOrders):
            result['nativeOrders'] = self.batch(self.req)
        return result

    async def prepare(self) -> None:
        self.auth = api.credentials()
        req = self.req
        if isinstance(req, dm.CancelOrder):
            for oid in req.order_ids:
                item = await detail(self.auth, self.symbol, oid)
                if item.get('status') not in ('NEW', 'PARTIALLY_FILLED', 'ACCEPTED'):
                    raise ValueError('Expected an open Binance option order')
            if len(req.order_ids) == 1:
                self.endpoint = api.OPT_CANCEL
                self.params = {'symbol': self.symbol, 'order_id': req.order_ids[0]}
            else:
                self.endpoint = api.OPT_CANCEL_BATCH
                self.params = {
                    'symbol': self.symbol,
                    'order_ids': [int(identifier(oid)) for oid in req.order_ids],
                }
            return
        if not isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders)):
            raise UnsupportedError(req.operation)
        current = await positions(self.auth, self.symbol)
        pos = one(current) if current else {'quantity': '0'}
        qty = options.net(pos.get('quantity'))
        if qty and pos.get('side') != ('LONG' if qty > 0 else 'SHORT'):
            raise ValueError('Contradictory option position')
        options.exposure(req, qty)
        if isinstance(req, dm.PlaceBatchOrders):
            self.endpoint = api.OPT_BATCH
            self.params = {'orders': self.batch(req)}
        else:
            self.endpoint = api.OPT_PLACE
            self.params = self.payload(req)

    def receipt(self, leg: Leg, item: Row) -> Ack:
        if (
            item.get('symbol', self.symbol) != self.symbol
            or (leg.client_id and item.get('clientOrderId', leg.client_id) != leg.client_id)
            or (leg.order_id and str(item.get('orderId', leg.order_id)) != leg.order_id)
        ):
            return Ack()
        if receipt.rejected(item, 200):
            return Ack('rejected', code=str(item['code']))
        if (
            item.get('symbol') != self.symbol
            or item.get('quoteAsset', 'USDT') != 'USDT'
            or item.get('optionSide', self.spec.option_type.upper())
            != self.spec.option_type.upper()
            or 'code' in item
        ):
            return Ack()
        oid = identifier(item.get('orderId'))
        if isinstance(self.req, dm.CancelOrder):
            if oid != leg.order_id or item.get('status') != 'CANCELED':
                return Ack()
        elif (
            not isinstance(self.req, (dm.PlaceOrder, dm.PlaceBatchOrders))
            or item.get('status')
            not in ('ACCEPTED', 'NEW', 'FILLED', 'PARTIALLY_FILLED', 'EXPIRED')
            or item.get('clientOrderId') != leg.client_id
            or item.get('side') != self.req.side.upper()
            or item.get('type') != 'LIMIT'
            or positive(item.get('quantity')) != positive(leg.quantity)
            or positive(item.get('price')) != positive(leg.price)
            or item.get('reduceOnly') is not (self.req.action == 'close')
            or item.get('postOnly', False) is not self.req.post_only
            or item.get('timeInForce', self.req.tif.upper()) != self.req.tif.upper()
        ):
            return Ack()
        return Ack('accepted', oid)

    async def send(self) -> list[Ack]:
        res = await api.request(self.endpoint, self.auth, **self.params)
        if isinstance(res.data, dict):
            if (
                receipt.rejected(res.data, res.status)
                and res.data.get('symbol', self.symbol) == self.symbol
                and 'orderId' not in res.data
                and 'clientOrderId' not in res.data
            ):
                return [Ack('rejected', code=str(res.data['code']))] * len(self.items)
            if len(self.items) != 1 or res.status != 200:
                return []
            return [self.receipt(self.items[0], res.data)]
        if res.status != 200 or len(self.items) == 1:
            return []
        cancel = isinstance(self.req, dm.CancelOrder)
        expected = [leg.order_id if cancel else leg.client_id for leg in self.items]
        indexed = {}
        for item in api.rows(res.data):
            key = identifier(item.get('orderId')) if cancel else text(item.get('clientOrderId'))
            if key not in expected or key in indexed:
                return []
            indexed[key] = item
        return [
            self.receipt(leg, indexed[key]) if key in indexed else Ack()
            for leg, key in zip(self.items, expected, strict=True)
        ]


class BinanceOptions(options.Options):
    _account_type = options.Account
    name = 'binance'
    network_scope = api.OPTION_NETWORK
    capabilities = options.capabilities(
        fill_history_window_days=7,
        fill_history_retention_months=3,
        order_history_window_days=5,
        order_history_retention_days=5,
        order_client_input=True,
        unit=m.QuantityUnit.CONTRACT,
        explicit_unit=True,
        require_base=False,
        extra=(
            m.GetPermissions,
            m.GetFeeRates,
            m.GetFillHistory,
            m.GetOrderHistory,
            m.GetBills,
            dm.PlaceBatchOrders,
            m.CancelAllOrders,
        ),
        batch_limit=10,
        cancel_limit=None,
        cancel_all_kinds=('ordinary',),
        candle_window=True,
        intervals=tuple(market.INTERVALS),
        candle_limit=500,
        depth=1000,
        recent=500,
    )
    cancellation = OptionCancel
    chain = staticmethod(chain)
    _parse_instrument = staticmethod(parse)
    _instrument = staticmethod(instrument)
    validate_client_id = staticmethod(client_id)
    validate_order_id = staticmethod(identifier)
    _book = staticmethod(book)
    _trades = staticmethod(trades)
    _interest = staticmethod(interest)
    _candles = staticmethod(candles)
    _reference = staticmethod(reference)
    _fees = staticmethod(fees)

    @staticmethod
    async def _permissions() -> int:
        item = api.row(await api.get(api.KEY, api.credentials()))
        emit(
            venue='binance',
            authenticated=True,
            scope='api_key',
            canRead=flag(item.get('enableReading')),
            canTrade=flag(item.get('enableVanillaOptions')),
            productEligibilityVerified=False,
        )
        return 0

    @staticmethod
    async def _read(args: dm.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await instrument(args.symbol)
            item = await quote(api.OPT_TICKER, args.symbol)
            result = {
                'data': [
                    fields(
                        item,
                        'symbol lastPrice lastQty bidPrice askPrice open high low volume amount openTime closeTime',
                    )
                ]
            }
        else:
            result = await query(api.credentials(), args)
        emit(venue='binance', action=args.operation, instId=getattr(args, 'symbol', None), **result)
        return 0

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await OptionOrders(args).run()
