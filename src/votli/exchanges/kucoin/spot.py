"""Classic spot trading accounts and high-frequency order API."""

import re
from decimal import Decimal

from votli.core import models as m
from votli.core.rest import Call, fields, identifier, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.kucoin import market, read
from votli.exchanges.kucoin.client import SPOT_NETWORK, Client, public, rejection
from votli.exchanges.kucoin.read import fees
from votli.products.market.candles import Grid
from votli.products.market.catalog import CatalogExclusionError
from votli.products.receipts import Ack, OrderRef
from votli.products.spot import batch, records
from votli.products.spot import models as s
from votli.products.spot.base import Spot, supported


ORDERS = '/api/v1/hf/orders'
STOPS = '/api/v1/stop-order'
OCO = '/api/v3/oco/order'


def status(item: Row) -> str:
    done = number(item.get('dealSize'))
    if item.get('active') is True:
        return 'partially_filled' if done else 'live'
    if item.get('active') is False:
        if item.get('cancelExist') is True:
            return 'canceled'
        if done and item.get('cancelExist') is False:
            return 'filled'
    return 'unknown'


def fill(item: Row, symbol: str) -> Row:
    if item.get('symbol') != symbol or item.get('tradeType', 'TRADE') != 'TRADE':
        raise ValueError('Unexpected KuCoin cash fill')
    return records.fill(
        item,
        symbol,
        trade='tradeId',
        price='price',
        qty='size',
        side=text(item.get('side')),
        validate=identifier,
        extra='fee feeCurrency feeRate funds liquidity createdAt tax taxRate',
    )


