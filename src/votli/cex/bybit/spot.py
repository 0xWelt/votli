"""Bybit V5 spot, restricted to unleveraged orders in the unified account."""

from asyncio import sleep

from votli import models as m
from votli.cex.bybit import market
from votli.cex.bybit.client import ORIGIN, Client, get
from votli.cex.bybit.fees import fees
from votli.cex.bybit.read import next_cursor
from votli.cex.bybit.trade import receipt, rejected
from votli.cex.candles import arrays
from votli.cex.common import Row, number, positive
from votli.cex.orders import Ack, Leg
from votli.cex.rest import Call, fields, identifier, one, row, rows, text
from votli.cex.spot import models as s
from votli.cex.spot import records
from votli.cex.spot.base import Spot, supported


STATES = {
    'New': 'live',
    'PartiallyFilled': 'partially_filled',
    'Filled': 'filled',
    'Cancelled': 'canceled',
    'PartiallyFilledCanceled': 'canceled',
    'Rejected': 'rejected',
    'Deactivated': 'canceled',
}


def spot(page: Row) -> list[Row]:
    if page.get('category') != 'spot':
        raise ValueError('Unexpected Bybit category')
    return rows(page.get('list'))


def fill(item: Row, symbol: str) -> Row:
    return records.fill(
        item,
        symbol,
        trade='execId',
        price='execPrice',
        qty='execQty',
        side=text(item.get('side')),
        validate=identifier,
        extra='execTime execFee feeCurrency execValue execType isLeverage',
    )


def normalize(item: Row, symbol: str) -> Row:
    if item.get('isLeverage') != '0':
        raise ValueError('Expected a Bybit cash order')
    unit = (
        {'baseCoin': 'base', 'quoteCoin': 'quote'}.get(str(item.get('marketUnit')))
        if item.get('orderType') == 'Market'
        else 'base'
    )
    return records.order(
        item,
        symbol,
        client='orderLinkId',
        status='orderStatus',
        quantity='qty',
        filled='cumExecQty',
        states=STATES,
        validate=identifier,
        unit=unit,
        extra='price orderType timeInForce marketUnit cumExecValue avgPrice createdTime updatedTime '
        'takeProfit stopLoss tpLimitPrice slLimitPrice tpOrderType slOrderType',
    )


