"""Native MEXC V3 cash orders and receipt checks."""

import json
import re

from votli.core import models as m
from votli.core.rest import fields, identifier, row, rows, text
from votli.core.values import Row, number
from votli.exchanges.mexc import market, read
from votli.exchanges.mexc.client import NETWORK, SPOT, Client, public
from votli.exchanges.mexc.read import fees
from votli.products.market.candles import Grid, arrays
from votli.products.market.catalog import CatalogExclusionError
from votli.products.receipts import Ack, OrderRef
from votli.products.spot import batch, records
from votli.products.spot import models as s
from votli.products.spot.base import Spot, supported
from votli.products.spot.cancel import canceled_orders


INTERVALS = {k: k for k in ('1m', '5m', '15m', '30m', '4h', '1d', '1M')} | {'1h': '60m', '1w': '1W'}
STATES = {
    'NEW': 'live',
    'FILLED': 'filled',
    'PARTIALLY_FILLED': 'partially_filled',
    'CANCELED': 'canceled',
    'PARTIALLY_CANCELED': 'canceled',
}


WRAPPED_ASSET = r'[A-Z0-9]+\([A-Z0-9]+\)'


class MEXCSpot(Spot):
    candle_grid = Grid()
    name = 'mexc'
    network_scope = NETWORK
    validate_id = staticmethod(identifier)
    _fees = staticmethod(fees)
    capabilities = supported(
        permissions='spot',
        order_client_input=True,
        fill_history=True,
        order_history=True,
        cancel_all_kinds=('all',),
        batch_limit=20,
        recent_trades_limit=1000,
        book_limit=5000,
        candle_window=True,
        intervals=INTERVALS,
        limit=500,
        buy=('quote',),
        sell=('base',),
        tif=('gtc',),
    )
    api: Client

    @staticmethod
    def base_asset(value: object) -> str:
        code = text(value)
        if len(code) <= 32 and re.fullmatch(WRAPPED_ASSET, code):
            return code
        return s.asset(code)

    @classmethod
    def normalize(cls, value: str) -> str:
        if '(' not in value:
            return super().normalize(value)
        if value.find(')') >= 32 or not re.fullmatch(WRAPPED_ASSET + '[A-Z0-9]{1,32}', value):
            raise CatalogExclusionError('symbol', 'Invalid MEXC spot pair')
        return value

    async def permissions(self) -> Row:
        return await read.permissions(self.api, spot=True)

    def authorize(self) -> None:
        self.api = Client()

    async def catalog(self, symbol: str | None) -> list[Row]:
        query = {'symbol': symbol} if symbol else {}
        return rows(row(await public(SPOT + 'exchangeInfo', **query)).get('symbols'))

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        enabled = entry.get('orderTypes')
        sides = {'1': ('buy', 'sell'), '2': ('buy',), '3': ('sell',)}.get(
            str(entry.get('tradeSideType'))
        )
        if (
            entry.get('status') != '1'
            or entry.get('isSpotTradingAllowed') is not True
            or not isinstance(enabled, list)
            or not sides
        ):
            raise CatalogExclusionError('unavailable', 'MEXC cash instrument unavailable')
        minimum = number(entry.get('baseSizePrecision'))
        return s.Instrument(
            **cls.pair(entry, 'symbol', 'baseAsset', 'quoteAsset'),
            price_tick=s.precision(entry.get('quotePrecision')),
            step=s.precision(entry.get('baseAssetPrecision')),
            minimum=minimum or None,
            order_rule_gap=None if minimum else 'baseSizePrecision',
            quote_step=s.precision(entry.get('quoteAssetPrecision')),
            min_notional=s.optional(entry.get('quoteAmountPrecision')),
            max_notional=s.optional(entry.get('maxQuoteAmount')),
            market_min_notional=s.optional(entry.get('quoteAmountPrecisionMarket')),
            market_max_notional=s.optional(entry.get('maxQuoteAmountMarket')),
            order_types=tuple(text(t) for t in enabled),
            sides=sides,
        )

    async def ticker(self, symbol: str) -> Row:
        item = row(await public(SPOT + 'ticker/24hr', symbol=symbol))
        if item.get('symbol') != symbol:
            raise ValueError('Cash ticker mismatch')
        return fields(item, 'lastPrice closeTime bidPrice askPrice')

    async def bars(self, req: m.GetCandles) -> list[Row]:
        window = req.window()
        bounds = {'startTime': window[0], 'endTime': window[1]} if window else {}
        return arrays(
            await public(
                SPOT + 'klines',
                symbol=req.symbol,
                interval=INTERVALS[req.interval],
                limit=req.limit,
                **bounds,
            ),
            quote_at=7,
        )

    async def _book(self, req: m.GetOrderBook) -> Row:
        return await market.book(req, spot=True)

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        return await market.trades(req, spot=True)

    async def balance(self, asset: str | None) -> list[Row]:
        info = row(await self.api.get('account'))
        if info.get('accountType') != 'SPOT':
            raise ValueError('Unexpected MEXC wallet')
        return [
            fields(i, 'asset free locked')
            for i in rows(info.get('balances'))
            if not asset or i.get('asset') == asset.upper()
        ]

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.OrderHistory(symbol, SPOT + 'allOrders', 'time', window)

        async def page(start: int, stop: int) -> list[Row]:
            data = await self.api.get(
                'allOrders', symbol=symbol, startTime=start, endTime=stop - 1, limit=1000
            )
            return [normalize(i, symbol) for i in records.scoped(rows(data), symbol)]

        report = await archive.partition(page, width=7 * 86_400_000, limit=1000)
        return report | {'scope': 'all'}

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.FillHistory(symbol, SPOT + 'myTrades', 'time', window)

        async def page(start: int, stop: int) -> list[Row]:
            data = await self.api.get(
                'myTrades', symbol=symbol, startTime=start, endTime=stop - 1, limit=1000
            )
            return [
                records.my_trade(i, symbol, validate=identifier)
                for i in records.scoped(rows(data), symbol)
            ]

        return await archive.partition(page, width=86_400_000, limit=1000)

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        if isinstance(req, m.GetFills):
            data = records.scoped(
                rows(await self.api.get('myTrades', symbol=req.symbol, limit=req.limit)), req.symbol
            )
            return [records.my_trade(i, req.symbol, validate=identifier) for i in data]
        if isinstance(req, m.GetOrder):
            params = (
                {'orderId': req.order_id} if req.order_id else {'origClientOrderId': req.client_id}
            )
            data = [row(await self.api.get('order', symbol=req.symbol, **params))]
        else:
            data = rows(await self.api.get('openOrders', symbol=req.symbol))
        return [
            normalize(item, req.symbol)
            for item in records.scoped(data, req.symbol)[: getattr(req, 'limit', 1)]
        ]

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        result: Row = {
            'symbol': req.symbol,
            'side': req.side.upper(),
            'type': 'LIMIT_MAKER' if req.post_only else req.order_type.upper(),
            'newClientOrderId': client,
            'quantity' if req.unit == 'base' else 'quoteOrderQty': req.quantity,
        }
        if req.price is not None:
            result['price'] = req.price
        return result

    async def place(self, req: s.PlaceOrder, payload: Row, client: str) -> Ack:
        status, raw = await self.api.spot('order', 'POST', **payload)
        item = row(raw)
        if (
            status == 200
            and 'code' not in item
            and item.get('symbol') == req.symbol
            and item.get('clientOrderId', client) == client
            and item.get('side') == payload['side']
            and item.get('type') == payload['type']
        ):
            return Ack('accepted', identifier(records.reference(item, 'orderId')))
        return rejection(status, item)

    async def submit_batch(
        self, req: s.Batch, legs: list[OrderRef], bodies: list[Row]
    ) -> list[Ack]:
        data = json.dumps(bodies, ensure_ascii=False, separators=(',', ':'))
        status, raw = await self.api.spot('batchOrders', 'POST', batchOrders=data)
        if status != 200:
            return []
        results: dict[str, Ack] = {}
        for item in rows(raw):
            client = text(item.get('newClientOrderId'))
            if client in results or item.get('symbol', req.symbol) != req.symbol:
                return []
            if item.get('orderId') is not None:
                if item.get('symbol') != req.symbol or 'code' in item:
                    return []
                results[client] = Ack('accepted', identifier(records.reference(item, 'orderId')))
            else:
                results[client] = rejection(status, item)
        return batch.identify(legs, results)

    async def cancel_pair(self, req: m.CancelAllOrders, observed: set[str]) -> str:
        status, raw = await self.api.spot('openOrders', 'DELETE', symbol=req.symbol)
        if status != 200:
            return rejection(status, row(raw)).status
        return canceled_orders(raw, req.symbol, observed, identifier)

    async def cancel(self, symbol: str, oid: str) -> Ack:
        status, raw = await self.api.spot('order', 'DELETE', symbol=symbol, orderId=oid)
        item = row(raw)
        if (
            status == 200
            and 'code' not in item
            and item.get('symbol') == symbol
            and item.get('status') in ('CANCELED', 'PARTIALLY_CANCELED')
            and records.reference(item, 'orderId') == oid
        ):
            return Ack('accepted', oid)
        return rejection(status, item)


def rejection(status: int, item: Row) -> Ack:
    code = item.get('code')
    if status < 500 and code in (
        10072,
        10073,
        30002,
        30003,
        30005,
        30014,
        30016,
        30018,
        30019,
        30020,
        30021,
        30025,
    ):
        return Ack('rejected', code=str(code))
    return Ack()


def normalize(i: Row, symbol: str) -> Row:
    quoted = i.get('type') == 'MARKET' and bool(s.optional(i.get('origQuoteOrderQty')))
    return records.order(
        i,
        symbol,
        client='clientOrderId',
        status='status',
        quantity='origQuoteOrderQty' if quoted else ('origQty' if 'origQty' in i else 'Qty'),
        unit='quote' if quoted else 'base',
        filled='executedQty',
        states=STATES,
        validate=identifier,
        extra='price type origQuoteOrderQty cumulativeQuoteQty time updateTime',
    )
