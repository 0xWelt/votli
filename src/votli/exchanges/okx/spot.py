"""OKX cash spot. Always send the requested target currency on market orders."""

from asyncio import sleep
from contextlib import aclosing
from dataclasses import replace
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import fields, one, rows, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.okx import algos, market, order_history, precheck, private, queries, streams
from votli.exchanges.okx import client as api
from votli.exchanges.okx.fees import fees
from votli.exchanges.okx.strategy import OKXStrategy
from votli.products.market.catalog import CatalogExclusionError
from votli.products.receipts import Ack, OrderRef, client_id, order_id
from votli.products.spot import models as s
from votli.products.spot import records
from votli.products.spot.base import Spot, supported


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


STATES = {
    'live': 'live',
    'partially_filled': 'partially_filled',
    'filled': 'filled',
    'canceled': 'canceled',
    'mmp_canceled': 'canceled',
}


def fill(item: Row, symbol: str) -> Row:
    return records.fill(
        item,
        symbol,
        trade='tradeId',
        price='fillPx',
        qty='fillSz',
        side=text(item.get('side')),
        order_key='ordId',
        extra='ts fee feeCcy billId fillTime execType',
    )


class OKXSpot(Spot):
    name = 'okx'
    strategy = OKXStrategy
    order_retention_days = 7
    network_scope = replace(
        api.NETWORK,
        streams=(streams.PUBLIC, streams.CANDLES),
        private_streams=(private.CASH, private.CASH_BUSINESS),
    )
    separator = '-'
    _fees = staticmethod(fees)
    capabilities = supported(
        streams=(
            m.WatchTicker,
            m.WatchTrades,
            m.WatchOrderBook,
            m.WatchCandles,
            m.WatchOrders,
            m.WatchFills,
            m.WatchAlgoOrders,
            s.WatchBalance,
        ),
        stream_intervals=tuple(streams.INTERVALS),
        stream_views=((m.WatchTicker, 1500), (m.WatchOrderBook, 1500)),
        stream_symbol_limit=32,
        strategy=OKXStrategy.support,
        permissions='key_wide',
        order_precheck='margin_change',
        order_client_input=True,
        batch_protection=True,
        exits=('market', 'limit'),
        oco=True,
        oco_buy_limit_required=True,
        algo_types=('conditional', 'oco'),
        algo_client=True,
        attached='market-or-limit',
        attached_buy=('quote',),
        attached_sell=('base',),
        recent_trades_limit=500,
        book_limit=400,
        candle_window=True,
        intervals=market.INTERVALS,
        limit=300,
        fill_history=True,
        order_history=True,
        bills=True,
        amend='partial',
        batch_limit=20,
        amend_batch_limit=20,
        cancel_limit=20,
        buy=('base', 'quote'),
        sell=('base', 'quote'),
    )
    validate_client = staticmethod(client_id)
    auth: api.Auth

    async def stream_pairs(self, symbols: tuple[str, ...]) -> dict[str, s.Instrument]:
        data = await self.catalog(symbols[0] if len(symbols) == 1 else None)
        pairs: dict[str, s.Instrument] = {}
        for entry in data:
            if entry.get('instId') in symbols:
                spec = self.parse(entry)
                if spec.symbol in pairs:
                    raise ValueError('Duplicate OKX pair')
                pairs[spec.symbol] = spec
        if pairs.keys() != set(symbols):
            raise UnsupportedError('Missing OKX spot pair')
        return pairs

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is None:
            raise UnsupportedError(request.operation)
        if isinstance(request, s.WatchBalance):
            return private.observe(self.pool, private.Balance(request.asset), adapter=private.CASH)
        if isinstance(request, m.WatchOrders):
            return private.observe(self.pool, CashOrders(request.symbol), adapter=private.CASH)
        if isinstance(request, m.WatchFills):
            return private.observe(self.pool, CashFills(request.symbol), adapter=private.CASH)
        if isinstance(request, m.WatchAlgoOrders):
            return private.observe(
                self.pool, CashAlgoOrders(request.symbol), adapter=private.CASH_BUSINESS
            )
        return self._public_stream(request)

    async def _public_stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is None or not isinstance(
            request, (m.WatchTicker, m.WatchTrades, m.WatchOrderBook, m.WatchCandles)
        ):
            raise UnsupportedError(request.operation)
        pairs = await self.stream_pairs(request.symbols)
        feed = self.pool.feed(
            streams.CANDLES if isinstance(request, m.WatchCandles) else streams.PUBLIC
        )
        if isinstance(request, m.WatchTicker):
            source = streams.ticker(feed, request, spot=True)
        elif isinstance(request, m.WatchOrderBook):
            source = streams.book(feed, request)
        elif isinstance(request, m.WatchCandles):
            source = streams.candles(feed, request)
        else:
            source = streams.trades(feed, request)
        async with aclosing(source) as events:
            async for event in events:
                if event['type'] == 'gap':
                    yield event
                    continue
                pair = pairs[text(event['instId'])]
                if isinstance(request, m.WatchTicker):
                    yield event | {'base': pair.base, 'quote': pair.quote}
                elif isinstance(request, m.WatchCandles):
                    yield event | {'baseUnit': pair.base, 'quoteUnit': pair.quote}
                else:
                    yield event | {
                        'quantityUnit': 'base',
                        'baseUnit': pair.base,
                        'quoteUnit': pair.quote,
                    }

    async def permissions(self) -> Row:
        config = api.one(await api.get(api.CONFIG, self.auth))
        raw = api.account_permissions(config.get('perm'))
        if raw == 'unknown':
            return {'canRead': None, 'canTrade': None, 'canWithdraw': None}
        flags = raw.split(',')
        return {
            'canRead': 'read_only' in flags,
            'canTrade': 'trade' in flags,
            'canWithdraw': 'withdraw' in flags,
        }

    def authorize(self) -> None:
        self.auth = api.credentials()

    async def catalog(self, symbol: str | None) -> list[Row]:
        return await api.get(
            api.INSTRUMENTS, None, instType='SPOT', **({'instId': symbol} if symbol else {})
        )

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        if entry.get('instType') != 'SPOT' or entry.get('state') != 'live':
            raise CatalogExclusionError('unavailable', 'Not a live OKX spot pair')
        # maxMktSz and maxLmtAmt are value ceilings. Never use them as a base size.
        usdt = entry.get('quoteCcy') == 'USDT'
        return s.Instrument(
            **cls.pair(entry, 'instId', 'baseCcy', 'quoteCcy'),
            price_tick=positive(entry.get('tickSz')),
            step=positive(entry.get('lotSz')),
            minimum=positive(entry.get('minSz')),
            limit_max=s.optional(entry.get('maxLmtSz')),
            market_max_notional=s.optional(entry.get('maxMktSz')) if usdt else None,
            max_notional=s.optional(entry.get('maxLmtAmt')) if usdt else None,
        )

    async def ticker(self, symbol: str) -> Row:
        tick = one(records.scoped(await api.get(api.TICKER, instId=symbol), symbol, 'instId'))
        if tick.get('instType') != 'SPOT':
            raise ValueError('Expected OKX spot ticker')
        return fields(tick, 'bidPx askPx ts') | {'lastPrice': tick.get('last')}

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        return await market.trades(req)

    async def _book(self, req: m.GetOrderBook) -> Row:
        return await market.book(req)

    async def bars(self, req: m.GetCandles) -> list[Row]:
        return await market.candles(req)

    async def balance(self, asset: str | None) -> list[Row]:
        account = one(await api.get(api.BALANCE, self.auth, **({'ccy': asset} if asset else {})))
        return [
            fields(i, 'availBal cashBal frozenBal') | {'asset': i.get('ccy')}
            for i in rows(account.get('details'))
        ]

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        if isinstance(req, m.GetOrder):
            ref = {'ordId': req.order_id} if req.order_id else {'clOrdId': text(req.client_id)}
            items = await api.get(api.ORDER, self.auth, instId=req.symbol, **ref)
        else:
            path = api.FILLS if isinstance(req, m.GetFills) else api.PENDING
            items = await api.get(
                path, self.auth, instId=req.symbol, instType='SPOT', limit=str(req.limit)
            )
        records.scoped(items, req.symbol, 'instId')
        if any(i.get('instType') != 'SPOT' for i in items):
            raise ValueError('Not OKX spot')
        if isinstance(req, m.GetFills):
            return [fill(i, req.symbol) for i in items]
        if any(i.get('tdMode') != 'cash' for i in items):
            raise ValueError('Not an OKX cash order')
        return [normalize(i, req.symbol) for i in items]

    async def bills(self, asset: str) -> Row:
        archive = records.Ledger(asset, api.SPOT_BILLS, 'ts')
        query = {
            'instType': 'SPOT',
            'ccy': asset,
            'begin': str(archive.start),
            'end': str(archive.end - 1),
            'limit': '100',
        }

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            if cursor:
                query['after'] = cursor
            items = await api.get(api.SPOT_BILLS, self.auth, **query)
            if len(items) > 100:
                raise ValueError('Oversized OKX bills page')
            for item in items:
                current = order_id(text(item.get('billId')))
                if item.get('instType') != 'SPOT' or (cursor and int(current) >= int(cursor)):
                    raise ValueError('Unexpected OKX spot bill')
                cursor = current
            return items, cursor if len(items) == 100 else None

        async for items in records.pages(page):
            for item in items:
                archive.entry(
                    item,
                    asset='ccy',
                    key='billId',
                    value='balChg',
                    kind='type',
                    extra='subType instType instId sz px bal fee ordId tradeId mgnMode',
                )
        return archive.summary(
            'SPOT',
            'Only instrument-scoped spot changes in the requested currency. Check balance changes separately from order amounts.',
        )

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.OrderHistory(symbol, api.ORDER_HISTORY, 'cTime', window)
        query = {
            'instType': 'SPOT',
            'instId': symbol,
            'begin': str(archive.start),
            'end': str(archive.end - 1),
            'limit': '100',
        }
        for _ in range(256):
            page = await api.get(api.ORDER_HISTORY, self.auth, **query)
            if len(page) > 100:
                raise ValueError('Oversized OKX order page')
            for item in records.scoped(page, symbol, 'instId'):
                if item.get('instType') != 'SPOT' or item.get('tdMode') != 'cash':
                    raise ValueError('Expected an OKX cash order')
                entry = normalize(item, symbol)
                if entry['state'] not in ('filled', 'canceled'):
                    raise ValueError('Unexpected nonterminal order')
                oid = text(entry['ordId'])
                if 'after' in query and int(oid) >= int(query['after']):
                    raise ValueError('Non-decreasing OKX order cursor')
                query['after'] = oid
                archive.add(entry)
            if len(page) < 100:
                return archive.report() | {
                    'scope': 'completed',
                    'warning': 'Check pending orders separately. Canceled orders with incomplete fills are retained for only two hours.',
                }
            await sleep(0.1)
        raise ValueError('Incomplete OKX spot order history')

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.FillHistory(symbol, api.FILL_HISTORY, 'ts', window)
        query = {
            'instType': 'SPOT',
            'instId': symbol,
            'begin': str(archive.start),
            'end': str(archive.end - 1),
            'limit': '100',
        }
        for _ in range(100):
            page = await api.get(api.FILL_HISTORY, self.auth, **query)
            if len(page) > 100:
                raise ValueError('Oversized OKX spot fills page')
            for item in records.scoped(page, symbol, 'instId'):
                if item.get('instType') != 'SPOT' or item.get('tdMode', 'cash') != 'cash':
                    raise ValueError('Unexpected OKX spot fill product')
                cursor = order_id(text(item.get('billId')))
                if 'after' in query and int(cursor) >= int(query['after']):
                    raise ValueError('Non-decreasing OKX spot fills cursor')
                text(item.get('feeCcy'))
                number(text(item.get('fee')).removeprefix('-'))
                query['after'] = cursor
                archive.add(fill(item, symbol))
            if len(page) < 100:
                return archive.report(sort_by='fillTime')
            await sleep(0.55)
        raise ValueError('OKX spot fills page limit reached')

    validate_algo_id = staticmethod(order_id)

    def algo_kind(self, req: s.PlaceAlgoOrder) -> str:
        return 'oco' if len(req.legs()) == 2 else 'conditional'

    def algo_payload(self, req: s.PlaceAlgoOrder, client: str) -> Row:
        order: Row = {
            'instId': req.symbol,
            'tdMode': 'cash',
            'side': req.side,
            'sz': req.quantity,
            'ordType': self.algo_kind(req),
            'algoClOrdId': client,
        }
        if req.side == 'buy' and not req.limit_only:
            order['tgtCcy'] = 'base_ccy'
        return order | fixed_prices(req)

    async def submit_strategy(self, path: str, payload: Row) -> Ack:
        response = await api.post(path, self.auth, [payload], receipt={})
        raw = one(rows(response.get('data')))
        if raw.get('instId', payload['instId']) != payload['instId']:
            return Ack()
        outcome = algos.outcome(payload, response)
        return Ack(
            text(outcome['status']),
            text(outcome['algoId']) if outcome.get('algoId') else None,
            text(outcome['sCode']),
        )

    async def place_algo(self, _req: s.PlaceAlgoOrder, payload: Row, _client: str) -> Ack:
        return await self.submit_strategy(api.ALGO, payload)

    async def cancel_algo(self, req: s.CancelAlgoOrder, _current: Row) -> Ack:
        return await self.submit_strategy(
            api.CANCEL_ALGO, {'instId': req.symbol, 'algoId': req.algo_id}
        )

    async def algo_orders(self, req: s.AlgoQuery) -> list[Row]:
        if isinstance(req, s.GetOpenAlgoOrders):
            items = await api.get(
                api.ALGOS,
                self.auth,
                instId=req.symbol,
                instType='SPOT',
                ordType=req.algo_type,
                limit=str(req.limit),
            )
        else:
            reference = (
                {'algoId': req.algo_id}
                if req.algo_id
                else {'algoClOrdId': text(req.algo_client_id)}
            )
            items = await api.get(api.ALGO, self.auth, **reference)
        return [
            cash_strategy(item, req.symbol) for item in records.scoped(items, req.symbol, 'instId')
        ]

    def validate(self, req: m.Request) -> None:
        super().validate(req)
        if isinstance(req, s.PlaceOrder) and req.precheck and req.client_id is not None:
            raise UnsupportedError('OKX precheck excludes client IDs', capability='order_precheck')

    async def _precheck(self, request: s.PlaceOrder) -> Row:
        self.authorize()
        account = precheck.level(api.one(await api.get(api.CONFIG, self.auth)))
        order = self.cash_order(request)
        # The market precheck accepts tgtCcy but cannot test the live resizing policy.
        omitted = ['banAmend'] if order.pop('banAmend', False) else []
        return await precheck.margin(self.auth, account, order) | {'notEvaluated': omitted}

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        return self.cash_order(req) | {'clOrdId': client}

    @staticmethod
    def cash_order(req: s.PlaceOrder) -> Row:
        order: Row = {
            'instId': req.symbol,
            'tdMode': 'cash',
            'side': req.side,
            'sz': req.quantity,
        }
        if req.attached:
            order['attachAlgoOrds'] = [fixed_prices(req)]
        if req.order_type == 'market':
            return order | {'ordType': 'market', 'tgtCcy': req.unit + '_ccy', 'banAmend': True}
        kind = 'post_only' if req.post_only else 'limit' if req.tif == 'gtc' else req.tif
        return order | {'ordType': kind, 'px': req.price}

    def cancel_payload(self, symbol: str, oid: str) -> Row:
        return {'instId': symbol, 'ordId': oid}

    async def submit_batch(
        self, req: s.Batch, _legs: list[OrderRef], bodies: list[Row]
    ) -> list[Ack]:
        path = (
            api.BATCH
            if isinstance(req, s.PlaceBatchOrders)
            else api.AMEND_BATCH
            if isinstance(req, s.AmendBatchOrders)
            else api.CANCEL_BATCH
        )
        response = await api.post(path, self.auth, bodies, receipt={})
        return [acknowledgement(entry) for entry in api.results(bodies, response)]

    async def submit(self, path: str, payload: Row) -> Ack:
        response = await api.post(path, self.auth, [payload], receipt={})
        return acknowledgement(one(api.results([payload], response)))

    async def place(self, _req: s.PlaceOrder, payload: Row, _client: str) -> Ack:
        return await self.submit(api.ORDER, payload)

    def limit_terms(self, current: Row) -> tuple[str, bool]:
        if current.get('ordType') not in ('limit', 'post_only'):
            raise ValueError('Expected an ordinary OKX limit')
        return text(current.get('px')), current.get('ordType') == 'post_only'

    def amendment(self, req: s.AmendOrder, _current: Row | None) -> Row:
        body: Row = {'instId': req.symbol, 'ordId': req.order_id, 'cxlOnFail': False}
        if req.price is not None:
            body['newPx'] = req.price
        if req.quantity is not None:
            body['newSz'] = req.quantity
        return body

    async def amend(self, _req: s.AmendOrder, payload: Row) -> Ack:
        return await self.submit(api.AMEND, payload)

    async def cancel(self, symbol: str, oid: str) -> Ack:
        return await self.submit(api.CANCEL, self.cancel_payload(symbol, oid))