class KuCoinSpot(Spot):
    candle_grid = Grid(week_offset_days=0)
    name = 'kucoin'
    order_retention_days = 7
    fill_retention_days = 7
    network_scope = SPOT_NETWORK
    separator = '-'
    validate_id = staticmethod(identifier)
    _fees = staticmethod(fees)
    capabilities = supported(
        permissions='spot',
        order_client_input=True,
        exits=('market', 'limit'),
        bracket_sides=('buy', 'sell'),
        bracket_stop_limit=True,
        algo_types=('stop', 'oco'),
        algo_client=True,
        fill_history=True,
        order_history=True,
        cancel_all_kinds=('ordinary',),
        batch_limit=20,
        amend='partial',
        replaces=True,
        bills=True,
        recent_trades_limit=100,
        book_limit=100,
        candle_window=True,
        intervals=market.CASH,
        limit=100,
        buy=('base', 'quote'),
        sell=('base', 'quote'),
    )
    api: Client

    async def permissions(self) -> Row:
        info = await read.permissions(self.api)
        return {'canRead': info['canRead'], 'canTrade': info['canTradeSpot']}

    def authorize(self) -> None:
        self.api = Client(spot=True)

    async def catalog(self, symbol: str | None) -> list[Row]:
        if symbol:
            return [row(await public('/api/v2/symbols/' + symbol, spot=True))]
        return rows(await public('/api/v2/symbols', spot=True))

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        if 'minFunds' not in entry:
            raise ValueError('Missing KuCoin minimum funds')
        if entry.get('enableTrading') is not True:
            raise CatalogExclusionError('unavailable', 'Unavailable KuCoin pair')
        maximum = positive(entry.get('baseMaxSize'))
        funds = entry['minFunds']
        minimum = positive(funds) if funds is not None else None
        quote_min = positive(entry.get('quoteMinSize'))
        return s.Instrument(
            **cls.pair(entry, 'symbol', 'baseCurrency', 'quoteCurrency'),
            price_tick=positive(entry.get('priceIncrement')),
            step=positive(entry.get('baseIncrement')),
            minimum=positive(entry.get('baseMinSize')),
            market_max=maximum,
            limit_max=maximum,
            quote_step=positive(entry.get('quoteIncrement')),
            min_notional=minimum,
            order_rule_gap='minFunds' if minimum is None else None,
            market_min_notional=quote_min if minimum is None else max(minimum, quote_min),
            market_max_notional=positive(entry.get('quoteMaxSize')),
        )

    async def ticker(self, symbol: str) -> Row:
        data = row(await public('/api/v1/market/orderbook/level1', spot=True, symbol=symbol))
        if data.get('symbol', symbol) != symbol:
            raise ValueError('KuCoin spot ticker mismatch')
        return {'lastPrice': text(data.get('price')), **fields(data, 'bestBid bestAsk time')}

    async def bars(self, req: m.GetCandles) -> list[Row]:
        return await market.candles(req, spot=True)

    async def _book(self, req: m.GetOrderBook) -> Row:
        return await market.book(req, spot=True)

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        return await market.trades(req, spot=True)

    async def balance(self, asset: str | None) -> list[Row]:
        params = {'currency': asset.upper()} if asset else {}
        items = rows(await self.api.get('/api/v1/accounts', type='trade', **params))
        return [
            {'asset': text(i.get('currency')), **fields(i, 'balance available holds')}
            for i in items
            if i.get('type') == 'trade' and (not asset or i.get('currency') == asset.upper())
        ]

    async def bills(self, asset: str) -> Row:
        path = '/api/v1/hf/accounts/ledgers'
        archive = records.Ledger(asset, path, 'createdAt')
        query: Row = {
            'currency': asset,
            'startAt': archive.start,
            'endAt': archive.end - 1,
            'limit': 100,
        }

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            if cursor:
                query['lastId'] = cursor
            entries = rows(await self.api.get(path, **query))
            if len(entries) > 100:
                raise ValueError('Oversized KuCoin ledger page')
            for item in entries:
                current = records.reference(item, 'id')
                if (
                    not current.isascii()
                    or not current.isdigit()
                    or int(current) <= 0
                    or (cursor and int(current) >= int(cursor))
                ):
                    raise ValueError('Invalid KuCoin ledger cursor')
                cursor = current
            return entries, cursor if len(entries) == 100 else None

        async for entries in records.pages(page):
            for item in entries:
                if item.get('accountType') != 'TRADE_HF' or item.get('direction') not in (
                    'in',
                    'out',
                ):
                    raise ValueError('Unexpected KuCoin ledger scope')
                archive.entry(
                    item,
                    asset='currency',
                    key='id',
                    value='amount',
                    kind='bizType',
                    extra='direction fee tax balance',
                )
        return archive.summary(
            'TRADE_HF',
            'HF account only. Read amount with direction. The oldest events may be clipped to seven days.',
        )

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        path = ORDERS + '/done'
        archive = records.OrderHistory(symbol, path, 'lastUpdatedAt', window)

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            params: Row = {
                'symbol': symbol,
                'startAt': archive.start,
                'endAt': archive.end - 1,
                'limit': 100,
            }
            if cursor:
                params['lastId'] = cursor
            data = row(await self.api.get(path, **params))
            items = rows(data.get('items'))
            if len(items) > 100:
                raise ValueError('Oversized KuCoin order page')
            if len(items) < 100:
                return items, None
            # HF done uses a numeric cursor independent of the exchange order ID.
            token = records.reference(data, 'lastId')
            if not token.isascii() or not token.isdigit() or int(token) <= 0:
                raise ValueError('Invalid KuCoin done cursor')
            return items, token

        async for items in records.pages(page):
            for item in records.scoped(items, symbol):
                if item.get('active') is not False or item.get('tradeType') != 'TRADE':
                    raise ValueError('Unexpected KuCoin closed spot order')
                archive.add(normalize(item, symbol))
        return archive.report() | {
            'scope': 'completed',
            'warning': 'Closed orders by update time. Cancellations are retained for two days and fills for seven. Check active orders separately.',
        }

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        path = '/api/v1/hf/fills'
        archive = records.FillHistory(symbol, path, 'createdAt', window)

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            params: Row = {
                'symbol': symbol,
                'startAt': archive.start,
                'endAt': archive.end - 1,
                'limit': 100,
            }
            if cursor:
                params['lastId'] = cursor
            data = row(await self.api.get(path, **params))
            items = rows(data.get('items'))
            if len(items) > 100:
                raise ValueError('Oversized KuCoin trade page')
            if len(items) < 100:
                return items, None
            last = identifier(records.reference(data, 'lastId'))
            if last != records.reference(items[-1], 'id'):
                raise ValueError('Mismatched KuCoin HF cursor')
            return items, last

        async for items in records.pages(page):
            for item in items:
                archive.add(fill(item, symbol))
        return archive.report() | {
            'retentionWarning': 'The venue can clip the oldest fills to its rolling seven-day window.'
        }

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        if isinstance(req, m.GetFills):
            page = row(await self.api.get('/api/v1/hf/fills', symbol=req.symbol, limit=req.limit))
            return [fill(i, req.symbol) for i in rows(page.get('items'))]
        if isinstance(req, m.GetOrder):
            key = req.order_id or 'client-order/' + text(req.client_id)
            data = [row(await self.api.get(ORDERS + '/' + key, symbol=req.symbol))]
        else:
            data = rows(await self.api.get(ORDERS + '/active', symbol=req.symbol))
        return [
            normalize(item, req.symbol)
            for item in records.scoped(data, req.symbol)[: getattr(req, 'limit', 1)]
        ]

    def algo_kind(self, req: s.PlaceAlgoOrder) -> str:
        return 'oco' if req.bracket else 'stop'

    def algo_payload(self, req: s.PlaceAlgoOrder, client: str) -> Row:
        if req.bracket:
            if len(req.bracket) != 3:
                raise ValueError('KuCoin needs a priced stop')
            price, stop, limit = req.bracket
            return {
                'symbol': req.symbol,
                'clientOid': client,
                'tradeType': 'TRADE',
                'side': req.side,
                'size': req.quantity,
                'price': price,
                'stopPrice': stop,
                'limitPrice': limit,
            }
        (leg,) = req.legs()
        order: Row = {
            'clientOid': client,
            'symbol': req.symbol,
            'tradeType': 'TRADE',
            'side': req.side,
            'size': req.quantity,
            'type': 'limit' if leg.limit else 'market',
            'stopPrice': leg.trigger,
            'stop': 'entry' if leg.above else 'loss',
        }
        if leg.limit:
            order.update(price=leg.limit, timeInForce='GTC')
        return order

    async def place_algo(self, req: s.PlaceAlgoOrder, payload: Row, client: str) -> Ack:
        return await self.api.write(
            Call(OCO if req.bracket else STOPS, method='POST', payload=payload),
            req.symbol,
            client=client,
        )

    async def algo_orders(self, req: s.AlgoQuery) -> list[Row]:
        paired = req.algo_type == 'oco'
        if isinstance(req, s.GetOpenAlgoOrders):
            page = row(
                await self.api.get(
                    '/api/v3/oco/orders' if paired else STOPS,
                    symbol=req.symbol,
                    currentPage=1,
                    pageSize=req.limit,
                    **({} if paired else {'tradeType': 'TRADE'}),
                )
            )
            items = rows(page.get('items'))
            total = page.get('totalNum')
            if (
                type(page.get('currentPage')) is not int
                or page['currentPage'] != 1
                or type(page.get('pageSize')) is not int
                or page['pageSize'] != req.limit
                or type(total) is not int
                or len(items) != min(req.limit, total)
            ):
                raise ValueError('Incomplete KuCoin strategy page')
        elif paired:
            return [await oco_detail(self.api, req)]
        elif req.algo_id:
            items = [row(await self.api.get(STOPS + '/' + req.algo_id))]
        else:
            items = rows(
                await self.api.get(
                    STOPS + '/queryOrderByClientOid',
                    symbol=req.symbol,
                    clientOid=req.algo_client_id,
                )
            )
        mapper = oco_record if paired else stop_record
        return [mapper(item, req.symbol) for item in records.scoped(items, req.symbol)]

    async def cancel_algo(self, req: s.CancelAlgoOrder, current: Row) -> Ack:
        paired = req.algo_type == 'oco'
        expected = [item['id'] for item in rows(current['orders'])] if paired else [req.algo_id]
        call = Call((OCO if paired else STOPS) + '/' + req.algo_id, method='DELETE')
        status, raw = await call.send(self.api.origin, self.api.sign)
        reply = row(raw)
        if status != 200 or reply.get('code') != '200000':
            return rejection(status, reply.get('code'))
        data = row(reply.get('data'))
        canceled = data.get('cancelledOrderIds')
        if (
            not isinstance(canceled, list)
            or len(canceled) != len(expected)
            or set(canceled) != set(expected)
            or data.get('symbol', req.symbol) != req.symbol
        ):
            return Ack()
        return Ack('accepted', req.algo_id, '200000')

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        data: Row = {
            'type': req.order_type,
            'clientOid': client,
            'symbol': req.symbol,
            'side': req.side,
            'size' if req.unit == 'base' else 'funds': req.quantity,
        }
        if req.price:
            data.update(price=req.price, timeInForce=req.tif.upper(), postOnly=req.post_only)
        return data

    async def place(self, req: s.PlaceOrder, payload: Row, client: str) -> Ack:
        return await self.api.write(
            Call(ORDERS, method='POST', payload=payload), req.symbol, client=client
        )

    def limit_terms(self, current: Row) -> tuple[str, bool]:
        if current.get('type') != 'limit' or current.get('tradeType') != 'TRADE':
            raise ValueError('Expected a KuCoin cash limit')
        return text(current.get('price')), current.get('postOnly') is True

    def replacement_client(self, _payload: Row, current: Row | None) -> str | None:
        return text(current.get('clOrdId')) if current else None

    def amendment(self, req: s.AmendOrder, _current: Row | None) -> Row:
        payload: Row = {'symbol': req.symbol, 'orderId': req.order_id}
        if req.price is not None:
            payload['newPrice'] = req.price
        if req.quantity is not None:
            payload['newSize'] = req.quantity
        return payload

    async def replace(self, req: s.AmendOrder, payload: Row, client: str) -> Ack:
        call = Call(ORDERS + '/alter', method='POST', payload=payload)
        status, raw = await call.send(self.api.origin, self.api.sign)
        reply = row(raw)
        if status != 200 or reply.get('code') != '200000':
            return Ack()
        data = row(reply.get('data'))
        if data.get('clientOid') != client or data.get('symbol', req.symbol) != req.symbol:
            return Ack()
        return Ack('accepted', identifier(text(data.get('newOrderId'))), '200000')

    async def submit_batch(
        self, req: s.Batch, legs: list[OrderRef], bodies: list[Row]
    ) -> list[Ack]:
        call = Call(ORDERS + '/multi', method='POST', payload={'orderList': bodies})
        status, raw = await call.send(self.api.origin, self.api.sign)
        reply = row(raw)
        if status != 200 or reply.get('code') != '200000':
            return []
        results: dict[str, Ack] = {}
        anonymous = 0
        for item in rows(reply.get('data')):
            if item.get('symbol', req.symbol) != req.symbol:
                return []
            if (
                item.get('success') is False
                and not item.get('orderId')
                and not item.get('clientOid')
            ):
                anonymous += 1
                continue
            client = text(item.get('clientOid'))
            if client in results:
                return []
            if item.get('success') is True and not item.get('failMsg'):
                results[client] = Ack('accepted', identifier(text(item.get('orderId'))))
            elif item.get('success') is False and not item.get('orderId'):
                results[client] = Ack('rejected')
            else:
                return []
        return batch.identify(legs, results, anonymous=anonymous)

    async def cancel_pair(self, req: m.CancelAllOrders, _observed: set[str]) -> str:
        call = Call(ORDERS, {'symbol': req.symbol}, method='DELETE')
        status, raw = await call.send(self.api.origin, self.api.sign)
        reply = row(raw)
        if status == 200 and reply.get('code') == '200000' and reply.get('data') == 'success':
            return 'accepted'
        return 'unknown'

    async def cancel(self, symbol: str, oid: str) -> Ack:
        return await self.api.write(
            Call(ORDERS + '/' + oid, {'symbol': symbol}, method='DELETE'), symbol, oid=oid
        )


