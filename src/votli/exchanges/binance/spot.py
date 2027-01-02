"""Binance spot, isolated from USD-M endpoints and symbol rules."""

from dataclasses import replace
from shlex import quote
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import fields, one, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import market, precheck, spot_lists, spot_streams, streams
from votli.exchanges.binance.fees import fees
from votli.exchanges.binance.fields import STATES, client_id
from votli.products.market.candles import arrays
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.windows import inclusive
from votli.products.receipts import Ack, order_id
from votli.products.spot import models as s
from votli.products.spot import records
from votli.products.spot.base import SingleWrite, Spot, supported
from votli.products.spot.cancel import canceled_orders


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.exchanges.binance.client import BinanceAuth


def reject(response: api.Reply, body: Row) -> Ack:
    code = body.get('code')
    if (
        response.status in (400, 401, 403)
        and type(code) is int
        and code in {-1013, -1021, -1022, -1100, -1102, -1111, -1121, -2015, -2011}
        and 'orderId' not in body
    ):
        return Ack('rejected', code=str(code))
    return Ack()


class BinanceSpot(Spot):
    name = 'binance'
    network_scope = replace(
        api.SPOT_NETWORK, streams=(streams.SPOT,), scoped_streams=(spot_streams.USER,)
    )
    _fees = staticmethod(fees)
    capabilities = supported(
        stream_symbol_limit=32,
        stream_views=((m.WatchTicker, 1500), (m.WatchOrderBook, 1500)),
        streams=(m.WatchTrades, m.WatchTicker, m.WatchOrderBook, m.WatchOrders, m.WatchFills),
        display='icebergQty',
        display_post_only=True,
        display_attached=True,
        permissions='spot_and_margin',
        order_precheck='test_order',
        order_client_input=True,
        exits=('market', 'limit'),
        oco=True,
        algo_types=('order_list',),
        algo_operations=(
            s.GetAlgoOrder,
            s.GetOpenAlgoOrders,
            s.GetAlgoOrderHistory,
            s.CancelAlgoOrder,
        ),
        algo_client=True,
        attached='market-or-limit',
        recent_trades_limit=1000,
        book_limit=5000,
        candle_window=True,
        intervals=market.INTERVALS,
        limit=1000,
        fill_history=True,
        order_history=True,
        cancel_all_kinds=('all',),
        amend='reduce',
        buy=('base', 'quote'),
        sell=('base', 'quote'),
    )
    validate_client = staticmethod(client_id)
    validate_algo_id = staticmethod(spot_lists.list_id)
    auth: BinanceAuth

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if isinstance(request, m.WatchOrders) and self.pool is not None:
            return spot_streams.observe(self.pool, spot_streams.Orders(request.symbol, normalize))
        if isinstance(request, m.WatchFills) and self.pool is not None:
            return spot_streams.observe(self.pool, spot_streams.Fills(request.symbol))
        if isinstance(request, m.WatchTrades) and self.pool is not None:
            return streams.trades(self.pool.feed(streams.SPOT), self, request)
        if isinstance(request, m.WatchTicker) and self.pool is not None:
            return streams.ticker(self.pool.feed(streams.SPOT), self, request)
        if isinstance(request, m.WatchOrderBook) and self.pool is not None:
            return streams.book(self.pool.feed(streams.SPOT), self, request)
        return super()._stream(request)

    async def permissions(self) -> Row:
        flags = api.row(await api.get(api.KEY, self.auth))
        return {
            'canRead': flags.get('enableReading'),
            'canTrade': flags.get('enableSpotAndMarginTrading'),
            'canWithdraw': flags.get('enableWithdrawals'),
        }

    def authorize(self) -> None:
        self.auth = api.credentials()

    async def catalog(self, symbol: str | None) -> list[Row]:
        params = {'symbol': symbol} if symbol else {'permissions': 'SPOT'}
        return rows(api.row(await api.get(api.SPOT_INFO, None, **params)).get('symbols'))

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        if entry.get('status') != 'TRADING' or entry.get('isSpotTradingAllowed') is not True:
            raise CatalogExclusionError('unavailable', 'Not a spot symbol')
        filters = rows(entry.get('filters'))
        by_type = {text(i.get('filterType')): i for i in filters}
        if (
            len(by_type) != len(filters)
            or 'PRICE_FILTER' not in by_type
            or 'LOT_SIZE' not in by_type
        ):
            raise ValueError('Incomplete Binance spot filters')
        price = by_type['PRICE_FILTER']
        lot = by_type['LOT_SIZE']
        mkt = by_type.get('MARKET_LOT_SIZE', {})
        notion = by_type.get('NOTIONAL', by_type.get('MIN_NOTIONAL', {}))
        low = s.optional(notion.get('minNotional'))
        high = s.optional(notion.get('maxNotional'))
        types = entry.get('orderTypes')
        if not isinstance(types, list) or not types:
            raise ValueError('Missing spot order types')
        parts = None
        if 'ICEBERG_PARTS' in by_type:
            parts = by_type['ICEBERG_PARTS'].get('limit')
            if type(parts) is not int or parts <= 0:
                raise ValueError('Invalid iceberg parts filter')
        return spot_lists.Pair(
            display_allowed=entry.get('icebergAllowed') is True,
            display_max_parts=parts,
            oto_allowed=entry.get('otoAllowed') is True,
            opo_allowed=entry.get('opoAllowed') is True,
            oco_allowed=entry.get('ocoAllowed') is True,
            **cls.pair(entry, 'symbol', 'baseAsset', 'quoteAsset'),
            price_tick=positive(price.get('tickSize')),
            amend_allowed=entry.get('amendAllowed') is True,
            price_min=s.optional(price.get('minPrice')),
            price_max=s.optional(price.get('maxPrice')),
            step=positive(lot.get('stepSize')),
            minimum=positive(lot.get('minQty')),
            limit_max=positive(lot.get('maxQty')),
            market_max=s.optional(mkt.get('maxQty')) or positive(lot.get('maxQty')),
            market_min=s.optional(mkt.get('minQty')),
            market_step=s.optional(mkt.get('stepSize')),
            quote_step=s.precision(entry.get('quoteAssetPrecision')),
            market_quote=entry.get('quoteOrderQtyMarketAllowed') is True,
            min_notional=low,
            max_notional=high,
            market_min_notional=low
            if notion.get('applyMinToMarket', notion.get('applyToMarket')) is True
            else None,
            market_max_notional=high if notion.get('applyMaxToMarket') is True else None,
            order_types=tuple(text(t) for t in types),
        )

    async def ticker(self, symbol: str) -> Row:
        return fields(
            api.row(await api.get(api.SPOT_TICKER, symbol=symbol), symbol),
            'lastPrice bidPrice askPrice closeTime',
        )

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        return await market.trades(req, spot=True)

    async def _book(self, req: m.GetOrderBook) -> Row:
        return await market.book(req, spot=True)

    async def bars(self, req: m.GetCandles) -> list[Row]:
        return arrays(
            await api.get(
                api.SPOT_BARS,
                None,
                symbol=req.symbol,
                interval=market.INTERVALS[req.interval],
                limit=req.limit,
                **inclusive(req, 'start_time', 'end_time'),
            ),
            quote_at=7,
        )

    async def balance(self, asset: str | None) -> list[Row]:
        account = api.row(
            await api.get(
                api.SPOT_ACCOUNT, self.auth, omit_zero_balances='false' if asset else 'true'
            )
        )
        if account.get('accountType') != 'SPOT':
            raise ValueError('Wrong Binance account')
        return [
            fields(i, 'asset free locked')
            for i in rows(account.get('balances'))
            if not asset or i.get('asset') == asset
        ]

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        if isinstance(req, m.GetFills):
            trades = api.rows(
                await api.get(api.SPOT_FILLS, self.auth, symbol=req.symbol, limit=req.limit),
                req.symbol,
            )
            return [records.my_trade(i, req.symbol) for i in trades]
        if isinstance(req, m.GetOrder):
            ref = (
                {'order_id': req.order_id}
                if req.order_id
                else {'orig_client_order_id': req.client_id}
            )
            items = [
                api.row(
                    await api.get(api.SPOT_ORDER, self.auth, symbol=req.symbol, **ref), req.symbol
                )
            ]
        else:
            items = api.rows(
                await api.get(api.SPOT_OPEN, self.auth, symbol=req.symbol), req.symbol
            )[: req.limit]
        return [normalize(i, req.symbol) for i in items]

    def validate(self, req: m.Request) -> None:
        super().validate(req)
        if isinstance(req, s.PlaceOrder) and req.precheck and req.attached:
            raise UnsupportedError(
                'Binance order tests exclude spot order lists', capability='order_precheck'
            )
        if isinstance(req, s.GetAlgoOrderHistory):
            spot_lists.filters(req)

    async def algo_history(self, req: s.GetAlgoOrderHistory) -> Row:
        result = await api.get(api.SPOT_LIST_HISTORY, self.auth, **spot_lists.filters(req))
        return spot_lists.history(req, api.rows(result))

    async def algo_orders(self, req: s.AlgoQuery) -> list[Row]:
        if isinstance(req, s.GetAlgoOrder):
            ref = (
                {'order_list_id': req.algo_id}
                if req.algo_id is not None
                else {'orig_client_order_id': req.algo_client_id}
            )
            raw = await api.get(api.SPOT_ORDER_LIST, self.auth, **ref)
            return [spot_lists.record(api.row(raw, req.symbol))]
        items = spot_lists.for_symbol(
            api.rows(await api.get(api.SPOT_OPEN_LISTS, self.auth)), req.symbol
        )
        if any(item['state'] != 'live' for item in items):
            raise ValueError('Inactive Binance list in open orders')
        return items[: req.limit]

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.OrderHistory(symbol, api.SPOT_HISTORY.path, 'time', window)

        async def page(start: int, stop: int) -> list[Row]:
            data = await api.get(
                api.SPOT_HISTORY,
                self.auth,
                symbol=symbol,
                start_time=start,
                end_time=stop - 1,
                limit=1000,
            )
            return [normalize(i, symbol) for i in api.rows(data, symbol)]

        report = await archive.partition(page, width=86_400_000, limit=1000)
        return report | {'scope': 'all'}

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.FillHistory(symbol, api.SPOT_FILLS.path, 'time', window)

        async def page(start: int, stop: int) -> list[Row]:
            data = await api.get(
                api.SPOT_FILLS,
                self.auth,
                symbol=symbol,
                start_time=start,
                end_time=stop - 1,
                limit=1000,
            )
            entries = api.rows(data, symbol)
            for entry in entries:
                key = entry.get('id')
                if type(key) is not int or key < 0:
                    raise ValueError('Invalid spot execution ID')
                number(text(entry.get('commission')).removeprefix('-'))
                text(entry.get('commissionAsset'))
            return [records.my_trade(i, symbol) for i in entries]

        return await archive.partition(page, width=86_400_000, limit=1000)

    async def preflight(self, req: SingleWrite, plan: Row) -> None:
        await super().preflight(req, plan)
        if (
            isinstance(req, s.PlaceAlgoOrder)
            and req.tp_limit
            and req.sl
            and (req.check or req.submit)
        ):
            s.check_levels(
                req.tp_limit if req.side == 'sell' else None,
                req.tp_limit if req.side == 'buy' else None,
                plan['referenceLastPrice'],
            )
        if isinstance(req, s.PlaceOrder) and req.attached:
            plan.update(
                orderList=spot_lists.endpoint(req).path.rsplit('/', 1)[1].upper(),
                exitSize='net_received' if req.side == 'buy' else 'same_base_quantity',
                warning='Exits wait for a full fill. Recheck funds, fees, filters and activation.',
            )

    def prepare_order(self, req: s.PlaceOrder | s.PlaceAlgoOrder, client: str, plan: Row) -> Row:
        payload = super().prepare_order(req, client, plan)
        if 'list_client_order_id' in payload:
            group = client_id(text(payload['list_client_order_id']))
            plan['groupLookup'] = (
                'vt --venue binance --product spot trade get-algo-order --algo-type order_list '
                f'--symbol {quote(req.symbol)} --algo-client-id {quote(group)}'
            )
        return payload

    algo_payload = staticmethod(spot_lists.independent)

    async def place_algo(self, req: s.PlaceAlgoOrder, payload: Row, client: str) -> Ack:
        paired = len(req.legs()) == 2
        response = await api.request(
            api.SPOT_OCO if paired else api.SPOT_PLACE, self.auth, **payload
        )
        data = api.row(response.data)
        if response.status != 200 or 'code' in data:
            return reject(response, data)
        if paired:
            return spot_lists.receipt(req, payload, data)
        if (
            data.get('symbol') != req.symbol
            or data.get('clientOrderId') != client
            or data.get('orderListId') != -1
            or data.get('side') != payload['side']
            or data.get('status') not in ('NEW', 'PARTIALLY_FILLED', 'FILLED')
            or data.get('type') != payload['type']
            or positive(data.get('origQty')) != positive(req.quantity)
            or positive(data.get('stopPrice')) != positive(payload['stop_price'])
            or (
                'price' in payload
                and (
                    positive(data.get('price')) != positive(payload['price'])
                    or data.get('timeInForce') != 'GTC'
                )
            )
        ):
            return Ack()
        return Ack('accepted', order_id(str(data.get('orderId'))))

    async def _precheck(self, request: s.PlaceOrder) -> Row:
        self.authorize()
        payload = self.payload(request, request.client_id or self.new_id())
        return await precheck.verify(self.auth, payload, cash=True)

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        if req.attached:
            return spot_lists.payload(req, client)
        result: Row = {
            'symbol': req.symbol,
            'side': req.side.upper(),
            'new_client_order_id': client,
            'new_order_resp_type': 'RESULT',
            'type': 'LIMIT_MAKER' if req.post_only else req.order_type.upper(),
            'quantity' if req.unit == 'base' else 'quote_order_qty': req.quantity,
        }
        if req.order_type == 'limit':
            result['price'] = req.price
            if req.display_quantity is not None:
                result['iceberg_qty'] = req.display_quantity
            if not req.post_only:
                result['time_in_force'] = req.tif.upper()
        return result

    @staticmethod
    def preview_order(payload: Row) -> Row:
        return dict(parse_qsl(api.encode(payload)))

    async def place(self, req: s.PlaceOrder, payload: Row, client: str) -> Ack:
        endpoint = spot_lists.endpoint(req) if req.attached else api.SPOT_PLACE
        response = await api.request(endpoint, self.auth, **payload)
        raw = api.row(response.data)
        if response.status != 200 or 'code' in raw:
            return reject(response, raw)
        if req.attached:
            return spot_lists.receipt(req, payload, raw)
        if (
            raw.get('symbol') != req.symbol
            or raw.get('clientOrderId') != client
            or raw.get('type') != payload['type']
            or raw.get('side') != payload['side']
            or raw.get('status') not in STATES
            or raw.get('status') == 'REJECTED'
            or positive(raw.get('origQty' if req.unit == 'base' else 'origQuoteOrderQty'))
            != positive(req.quantity)
            or (req.price is not None and positive(raw.get('price')) != positive(req.price))
            or ('time_in_force' in payload and raw.get('timeInForce') != payload['time_in_force'])
            or (
                req.display_quantity is not None
                and positive(raw.get('icebergQty')) != positive(req.display_quantity)
            )
        ):
            return Ack()
        return Ack('accepted', order_id(str(raw.get('orderId'))))

    async def active_algo(self, req: s.CancelAlgoOrder) -> Row:
        listing = await super().active_algo(req)
        if listing['state'] != 'live':
            raise ValueError('Expected an active order list')
        details = []
        for member in rows(listing['orders']):
            order = one(
                await self.orders(m.GetOrder(symbol=req.symbol, order_id=text(member['ordId'])))
            )
            spot_lists.check_member(req.algo_id, member, order)
            details.append(order)
        if all(order['state'] == 'filled' for order in details):
            raise ValueError('No live orders left in the list')
        return listing | {'orders': details}

    async def cancel_algo(self, req: s.CancelAlgoOrder, current: Row) -> Ack:
        response = await api.request(
            api.SPOT_CANCEL_LIST,
            self.auth,
            symbol=req.symbol,
            order_list_id=req.algo_id,
            list_client_order_id=current['algoClOrdId'],
        )
        data = api.row(response.data)
        if response.status != 200 or 'code' in data:
            return (
                Ack() if 'orderListId' in data or 'orderReports' in data else reject(response, data)
            )
        return spot_lists.cancel_receipt(current, data)

    async def active(self, symbol: str, oid: str) -> Row:
        current = await super().active(symbol, oid)
        if type(current.get('orderListId')) is not int:
            raise ValueError('Binance did not confirm list membership')
        if current['orderListId'] != -1:
            raise UnsupportedError(
                'A list mutation can affect other orders', capability='group_management'
            )
        return current

    def limit_terms(self, current: Row) -> tuple[str, bool]:
        if current.get('type') not in ('LIMIT', 'LIMIT_MAKER') or current.get('orderListId') != -1:
            raise ValueError('Expected one independent Binance limit')
        return text(current.get('price')), current.get('type') == 'LIMIT_MAKER'

    def amendment(self, req: s.AmendOrder, current: Row | None) -> Row:
        payload: Row = {
            'symbol': req.symbol,
            'order_id': req.order_id,
            'new_qty': text(req.quantity),
        }
        if current is not None:
            payload['new_client_order_id'] = client_id(text(current.get('clOrdId')))
        return payload

    async def amend(self, req: s.AmendOrder, payload: Row) -> Ack:
        response = await api.request(api.SPOT_AMEND, self.auth, **payload)
        body = api.row(response.data)
        if 'amendedOrder' not in body:
            return reject(response, body)
        if response.status != 200 or 'code' in body or 'listStatus' in body:
            return Ack()
        updated = api.row(body['amendedOrder'], req.symbol)
        client = payload['new_client_order_id']
        if (
            str(updated.get('orderId')) != req.order_id
            or updated.get('clientOrderId') != client
            or updated.get('origClientOrderId') != client
            or updated.get('orderListId') != -1
            or updated.get('status') not in ('NEW', 'PARTIALLY_FILLED', 'FILLED')
            or positive(updated.get('qty')) != positive(req.quantity)
            or type(body.get('executionId')) is not int
        ):
            return Ack()
        return Ack('accepted', req.order_id)

    async def cancel_pair(self, req: m.CancelAllOrders, observed: set[str]) -> str:
        response = await api.request(api.SPOT_CANCEL_ALL, self.auth, symbol=req.symbol)
        if response.status != 200:
            return reject(response, api.row(response.data)).status
        return canceled_orders(response.data, req.symbol, observed, order_id)

    async def cancel(self, symbol: str, oid: str) -> Ack:
        response = await api.request(api.SPOT_CANCEL, self.auth, symbol=symbol, order_id=oid)
        raw = api.row(response.data)
        if response.status != 200 or 'code' in raw:
            return reject(response, raw)
        if (
            raw.get('symbol') != symbol
            or str(raw.get('orderId')) != oid
            or raw.get('status') != 'CANCELED'
        ):
            return Ack()
        return Ack('accepted', oid)


def normalize(item: Row, symbol: str) -> Row:
    quoted = item.get('type') == 'MARKET' and bool(s.optional(item.get('origQuoteOrderQty')))
    return records.order(
        item,
        symbol,
        client='clientOrderId',
        status='status',
        quantity='origQuoteOrderQty' if quoted else 'origQty',
        filled='executedQty',
        states=STATES | {'PENDING_NEW': 'pending'},
        extra='price stopPrice type timeInForce icebergQty origQuoteOrderQty cummulativeQuoteQty time updateTime orderListId',
        unit='quote' if quoted else 'base',
    )