def order_unit(item: Row) -> str | None:
    if item.get('ordType') != 'market':
        return 'base'
    return {'base_ccy': 'base', 'quote_ccy': 'quote'}.get(str(item.get('tgtCcy')))


def normalize(item: Row, symbol: str) -> Row:
    data = records.order(
        item,
        symbol,
        client='clOrdId',
        status='state',
        quantity='sz',
        filled='accFillSz',
        states=STATES,
        extra='px ordType avgPx tgtCcy cTime uTime',
        key='ordId',
        unit=order_unit(item),
    )
    detail = queries.summary(item, 'detail')
    if 'attachAlgoOrds' in detail:
        data['attachAlgoOrds'] = detail['attachAlgoOrds']
    return data


class CashOrders(private.Orders):
    spot = True

    @staticmethod
    def parse(raw: Row, symbol: str) -> Row:
        if (
            raw.get('instType') != 'SPOT'
            or raw.get('instId') != symbol
            or raw.get('tdMode') != 'cash'
            or raw.get('ordType') not in ('limit', 'market', 'post_only', 'ioc', 'fok')
        ):
            raise ValueError('Unexpected cash order')
        data = normalize(raw, symbol)
        if data.get('quantityUnit') not in ('base', 'quote') or data.get('side') not in (
            'buy',
            'sell',
        ):
            raise ValueError('Unknown cash order terms')
        private.check_progress(data)
        return data