class BybitSpot(Spot):
    name = 'bybit'
    fill_warning = 'Spot executions can include margin trades. Match the order ID and verify isLeverage separately.'
    _fees = staticmethod(fees)
    capabilities = supported(
        batch_protection=True,
        exits=('market', 'limit'),
        algo_types=('tpslOrder',),
        algo_client=True,
        attached='market-or-limit',
        fill_history=True,
        order_history=True,
        bills=True,
        amend='partial',
        batch_limit=10,
        amend_batch_limit=10,
        cancel_limit=10,
        recent_trades_limit=60,
        book_limit=1000,
        intervals=market.INTERVALS,
        limit=1000,
        buy=('base', 'quote'),
        sell=('base', 'quote'),
    )
    validate_id = staticmethod(identifier)
    api: Client

    def authorize(self) -> None:
        self.api = Client()

    async def catalog(self, symbol: str | None) -> list[Row]:
        page = await get(
            Call(
                '/v5/market/instruments-info',
                {'category': 'spot', **({'symbol': symbol} if symbol else {})},
            )
        )
        if page.get('nextPageCursor'):
            raise ValueError('Incomplete Bybit spot instruments')
        return spot(page)

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        if entry.get('status') != 'Trading':
            raise ValueError('Not a live spot pair')
        lot = row(entry.get('lotSizeFilter'))
        step = positive(lot.get('basePrecision'))
        minimum = positive(lot.get('minOrderAmt'))
        return s.Instrument(
            **cls.pair(entry, 'symbol', 'baseCoin', 'quoteCoin'),
            price_tick=positive(row(entry.get('priceFilter')).get('tickSize')),
            step=step,
            minimum=step,
            limit_max=positive(lot.get('maxLimitOrderQty')),
            maker_max=s.optional(lot.get('postOnlyMaxLimitOrderSize')),
            market_max=positive(lot.get('maxMarketOrderQty')),
            quote_step=positive(lot.get('quotePrecision')),
            min_notional=minimum,
            market_min_notional=minimum,
        )

    async def ticker(self, symbol: str) -> Row:
        page = await get(Call('/v5/market/tickers', {'symbol': symbol, 'category': 'spot'}))
        return fields(one(records.scoped(spot(page), symbol)), 'lastPrice bid1Price ask1Price')

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        return await market.trades(req, spot=True)

    async def _book(self, req: m.GetOrderBook) -> Row:
        return await market.book(req, spot=True)

    async def bars(self, req: m.GetCandles) -> list[Row]:
        page = await get(
            Call(
                '/v5/market/kline',
                {
                    'symbol': req.symbol,
                    'category': 'spot',
                    'interval': market.INTERVALS[req.interval],
                    'limit': req.limit,
                },
            )
        )
        if page.get('category') != 'spot' or page.get('symbol') != req.symbol:
            raise ValueError('Unexpected spot candle instrument')
        return arrays(page.get('list'))

    async def balance(self, asset: str | None) -> list[Row]:
        result = await self.api.get(
            'account/wallet-balance', accountType='UNIFIED', **({'coin': asset} if asset else {})
        )
        account = one(rows(result.get('list')))
        if account.get('accountType') != 'UNIFIED':
            raise ValueError('Wrong Bybit account')
        return [
            fields(i, 'walletBalance locked spotBorrow') | {'asset': i.get('coin')}
            for i in rows(account.get('coin'))
        ]

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        params: Row = {'category': 'spot', 'symbol': req.symbol}
        if isinstance(req, m.GetFills):
            page = await self.api.get('execution/list', **params, limit=req.limit)
            return [fill(i, req.symbol) for i in records.scoped(spot(page), req.symbol)]
        params['orderFilter'] = 'Order'
        if isinstance(req, m.GetOrder):
            params.update(
                {'orderId': req.order_id} if req.order_id else {'orderLinkId': req.client_id}
            )
        else:
            params.update(openOnly=0, limit=req.limit)
        page = await self.api.get('order/realtime', **params)
        data = records.scoped(spot(page), req.symbol)
        if isinstance(req, m.GetOrder) and not data:
            data = records.scoped(spot(await self.api.get('order/history', **params)), req.symbol)
        return [normalize(item, req.symbol) for item in data]

    async def bills(self, asset: str) -> Row:
        path = 'account/transaction-log'
        archive = records.Ledger(asset, '/v5/' + path, 'transactionTime')
        query: Row = {
            'accountType': 'UNIFIED',
            'category': 'spot',
            'currency': asset,
            'startTime': archive.start,
            'endTime': archive.end - 1,
            'limit': 50,
        }
        seen: set[str] = set()

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            if cursor:
                query['cursor'] = cursor
            result = await self.api.get(path, **query)
            items = rows(result.get('list'))
            if len(items) > 50:
                raise ValueError('Oversized Bybit transaction page')
            return items, next_cursor(result, seen) or None

        async for items in records.pages(page):
            for item in items:
                if item.get('category') != 'spot':
                    raise ValueError('Unexpected Bybit transaction category')
                archive.entry(
                    item,
                    asset='currency',
                    key='id',
                    value='change',
                    kind='type',
                    extra='category symbol side cashFlow cashBalance fee feeRate tradeId orderId qty bonusChange',
                )
        return archive.summary(
            'UNIFIED/spot',
            'Only spot-category changes. Positive fees represent expenses. Confirm funding mode on the order.',
        )

    async def order_history(self, symbol: str) -> Row:
        path = 'order/history'
        archive = records.OrderHistory(symbol, '/v5/' + path, 'createdTime')
        params: Row = {
            'category': 'spot',
            'symbol': symbol,
            'orderFilter': 'Order',
            'startTime': archive.start,
            'endTime': archive.end - 1,
            'limit': 50,
        }
        seen: set[str] = set()
        excluded = 0
        for _ in range(256):
            page = await self.api.get(path, **params)
            items = records.scoped(spot(page), symbol)
            if len(items) > 50:
                raise ValueError('Oversized Bybit order page')
            for item in items:
                if item.get('isLeverage') == '1':
                    excluded += 1
                    continue
                archive.add(normalize(item, symbol))
            cursor = next_cursor(page, seen)
            if not cursor:
                return archive.report() | {
                    'scope': 'Order',
                    'excluded': excluded,
                    'warning': 'Margin orders excluded. Order history can lag. Check realtime orders for current status.',
                }
            params['cursor'] = cursor
            await sleep(0.1)
        raise ValueError('Incomplete Bybit spot order history')

    async def fill_history(self, symbol: str) -> Row:
        path = 'execution/list'
        archive = records.FillHistory(symbol, '/v5/' + path, 'execTime')
        params: Row = {
            'category': 'spot',
            'symbol': symbol,
            'startTime': archive.start,
            'endTime': archive.end - 1,
            'limit': 100,
        }
        seen: set[str] = set()
        for _ in range(100):
            page = await self.api.get(path, **params)
            items = records.scoped(spot(page), symbol)
            if len(items) > 100:
                raise ValueError('Oversized Bybit execution page')
            for item in items:
                text(item.get('execType'))
                text(item.get('feeCurrency'))
                number(text(item.get('execFee')).removeprefix('-'))
                archive.add(fill(item, symbol))
            cursor = next_cursor(page, seen)
            if not cursor:
                return archive.report()
            params['cursor'] = cursor
            await sleep(0.1)
        raise ValueError('Bybit execution history page limit reached')

    def algo_kind(self, _req: s.PlaceAlgoOrder) -> str:
        return 'tpslOrder'

    def algo_payload(self, req: s.PlaceAlgoOrder, client: str) -> Row:
        (leg,) = req.legs()
        payload: Row = {
            'category': 'spot',
            'orderFilter': 'tpslOrder',
            'isLeverage': 0,
            'side': req.side.title(),
            'symbol': req.symbol,
            'qty': req.quantity,
            'triggerPrice': leg.trigger,
            'orderLinkId': client,
        }
        if leg.limit is not None:
            payload.update(orderType='Limit', price=leg.limit, timeInForce='GTC')
        else:
            payload.update(orderType='Market', marketUnit='baseCoin')
        return payload

    async def place_algo(self, _req: s.PlaceAlgoOrder, payload: Row, client: str) -> Ack:
        return await self.submit('create', payload, Leg(client_id=client))

    async def cancel_algo(self, req: s.CancelAlgoOrder, _current: Row) -> Ack:
        return await self.submit(
            'cancel',
            {
                'category': 'spot',
                'orderFilter': req.algo_type,
                'symbol': req.symbol,
                'orderId': req.algo_id,
            },
            Leg(order_id=req.algo_id),
        )

    async def algo_orders(self, req: s.AlgoQuery) -> list[Row]:
        params: Row = {'category': 'spot', 'symbol': req.symbol, 'orderFilter': req.algo_type}
        if isinstance(req, s.GetOpenAlgoOrders):
            params.update(openOnly=0, limit=req.limit)
        else:
            params.update(
                {'orderId': req.algo_id} if req.algo_id else {'orderLinkId': req.algo_client_id}
            )
        items = spot(await self.api.get('order/realtime', **params))
        if not items and isinstance(req, s.GetAlgoOrder):
            items = spot(await self.api.get('order/history', **params))
        return [cash_stop(item, req.symbol) for item in records.scoped(items, req.symbol)]

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        data: Row = {
            'category': 'spot',
            'symbol': req.symbol,
            'side': req.side.title(),
            'qty': req.quantity,
            'orderType': req.order_type.title(),
            'orderLinkId': client,
            'isLeverage': 0,
            'orderFilter': 'Order',
        }
        if req.order_type == 'market':
            data['marketUnit'] = req.unit + 'Coin'
        else:
            data.update(
                price=req.price, timeInForce='PostOnly' if req.post_only else req.tif.upper()
            )
        for key, field, trigger, limit in (
            ('tp', 'takeProfit', req.tp, req.tp_limit),
            ('sl', 'stopLoss', req.sl, req.sl_limit),
        ):
            if trigger is not None:
                data[field] = trigger
                data[key + 'OrderType'] = 'Market' if limit is None else 'Limit'
                if limit is not None:
                    data[key + 'LimitPrice'] = limit
        return data

    async def submit(self, path: str, payload: Row, leg: Leg) -> Ack:
        status, raw = await Call('/v5/order/' + path, method='POST', payload=payload).send(
            ORIGIN, self.api.sign
        )
        data = row(raw)
        code = data.get('retCode')
        if status != 200 or type(code) is not int or code != 0:
            return rejected(code) if status < 500 else Ack()
        result = row(data.get('result'))
        if (
            result.get('category', 'spot') != 'spot'
            or result.get('symbol', payload['symbol']) != payload['symbol']
        ):
            return Ack()
        oid = identifier(text(result.get('orderId')))
        if (leg.order_id and oid != leg.order_id) or (
            leg.client_id and result.get('orderLinkId') != leg.client_id
        ):
            return Ack()
        return Ack('accepted', oid, '0')

    async def place(self, _req: s.PlaceOrder, payload: Row, client: str) -> Ack:
        return await self.submit('create', payload, Leg(client_id=client))

    def limit_terms(self, current: Row) -> tuple[str, bool]:
        if current.get('orderType') != 'Limit' or current.get('timeInForce') not in (
            'GTC',
            'PostOnly',
        ):
            raise ValueError('Expected an ordinary Bybit limit')
        return text(current.get('price')), current.get('timeInForce') == 'PostOnly'

    def amendment(self, req: s.AmendOrder, _current: Row | None) -> Row:
        body: Row = {'category': 'spot', 'symbol': req.symbol, 'orderId': req.order_id}
        if req.price is not None:
            body['price'] = req.price
        if req.quantity is not None:
            body['qty'] = req.quantity
        return body

    async def amend(self, req: s.AmendOrder, payload: Row) -> Ack:
        return await self.submit('amend', payload, Leg(order_id=req.order_id))

    async def submit_batch(self, req: s.Batch, legs: list[Leg], bodies: list[Row]) -> list[Ack]:
        action = (
            'create'
            if isinstance(req, s.PlaceBatchOrders)
            else 'amend'
            if isinstance(req, s.AmendBatchOrders)
            else 'cancel'
        )
        entries = [{k: v for k, v in body.items() if k != 'category'} for body in bodies]
        call = Call(
            '/v5/order/' + action + '-batch',
            method='POST',
            payload={'category': 'spot', 'request': entries},
        )
        status, raw = await call.send(ORIGIN, self.api.sign)
        data = row(raw)
        code = data.get('retCode')
        if status != 200 or type(code) is not int or code != 0:
            return [rejected(code)] * len(legs) if status < 500 and not data.get('result') else []
        result = row(data.get('result'))
        items = rows(result.get('list'))
        details = rows(row(data.get('retExtInfo')).get('list'))
        if (
            result.get('category', 'spot') != 'spot'
            or len(items) != len(legs)
            or len(details) != len(items)
        ):
            return []
        return [
            receipt(leg, item, detail.get('code'), req.symbol, product='spot')
            for leg, item, detail in zip(legs, items, details, strict=True)
        ]

    async def cancel(self, symbol: str, oid: str) -> Ack:
        return await self.submit(
            'cancel',
            {'category': 'spot', 'symbol': symbol, 'orderId': oid, 'orderFilter': 'Order'},
            Leg(order_id=oid),
        )


def cash_stop(item: Row, symbol: str) -> Row:
    if item.get('stopOrderType') != 'tpslOrder':
        raise ValueError('Expected a Bybit spot TP/SL order')
    data = normalize(item, symbol)
    positive(item.get('triggerPrice'))
    # NEW refers to an active child. Never send a conditional cancellation against it.
    states = {'Untriggered': 'live', 'Triggered': 'triggered', 'New': 'triggered'}
    data['algoId'] = data.pop('ordId')
    data['algoClOrdId'] = data.pop('clOrdId', None)
    return data | {
        'algoType': 'tpslOrder',
        'state': states.get(text(item.get('orderStatus')), data['state']),
        **fields(item, 'triggerDirection triggerPrice stopOrderType'),
    }