def normalize(item: Row, symbol: str) -> Row:
    state = status(item)
    quote = item.get('type') == 'market' and not number(item.get('size'))
    return records.order(
        item | {'status': state},
        symbol,
        key='id',
        client='clientOid',
        status='status',
        quantity='funds' if quote else 'size',
        unit='quote' if quote else 'base',
        filled='dealSize',
        states={state: state},
        validate=identifier,
        extra='price type dealFunds fee feeCurrency createdAt updatedAt lastUpdatedAt postOnly tradeType',
    )


def positive_amount(value: str) -> bool:
    # Strategy records include fixed 20-decimal padding.
    if not re.fullmatch(r'[0-9]{1,18}(?:\.[0-9]{1,24})?', value):
        raise ValueError('Invalid KuCoin amount')
    return bool(value.strip('0.'))


def stop_record(item: Row, symbol: str) -> Row:
    if (
        item.get('tradeType') != 'TRADE'
        or item.get('side') not in ('buy', 'sell')
        or item.get('stop') not in ('entry', 'loss')
    ):
        raise ValueError('Expected one KuCoin cash trigger')
    status = text(item.get('status'))
    if not positive_amount(text(item.get('stopPrice'))):
        raise ValueError('Missing KuCoin trigger')
    live = status == 'NEW' and item.get('stopTriggerTime') in (None, 0, '0')
    size = text(item.get('size') or '0')
    base = positive_amount(size)
    if not base and not positive_amount(text(item.get('funds'))):
        raise ValueError('Expected native order amount')
    return {
        'instId': symbol,
        'algoId': identifier(text(item.get('id'))),
        'algoClOrdId': identifier(text(item.get('clientOid'))) if item.get('clientOid') else None,
        'algoType': 'stop',
        'state': 'live'
        if live
        else 'triggered'
        if status == 'TRIGGERED'
        else 'canceled'
        if status in ('CANCELLED', 'CANCELED')
        else 'unknown',
        'nativeStatus': status,
        'triggerDirection': 'up' if item['stop'] == 'entry' else 'down',
        'quantityUnit': 'base' if base else 'quote',
        **fields(item, 'side size funds price type stopPrice stopTriggerTime orderTime orderId'),
    }