class CashFills(private.Fills):
    spot = True
    parse_order = staticmethod(CashOrders.parse)

    def parse(self, raw: Row) -> Row | None:
        if (
            raw.get('instType') != 'SPOT'
            or raw.get('instId') != self.symbol
            or raw.get('tdMode', 'cash') != 'cash'
        ):
            raise ValueError('Unexpected OKX spot fill')
        data = fill(raw, self.symbol)
        order_id(text(data['tradeId']))
        epoch_ms(data.get('fillTime'))
        return None if self.seen.duplicate(data) else data


class CashAlgoOrders(private.AlgoOrders):
    groups = ('conditional,oco',)
    spot = True

    def parse(self, raw: Row) -> Row | None:
        if raw.get('instId') != self.symbol or raw.get('instType') != 'SPOT':
            raise ValueError('Unexpected cash strategy scope')
        if raw.get('ordType') == 'trigger':
            return None
        if raw.get('ordType') not in ('conditional', 'oco'):
            raise ValueError('Unexpected cash strategy type')
        data = cash_strategy(raw, self.symbol)
        return order_history.with_children(raw, data, self.symbol, 'spot')


def acknowledgement(entry: Row) -> Ack:
    return Ack(
        str(entry['status']),
        text(entry['ordId']) if entry.get('ordId') else None,
        str(entry.get('sCode', '')),
    )


