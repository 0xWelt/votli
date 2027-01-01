"""Bitget Classic spot. No mix productType, margin fields or implicit market conversions."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import Call, fields, one, row, rows, text
from votli.core.values import epoch_ms, positive
from votli.exchanges.bitget import market
from votli.exchanges.bitget.client import NETWORK, ORIGIN, Client, get
from votli.exchanges.bitget.fees import fees
from votli.exchanges.bitget.trade import correlate, reject
from votli.products.market.candles import arrays
from votli.products.market.catalog import CatalogExclusionError
from votli.products.receipts import Ack, OrderRef, order_id
from votli.products.spot import batch, records
from votli.products.spot import models as s
from votli.products.spot.base import Spot, supported


if TYPE_CHECKING:
    from votli.core.values import Row


PREFIX = '/api/v2/spot/'
INTERVALS = {
    '1m': '1min',
    '3m': '3min',
    '5m': '5min',
    '15m': '15min',
    '30m': '30min',
    '1h': '1h',
    '4h': '4h',
    '6h': '6Hutc',
    '12h': '12Hutc',
    '1d': '1Dutc',
    '1w': '1Wutc',
}
STATES = {
    'live': 'live',
    'new': 'live',
    'partially_filled': 'partially_filled',
    'filled': 'filled',
    'cancelled': 'canceled',
}


def fill(item: Row, symbol: str) -> Row:
    if text(item.get('symbol')).upper() != symbol:
        raise ValueError('Unexpected Bitget fill symbol')
    data = records.fill(
        item,
        symbol,
        trade='tradeId',
        price='priceAvg',
        qty='size',
        side=text(item.get('side')),
        extra='amount cTime uTime tradeScope',
    )
    if item.get('feeDetail') is not None:
        data['feeDetail'] = fields(
            row(item['feeDetail']), 'feeCoin totalFee deduction totalDeductionFee'
        )
    return data


class BitgetSpot(Spot):
    name = 'bitget'
    order_retention_days = 90
    fill_retention_days = 90
    network_scope = NETWORK
    batch_read_delay = 0.11
    _fees = staticmethod(fees)
    capabilities = supported(
        order_client_input=True,
        exits=('market', 'limit'),
        algo_types=('plan',),
        algo_client=True,
        attached='limit',
        attached_buy=('quote',),
        attached_sell=('base',),
        fill_history=True,
        order_history=True,
        cancel_all_kinds=('all',),
        amend='both',
        replaces=True,
        batch_limit=50,
        amend_batch_limit=50,
        cancel_limit=50,
        bills=True,
        recent_trades_limit=100,
        book_limit=150,
        intervals=INTERVALS,
        limit=1000,
        buy=('quote',),
        sell=('base',),
    )
    api: Client

    def authorize(self) -> None:
        self.api = Client()

    async def catalog(self, symbol: str | None) -> list[Row]:
        return rows(
            await get(Call(PREFIX + 'public/symbols', {'symbol': symbol} if symbol else {}))
        )

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        if entry.get('status') != 'online':
            raise CatalogExclusionError('unavailable', 'Inactive Bitget spot pair')
        step = s.precision(entry.get('quantityPrecision'))
        minimum = (
            s.optional(entry.get('minTradeUSDT')) if entry.get('quoteCoin') == 'USDT' else None
        )
        return s.Instrument(
            **cls.pair(entry, 'symbol', 'baseCoin', 'quoteCoin'),
            price_tick=s.precision(entry.get('pricePrecision')),
            step=step,
            minimum=step,
            quote_step=s.precision(entry.get('quotePrecision')),
            min_notional=minimum,
            market_min_notional=minimum,
        )

    async def ticker(self, symbol: str) -> Row:
        item = one(
            records.scoped(
                rows(await get(Call(PREFIX + 'market/tickers', {'symbol': symbol}))), symbol
            )
        )
        return fields(item, 'bidPr askPr ts') | {'lastPrice': item.get('lastPr')}

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        return await market.trades(req, spot=True)

    async def _book(self, req: m.GetOrderBook) -> Row:
        return await market.book(req, spot=True)

    async def bars(self, req: m.GetCandles) -> list[Row]:
        return arrays(
            await get(
                Call(
                    PREFIX + 'market/candles',
                    {
                        'symbol': req.symbol,
                        'granularity': INTERVALS[req.interval],
                        'limit': req.limit,
                    },
                )
            )
        )

    async def balance(self, asset: str | None) -> list[Row]:
        items = rows(
            await get(Call(PREFIX + 'account/assets', {'coin': asset} if asset else {}), self.api)
        )
        return [
            fields(i, 'available frozen locked limitAvailable') | {'asset': text(i.get('coin'))}
            for i in items
        ]

    async def bills(self, asset: str) -> Row:
        path = PREFIX + 'account/bills'
        archive = records.Ledger(asset, path, 'cTime')
        query: Row = {
            'coin': asset,
            'startTime': archive.start - 1,
            'endTime': archive.end,
            'limit': 500,
        }

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            if cursor:
                query['idLessThan'] = cursor
            items = rows(await get(Call(path, query), self.api))
            ids = [int(order_id(records.reference(i, 'billId'))) for i in items]
            if (
                len(items) > 500
                or len(set(ids)) != len(ids)
                or (cursor and any(i >= int(cursor) for i in ids))
            ):
                raise ValueError('Invalid Bitget billing page')
            return items, str(min(ids)) if len(items) == 500 else None

        async for items in records.pages(page):
            for item in items:
                if text(item.get('coin')).upper() != asset:
                    raise ValueError('Unexpected Bitget bill currency')
                if epoch_ms(item.get('cTime')) in (archive.start - 1, archive.end):
                    continue
                archive.entry(
                    item,
                    asset='coin',
                    key='billId',
                    value='size',
                    kind='businessType',
                    extra='bizOrderId groupType balance fees',
                )
        return archive.summary(
            'spot/account',
            'Account bills include non-trade changes. Inspect businessType before interpreting size and fees.',
        )

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        path = PREFIX + 'trade/history-orders'
        archive = records.OrderHistory(symbol, path, 'createdMs', window)
        await self._collect(archive)
        return archive.report() | {
            'scope': 'normal',
            'warning': 'Normal orders only. Confirm market sell sizes via order detail. Check open and conditional orders separately.',
        }

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.FillHistory(symbol, PREFIX + 'trade/fills', 'createdMs', window)
        await self._collect(archive)
        return archive.report()

    async def _collect(self, archive: records.OrderHistory | records.FillHistory) -> None:
        field = 'orderId' if isinstance(archive, records.OrderHistory) else 'tradeId'
        symbol = archive.symbol

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            params: Row = {
                'symbol': symbol,
                'startTime': archive.start,
                'endTime': archive.end - 1,
                'limit': 100,
            }
            if field == 'orderId':
                params['tpslType'] = 'normal'
            if cursor:
                params['idLessThan'] = cursor
            items = rows(await get(Call(archive.source, params), self.api))
            ids = [int(order_id(records.reference(i, field))) for i in items]
            if (
                len(items) > 100
                or len(set(ids)) != len(ids)
                or (cursor and any(i >= int(cursor) for i in ids))
            ):
                raise ValueError('Invalid Bitget cash page')
            return items, str(min(ids)) if len(items) == 100 else None

        async for items in records.pages(page):
            for item in items:
                record = fill(item, symbol) if field == 'tradeId' else normalize(item, symbol)
                if (
                    field == 'orderId'
                    and item.get('orderType') == 'market'
                    and item.get('side') == 'sell'
                ):
                    # History and order detail document different units for this field.
                    record['quantityUnit'] = None
                stamp = records.reference(item, 'cTime')
                record['createdMs'] = stamp + '000' if len(stamp) == 10 else stamp
                archive.add(record)

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        if isinstance(req, m.GetOrder):
            params: Row = (
                {'orderId': req.order_id} if req.order_id else {'clientOid': req.client_id}
            )
            path = 'orderInfo'
        else:
            params = {'symbol': req.symbol, 'limit': req.limit}
            path = 'fills' if isinstance(req, m.GetFills) else 'unfilled-orders'
        items = rows(await get(Call(PREFIX + 'trade/' + path, {**params}), self.api))
        if isinstance(req, m.GetFills):
            return [fill(i, req.symbol) for i in items]
        return [normalize(i, req.symbol) for i in items]

    validate_algo_id = staticmethod(order_id)

    def algo_kind(self, _req: s.PlaceAlgoOrder) -> str:
        return 'plan'

    def algo_payload(self, req: s.PlaceAlgoOrder, client: str) -> Row:
        (leg,) = req.legs()
        return {
            'symbol': req.symbol,
            'clientOid': client,
            'side': req.side,
            'size': req.quantity,
            'planType': 'amount',
            'triggerType': 'fill_price',
            'triggerPrice': leg.trigger,
            'orderType': 'limit' if leg.limit else 'market',
            **({'executePrice': leg.limit} if leg.limit else {}),
        }

    async def place_algo(self, _req: s.PlaceAlgoOrder, payload: Row, _client: str) -> Ack:
        return await self.submit('place-plan-order', payload)

    async def cancel_algo(self, req: s.CancelAlgoOrder, _current: Row) -> Ack:
        call = Call(
            PREFIX + 'trade/cancel-plan-order', method='POST', payload={'orderId': req.algo_id}
        )
        status, raw = await call.send(ORIGIN, self.api.sign)
        reply = row(raw)
        if status != 200 or reply.get('code') != '00000':
            return reject(reply.get('code')) if status < 500 else Ack()
        result = row(reply.get('data'))
        if (
            result.get('result') != 'success'
            or result.get('orderId', req.algo_id) != req.algo_id
            or result.get('symbol', req.symbol) != req.symbol
        ):
            return Ack()
        return Ack('accepted', req.algo_id, '00000')

    async def algo_orders(self, req: s.AlgoQuery) -> list[Row]:
        if isinstance(req, s.GetOpenAlgoOrders):
            return (await self.plans(req.symbol, 'current', req.limit, None))[0]
        for scope in ('current', 'history'):

            async def page(cursor: str | None, scope: str = scope) -> tuple[list[Row], str | None]:
                return await self.plans(req.symbol, scope, 100, cursor)

            async for items in records.pages(page):
                matches = [
                    item
                    for item in items
                    if (
                        item.get('algoId') == req.algo_id
                        if req.algo_id
                        else item.get('algoClOrdId') == req.algo_client_id
                    )
                ]
                if matches:
                    return [one(matches)]
        raise ValueError('No match in current and available history pages. Status is unknown.')

    async def plans(
        self, symbol: str, scope: str, limit: int, cursor: str | None
    ) -> tuple[list[Row], str | None]:
        params: Row = {'symbol': symbol, 'limit': limit}
        if cursor:
            params['idLessThan'] = cursor
        page = row(await get(Call(PREFIX + 'trade/' + scope + '-plan-order', params), self.api))
        items = records.scoped(rows(page.get('orderList')), symbol)
        ids = [int(order_id(text(item.get('orderId')))) for item in items]
        more = page.get('nextFlag')
        if (
            len(ids) > limit
            or len(set(ids)) != len(ids)
            or not isinstance(more, bool)
            or (more and len(ids) < limit)
            or (cursor and any(i >= int(cursor) for i in ids))
        ):
            raise ValueError('Inconsistent Bitget plan page')
        next_id = order_id(text(page.get('idLessThan'))) if more else None
        if next_id and int(next_id) != min(ids):
            raise ValueError('Unexpected Bitget plan cursor')
        return [plan_record(i, symbol, scope) for i in items], next_id

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        data: Row = {
            'symbol': req.symbol,
            'side': req.side,
            'orderType': req.order_type,
            'size': req.quantity,
            'clientOid': client,
        }
        if req.price is not None:
            data.update(price=req.price, force='post_only' if req.post_only else req.tif)
        if req.tp is not None:
            data.update(presetTakeProfitPrice=req.tp, executeTakeProfitPrice=req.tp_limit)
        if req.sl is not None:
            data.update(presetStopLossPrice=req.sl, executeStopLossPrice=req.sl_limit)
        return data

    async def submit(self, path: str, payload: Row) -> Ack:
        status, raw = await Call(PREFIX + 'trade/' + path, method='POST', payload=payload).send(
            ORIGIN, self.api.sign
        )
        body = row(raw)
        if status != 200 or body.get('code') != '00000':
            return reject(body.get('code')) if status < 500 else Ack()
        result = row(body.get('data'))
        if (
            any(result.get(k) != payload[k] for k in ('clientOid', 'orderId') if k in payload)
            or result.get('symbol', payload['symbol']) != payload['symbol']
        ):
            return Ack()
        return Ack('accepted', order_id(text(result.get('orderId'))), '00000')

    async def place(self, _req: s.PlaceOrder, payload: Row, _client: str) -> Ack:
        return await self.submit('place-order', payload)

    def limit_terms(self, current: Row) -> tuple[str, bool]:
        if current.get('orderType') != 'limit' or current.get('force') != 'gtc':
            raise ValueError('Expected a regular Bitget GTC limit')
        if any(
            s.optional(current.get(k)) for k in ('presetTakeProfitPrice', 'presetStopLossPrice')
        ):
            raise ValueError('Cannot preserve an attached order in this edit')
        return text(current.get('price')), False

    def replacement_client(self, payload: Row, current: Row | None) -> str:
        client = text(payload.get('newClientOid'))
        if current and current.get('clOrdId') == client:
            raise ValueError('Bitget replacement requires a new client ID')
        return client

    def amendment(self, req: s.AmendOrder, _current: Row | None) -> Row:
        return {
            'symbol': req.symbol,
            'orderId': req.order_id,
            'newClientOid': self.new_id(),
            'price': text(req.price),
            'size': text(req.quantity),
        }

    async def replace(self, req: s.AmendOrder, payload: Row, client: str) -> Ack:
        status, raw = await Call(
            PREFIX + 'trade/cancel-replace-order', method='POST', payload=payload
        ).send(ORIGIN, self.api.sign)
        reply = row(raw)
        if status != 200 or reply.get('code') != '00000':
            return Ack()
        data = row(reply.get('data'))
        if (
            data.get('success') != 'success'
            or data.get('clientOid') != client
            or data.get('symbol', req.symbol) != req.symbol
        ):
            return Ack()
        return Ack('accepted', order_id(text(data.get('orderId'))), '00000')

    async def submit_batch(
        self, req: s.Batch, legs: list[OrderRef], bodies: list[Row]
    ) -> list[Ack]:
        if isinstance(req, s.AmendBatchOrders):
            path = 'batch-cancel-replace-order'
            data: Row = {'orderList': bodies}
        else:
            path = 'batch-orders' if isinstance(req, s.PlaceBatchOrders) else 'batch-cancel-order'
            data = {
                'symbol': req.symbol,
                'batchMode': 'single',
                'orderList': [{k: v for k, v in b.items() if k != 'symbol'} for b in bodies],
            }
        status, raw = await Call(PREFIX + 'trade/' + path, method='POST', payload=data).send(
            ORIGIN, self.api.sign
        )
        reply = row(raw)
        if status != 200 or reply.get('code') != '00000':
            return []
        if isinstance(req, s.AmendBatchOrders):
            return replacements(req.symbol, legs, rows(reply.get('data')))
        return correlate(legs, row(reply.get('data')), symbol=req.symbol)

    async def cancellation_ids(self, req: m.CancelAllOrders) -> tuple[list[str], bool]:
        ids: list[str] = []
        capped = False
        for kind in ('normal', 'tpsl'):
            params: Row = {'symbol': req.symbol, 'tpslType': kind, 'limit': 100}
            items = rows(await get(Call(PREFIX + 'trade/unfilled-orders', params), self.api))
            if len(items) > 100:
                raise ValueError('Unexpected Bitget open order page')
            capped = capped or len(items) == 100
            for item in items:
                if (
                    text(item.get('symbol')).upper() != req.symbol
                    or item.get('tpslType', 'normal') != kind
                    or item.get('status') not in ('new', 'live', 'partially_filled')
                ):
                    raise ValueError('Unexpected Bitget open order')
                ids.append(order_id(text(item.get('orderId'))))
        return ids, capped

    async def cancel_pair(self, req: m.CancelAllOrders, _observed: set[str]) -> str:
        call = Call(
            PREFIX + 'trade/cancel-symbol-order', method='POST', payload={'symbol': req.symbol}
        )
        status, raw = await call.send(ORIGIN, self.api.sign)
        reply = row(raw)
        if (
            status == 200
            and reply.get('code') == '00000'
            and row(reply.get('data')).get('symbol') == req.symbol
        ):
            return 'accepted'
        return 'unknown'

    async def cancel(self, symbol: str, oid: str) -> Ack:
        return await self.submit(
            'cancel-order', {'symbol': symbol, 'orderId': oid, 'tpslType': 'normal'}
        )


def normalize(item: Row, symbol: str) -> Row:
    if text(item.get('symbol')).upper() != symbol or item.get('tpslType', 'normal') != 'normal':
        raise ValueError('Unexpected Bitget spot order')
    return records.order(
        item,
        symbol,
        client='clientOid',
        status='status',
        quantity='size',
        filled='baseVolume',
        states=STATES,
        unit='quote' if item.get('orderType') == 'market' and item.get('side') == 'buy' else 'base',
        extra='price priceAvg quoteVolume orderType force cTime uTime presetTakeProfitPrice presetStopLossPrice '
        'executeTakeProfitPrice executeStopLossPrice',
    )


def replacements(symbol: str, legs: list[OrderRef], items: list[Row]) -> list[Ack]:
    result: dict[str, Ack] = {}
    for item in items:
        client = text(item.get('clientOid'))
        if client in result or item.get('symbol', symbol) != symbol:
            return []
        result[client] = (
            Ack('accepted', order_id(text(item.get('orderId'))))
            if item.get('success') == 'success'
            else Ack()
        )
    return batch.identify(legs, result)


def plan_record(item: Row, symbol: str, scope: str) -> Row:
    unit = {'total': 'quote', 'amount': 'base'}.get(str(item.get('planType')))
    status = text(item.get('status'))
    states = (
        {'live': 'live', 'not_trigger': 'live', 'executing': 'triggering'}
        if scope == 'current'
        else {'executed': 'triggered', 'fail_execute': 'failed', 'cancelled': 'canceled'}
    )
    if unit is None or item.get('side') not in ('buy', 'sell'):
        raise ValueError('Invalid spot plan scope')
    positive(item.get('size'))
    positive(item.get('triggerPrice'))
    return {
        'instId': symbol,
        'algoId': order_id(text(item.get('orderId'))),
        'algoClOrdId': item.get('clientOid') if isinstance(item.get('clientOid'), str) else None,
        'algoType': 'plan',
        'state': states.get(status, 'unknown'),
        'nativeStatus': status,
        'quantityUnit': unit,
        **fields(item, 'side orderType executePrice triggerPrice triggerType size cTime uTime'),
    }