def oco_record(item: Row, symbol: str) -> Row:
    if item.get('symbol') != symbol or item.get('tradeType', 'TRADE') != 'TRADE':
        raise ValueError('Expected a KuCoin spot OCO')
    status = text(item.get('status'))
    return {
        'instId': symbol,
        'algoType': 'oco',
        'algoId': identifier(text(item.get('orderId'))),
        'algoClOrdId': identifier(text(item.get('clientOid'))) if item.get('clientOid') else None,
        'state': 'live' if status == 'NEW' else 'unknown',
        'nativeStatus': status,
        **fields(item, 'orderTime'),
    }


async def oco_detail(api: Client, req: s.GetAlgoOrder) -> Row:
    oid = req.algo_id
    if not oid:
        lookup = await api.get('/api/v3/oco/client-order/' + text(req.algo_client_id))
        match = oco_record(row(lookup), req.symbol)
        if match.get('algoClOrdId') != req.algo_client_id:
            raise ValueError('Incorrect KuCoin OCO client ID')
        oid = text(match['algoId'])
    entry = row(await api.get(OCO + '/details/' + oid))
    result = oco_record(entry, req.symbol)
    legs = records.scoped(rows(entry.get('orders')), req.symbol)
    if (
        result['algoId'] != oid
        or len(legs) != 2
        or len({identifier(text(i.get('id'))) for i in legs} | {oid}) != 3
    ):
        raise ValueError('Expected both KuCoin OCO members')
    if legs[0].get('side') not in ('buy', 'sell') or legs[0].get('side') != legs[1].get('side'):
        raise ValueError('Contradictory KuCoin OCO sides')
    for leg in legs:
        if leg.get('tradeType', 'TRADE') != 'TRADE' or not positive_amount(text(leg.get('size'))):
            raise ValueError('Invalid KuCoin OCO leg')
    if Decimal(text(legs[0]['size'])) != Decimal(text(legs[1]['size'])):
        raise ValueError('Contradictory KuCoin OCO quantities')
    if any(i.get('status') != 'NEW' for i in legs):
        result['state'] = 'unknown'
    result.update(
        quantityUnit='base', orders=[fields(i, 'id side size price stopPrice status') for i in legs]
    )
    return result