def fixed_prices(req: s.PlaceOrder | s.PlaceAlgoOrder) -> Row:
    result: Row = {}
    for key, trigger, limit in (('tp', req.tp, req.tp_limit), ('sl', req.sl, req.sl_limit)):
        if trigger is not None:
            result[key + 'TriggerPx'] = trigger
            result[key + 'TriggerPxType'] = 'last'
            result[key + 'OrdPx'] = limit or '-1'
    return result


def cash_strategy(item: Row, symbol: str) -> Row:
    if item.get('instType') != 'SPOT' or item.get('tdMode') != 'cash':
        raise ValueError('Expected an OKX cash strategy')
    data = algos.summary(item)
    positive(data.get('sz'))
    if data.get('side') not in ('buy', 'sell') or item.get('tgtCcy') not in (
        None,
        '',
        'base_ccy',
        'quote_ccy',
    ):
        raise ValueError('Invalid OKX strategy terms')
    data['tdMode'] = 'cash'
    unit = {'base_ccy': 'base', 'quote_ccy': 'quote'}.get(str(item.get('tgtCcy')))
    if unit is None and (
        data.get('side') == 'sell' or all(item.get(k) != '-1' for k in ('tpOrdPx', 'slOrdPx'))
    ):
        unit = 'base'
    return data | {'instId': symbol, 'algoType': data['ordType'], 'quantityUnit': unit}
