"""Gate API v4 regular currency pairs, account=spot. No margin or auto-borrow."""

from urllib.parse import quote
from uuid import uuid4

from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import Call, decimal_string, fields, one, row, rows, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.gate import market
from votli.exchanges.gate.client import NETWORK, ORIGIN, Client, client_id
from votli.exchanges.gate.fees import fees
from votli.exchanges.gate.trade import reject
from votli.products.market.book import snapshot
from votli.products.market.candles import Grid, candle
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.prints import report, trade
from votli.products.receipts import Ack, OrderRef, order_id
from votli.products.spot import models as s
from votli.products.spot import records
from votli.products.spot.base import Spot, supported


PREFIX = '/api/v4/spot/'
INTERVALS = {v: v for v in ('1m', '5m', '15m', '30m', '1h', '4h', '8h', '1d', '7d')}
STATES = {'open': 'live', 'closed': 'filled', 'cancelled': 'canceled'}


async def get(path: str, query: Row, auth: Client | None = None) -> object:
    status, raw = await Call(PREFIX + path, query).send(ORIGIN, auth.sign if auth else None)
    if status != 200 or (isinstance(raw, dict) and 'label' in raw):
        raise RejectedError('Gate spot read failed')
    return raw


def bar(item: object) -> Row:
    if not isinstance(item, list) or len(item) != 8 or item[7] not in ('true', 'false'):
        raise ValueError('Incomplete Gate spot candle')
    stamp, quote, close, high, low, opening, base, finished = item
    return candle([text(stamp) + '000', opening, high, low, close, base, quote]) | {
        'closed': finished == 'true'
    }


def fill(item: Row, symbol: str) -> Row:
    return records.fill(
        item,
        symbol,
        trade='id',
        price='price',
        qty='amount',
        side=text(item.get('side')),
        order_key='order_id',
        extra='fee fee_currency point_fee gt_fee create_time_ms account trade_quote role',
    )


class GateSpot(Spot):
    candle_grid = Grid()
    name = 'gate'
    network_scope = NETWORK
    fill_warning = 'Gate spot trade history can include other funding accounts. Match the order ID before attributing a cash fill.'
    separator = '_'
    _fees = staticmethod(fees)
    capabilities = supported(
        order_client_input=True,
        batch_protection=True,
        exits=('limit',),
        algo_types=('price',),
        attached='limit',
        fill_history=True,
        order_history=True,
        cancel_all_kinds=('ordinary',),
        amend='partial',
        batch_limit=10,
        amend_batch_limit=5,
        cancel_limit=20,
        bills=True,
        recent_trades_limit=100,
        book_limit=100,
        candle_window=True,
        intervals=INTERVALS,
        limit=1000,
        buy=('quote',),
        sell=('base',),
    )
    validate_client = staticmethod(client_id)
    api: Client

    @staticmethod
    def new_id() -> str:
        return 't-' + uuid4().hex[:24]

    def authorize(self) -> None:
        self.api = Client()

    async def catalog(self, symbol: str | None) -> list[Row]:
        if symbol:
            return [row(await get('currency_pairs/' + quote(symbol, safe=''), {}))]
        return rows(await get('currency_pairs', {}))

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        sides = {'buyable': ('buy',), 'sellable': ('sell',), 'tradable': ('buy', 'sell')}.get(
            str(entry.get('trade_status'))
        )
        if not sides or entry.get('type') != 'normal' or entry.get('trade_quote'):
            raise CatalogExclusionError('unavailable', 'Not an active regular Gate pair')
        step = s.precision(entry.get('amount_precision'))
        low = s.optional(entry.get('min_quote_amount'))
        return s.Instrument(
            **cls.pair(entry, 'id', 'base', 'quote'),
            price_tick=s.precision(entry.get('precision')),
            step=step,
            minimum=s.optional(entry.get('min_base_amount')) or step,
            limit_max=s.optional(entry.get('max_base_amount')),
            min_notional=low,
            max_notional=s.optional(entry.get('max_quote_amount')),
            market_min_notional=low,
            market_max=s.optional(entry.get('market_order_max_stock')),
            market_max_notional=s.optional(entry.get('market_order_max_money')),
            sides=sides,
        )

    async def ticker(self, symbol: str) -> Row:
        item = one(
            records.scoped(
                rows(await get('tickers', {'currency_pair': symbol})), symbol, 'currency_pair'
            )
        )
        return fields(item, 'highest_bid lowest_ask') | {'lastPrice': item.get('last')}

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        data = rows(await get('trades', {'currency_pair': req.symbol, 'limit': req.limit}))
        return report(
            req,
            [
                trade(
                    req,
                    i.get('currency_pair'),
                    i.get('id'),
                    i.get('price'),
                    i.get('amount'),
                    i.get('side'),
                    int(number(i.get('create_time_ms'))),
                )
                for i in data
            ],
        )

    async def _book(self, req: m.GetOrderBook) -> Row:
        data = row(
            await get(
                'order_book', {'currency_pair': req.symbol, 'limit': req.limit, 'with_id': 'true'}
            )
        )
        return snapshot(req, data.get('bids'), data.get('asks'), data.get('update'), data.get('id'))

    async def bars(self, req: m.GetCandles) -> list[Row]:
        data = await get(
            'candlesticks',
            {'currency_pair': req.symbol, 'interval': req.interval, **market.candle_range(req)},
        )
        if not isinstance(data, list) or len(data) > req.limit:
            raise ValueError('Expected Gate candle list')
        return [bar(i) for i in data]

    async def balance(self, asset: str | None) -> list[Row]:
        items = rows(await get('accounts', {'currency': asset} if asset else {}, self.api))
        return [fields(i, 'available locked') | {'asset': i.get('currency')} for i in items]

    async def bills(self, asset: str) -> Row:
        path = 'account_book'
        archive = records.Ledger(asset, PREFIX + path, 'time')
        start = archive.start // 1000
        end = (archive.end + 999) // 1000
        query: Row = {'currency': asset, 'from': start, 'to': end, 'limit': 100}

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            index = int(cursor or '1')
            items = rows(await get(path, query | {'page': index}, self.api))
            if len(items) > 100:
                raise ValueError('Oversized Gate account page')
            return items, str(index + 1) if len(items) == 100 else None

        async for items in records.pages(page):
            for item in items:
                stamp = epoch_ms(item.get('time'))
                if (
                    not start * 1000 <= stamp < (end + 1) * 1000
                    or text(item.get('currency')).upper() != asset
                ):
                    raise ValueError('Unexpected Gate account scope')
                if archive.start <= stamp < archive.end:
                    archive.entry(
                        item,
                        asset='currency',
                        key='id',
                        value='change',
                        kind='code' if item.get('code') else 'type',
                        extra='type balance',
                    )
        return archive.summary(
            'spot/account_book',
            'Includes non-trade changes. Positive changes increase the asset balance.',
        )

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.OrderHistory(symbol, PREFIX + 'orders', 'endedMs', window)
        start = archive.start // 1000
        end = (archive.end + 999) // 1000
        query: Row = {
            'currency_pair': symbol,
            'status': 'finished',
            'account': 'spot',
            'from': start,
            'to': end,
            'limit': 100,
        }

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            index = int(cursor or '1')
            items = rows(await get('orders', query | {'page': index}, self.api))
            if len(items) > 100:
                raise ValueError('Oversized Gate closed order page')
            return records.scoped(items, symbol, 'currency_pair'), str(index + 1) if len(
                items
            ) == 100 else None

        seen = set()
        async for items in records.pages(page):
            for item in items:
                if item.get('account') != 'spot' or item.get('status') not in (
                    'closed',
                    'cancelled',
                ):
                    raise ValueError('Expected a finished Gate spot order')
                record = normalize(item, symbol)
                key = record['ordId']
                if key in seen:
                    raise ValueError('Repeated Gate closed order')
                seen.add(key)
                stamp = epoch_ms(int(number(decimal_string(item.get('update_time_ms')))))
                if not start * 1000 <= stamp < (end + 1) * 1000:
                    raise ValueError('Gate order outside requested seconds')
                if archive.start <= stamp < archive.end:
                    archive.add(record | {'endedMs': stamp})
        return archive.report() | {
            'scope': 'finished',
            'sourceWindow': 'order_end_time',
            'warning': 'Finished orders only. Window uses the last update of the terminal order.',
        }

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.FillHistory(symbol, PREFIX + 'my_trades', 'createdMs', window)
        params: Row = {
            'currency_pair': symbol,
            'limit': 1000,
            'from': archive.start // 1000,
            'to': (archive.end + 999) // 1000,
        }

        async def page(cursor: str | None) -> tuple[list[Row], str | None]:
            index = int(cursor or '1')
            if index > 101:
                raise ValueError('Gate pagination offset limit reached')
            items = rows(await get('my_trades', params | {'page': index}, self.api))
            if len(items) > 1000:
                raise ValueError('Oversized Gate trade page')
            next_page = str(index + 1) if len(items) == 1000 else None
            return records.scoped(items, symbol, 'currency_pair'), next_page

        seen = set()
        skipped = 0
        async for items in records.pages(page):
            for item in items:
                key = (records.reference(item, 'order_id'), records.reference(item, 'id'))
                if key in seen:
                    raise ValueError('Repeated Gate fill')
                seen.add(key)
                stamp = epoch_ms(int(number(item.get('create_time_ms'))))
                if (
                    item.get('account', 'spot') != 'spot'
                    or not archive.start <= stamp < archive.end
                ):
                    skipped += 1
                    continue
                archive.add(fill(item, symbol) | {'createdMs': stamp})
        return archive.report() | {
            'excluded': skipped,
            'sourceWindow': 'order_end_time',
            'executionCoverageVerified': False,
        }

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        params: Row = {'currency_pair': req.symbol, 'account': 'spot'}
        if isinstance(req, m.GetOrder):
            path = 'orders/' + text(req.order_id or req.client_id)
            items = [row(await get(path, params, self.api))]
        else:
            params['limit'] = req.limit
            if isinstance(req, m.GetFills):
                # Gate deprecated account filtering for spot executions.
                params.pop('account')
            path = 'my_trades' if isinstance(req, m.GetFills) else 'orders'
            if isinstance(req, s.GetOpenOrders):
                params['status'] = 'open'
            items = rows(await get(path, params, self.api))
        records.scoped(items, req.symbol, 'currency_pair')
        if not isinstance(req, m.GetFills) and any(i.get('account') != 'spot' for i in items):
            raise ValueError('Not a Gate cash record')
        if isinstance(req, m.GetFills):
            return [fill(i, req.symbol) for i in items if i.get('account', 'spot') == 'spot']
        return [normalize(i, req.symbol) for i in items]

    validate_algo_id = staticmethod(order_id)

    def algo_kind(self, _req: s.PlaceAlgoOrder) -> str:
        return 'price'

    def algo_payload(self, req: s.PlaceAlgoOrder, _client: str) -> Row:
        (leg,) = req.legs()
        return {
            'market': req.symbol,
            'trigger': {'price': leg.trigger, 'rule': '>=' if leg.above else '<='},
            'put': {
                'account': 'normal',
                'type': 'limit',
                'side': req.side,
                'price': leg.limit,
                'amount': req.quantity,
                'time_in_force': 'gtc',
                'text': 'api',
            },
        }

    async def place_algo(self, req: s.PlaceAlgoOrder, payload: Row, _client: str) -> Ack:
        status, raw = await Call(PREFIX + 'price_orders', method='POST', payload=payload).send(
            ORIGIN, self.api.sign
        )
        reply = row(raw)
        if status != 201 or reply.get('label'):
            return (
                reject(reply.get('label')) if 400 <= status < 500 and not reply.get('id') else Ack()
            )
        if reply.get('market', req.symbol) != req.symbol:
            return Ack()
        return Ack('accepted', order_id(records.reference(reply, 'id')))

    async def algo_orders(self, req: s.AlgoQuery) -> list[Row]:
        if isinstance(req, s.GetOpenAlgoOrders):
            items = rows(
                await get(
                    'price_orders',
                    {
                        'status': 'open',
                        'market': req.symbol,
                        'account': 'normal',
                        'limit': req.limit,
                    },
                    self.api,
                )
            )
        else:
            items = [row(await get('price_orders/' + text(req.algo_id), {}, self.api))]
        return [price_order(item, req.symbol) for item in items]

    async def cancel_algo(self, req: s.CancelAlgoOrder, _current: Row) -> Ack:
        status, raw = await Call(PREFIX + 'price_orders/' + req.algo_id, method='DELETE').send(
            ORIGIN, self.api.sign
        )
        reply = row(raw)
        if status != 200 or reply.get('label'):
            return (
                reject(reply.get('label')) if 400 <= status < 500 and not reply.get('id') else Ack()
            )
        item = price_order(reply, req.symbol)
        if item['algoId'] != req.algo_id or item['state'] != 'canceled':
            return Ack()
        return Ack('accepted', req.algo_id)

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        data: Row = {
            'currency_pair': req.symbol,
            'text': client,
            'type': req.order_type,
            'side': req.side,
            'amount': req.quantity,
            'account': 'spot',
            'time_in_force': 'ioc'
            if req.order_type == 'market'
            else 'poc'
            if req.post_only
            else req.tif,
        }
        if req.price is not None:
            data['price'] = req.price
        if req.tp is not None:
            data['stop_profit'] = {'trigger_price': req.tp, 'order_price': req.tp_limit}
        if req.sl is not None:
            data['stop_loss'] = {'trigger_price': req.sl, 'order_price': req.sl_limit}
        return data

    async def place(self, req: s.PlaceOrder, payload: Row, client: str) -> Ack:
        status, raw = await Call(PREFIX + 'orders', method='POST', payload=payload).send(
            ORIGIN, self.api.sign
        )
        data = row(raw)
        if status not in (200, 201) or data.get('label'):
            return reject(data.get('label')) if 400 <= status < 500 else Ack()
        if (
            any(
                data.get(k) != payload[k]
                for k in ('currency_pair', 'account', 'side', 'type', 'time_in_force')
            )
            or data.get('text') != client
            or data.get('status') not in STATES
            or positive(data.get('amount')) != positive(req.quantity)
            or (req.price is not None and positive(data.get('price')) != positive(req.price))
        ):
            return Ack()
        return Ack('accepted', order_id(text(data.get('id'))))

    def limit_terms(self, current: Row) -> tuple[str, bool]:
        if current.get('type') != 'limit' or current.get('time_in_force') not in ('gtc', 'poc'):
            raise ValueError('Expected an active Gate limit')
        return text(current.get('price')), current.get('time_in_force') == 'poc'

    def amendment(self, req: s.AmendOrder, _current: Row | None) -> Row:
        data: Row = {'currency_pair': req.symbol, 'account': 'spot', 'action_mode': 'FULL'}
        if req.price is not None:
            data['price'] = req.price
        if req.quantity is not None:
            data['amount'] = req.quantity
        return data

    async def amend(self, req: s.AmendOrder, payload: Row) -> Ack:
        status, raw = await Call(
            PREFIX + 'orders/' + req.order_id, method='PATCH', payload=payload
        ).send(ORIGIN, self.api.sign)
        data = row(raw)
        if status != 200 or data.get('label'):
            return reject(data.get('label')) if 400 <= status < 500 and 'id' not in data else Ack()
        if (
            data.get('id') != req.order_id
            or data.get('currency_pair') != req.symbol
            or data.get('account') != 'spot'
            or data.get('type') != 'limit'
            or data.get('status') not in ('open', 'closed')
            or (req.quantity is not None and positive(data.get('amount')) != positive(req.quantity))
            or (req.price is not None and positive(data.get('price')) != positive(req.price))
        ):
            return Ack()
        return Ack('accepted', req.order_id)

    def cancel_payload(self, symbol: str, oid: str) -> Row:
        return {'currency_pair': symbol, 'account': 'spot', 'id': oid}

    async def submit_batch(
        self, req: s.Batch, legs: list[OrderRef], bodies: list[Row]
    ) -> list[Ack]:
        if isinstance(req, s.PlaceBatchOrders):
            path = 'batch_orders'
        elif isinstance(req, s.AmendBatchOrders):
            path = 'amend_batch_orders'
            bodies = [
                body | {'order_id': leg.order_id} for leg, body in zip(legs, bodies, strict=True)
            ]
        else:
            path = 'cancel_batch_orders'
        status, raw = await Call(PREFIX + path, method='POST', payload=bodies).send(
            ORIGIN, self.api.sign
        )
        if status != 200:
            return []
        items = rows(raw)
        if len(items) != len(legs):
            return []
        key = 'text' if isinstance(req, s.PlaceBatchOrders) else 'id'
        matched = {text(item.get(key)): item for item in items}
        if len(matched) != len(items):
            return []
        return [
            batch_result(leg, payload, matched[text(leg.client_id or leg.order_id)], req.symbol)
            for leg, payload in zip(legs, bodies, strict=True)
        ]

    async def cancel_pair(self, req: m.CancelAllOrders, observed: set[str]) -> str:
        query: Row = {'account': 'spot', 'currency_pair': req.symbol}
        status, raw = await Call(PREFIX + 'orders', query, method='DELETE').send(
            ORIGIN, self.api.sign
        )
        if status != 200:
            return reject(row(raw).get('label')).status if 400 <= status < 500 else 'unknown'
        completed: set[str] = set()
        failed: set[str] = set()
        for item in records.scoped(rows(raw), req.symbol, 'currency_pair'):
            oid = order_id(text(item.get('id')))
            if item.get('account') != 'spot' or oid in completed or oid in failed:
                return 'unknown'
            if item.get('succeeded') is False:
                failed.add(oid)
            elif (
                item.get('succeeded') is True
                and item.get('status') in ('closed', 'cancelled')
                and not item.get('label')
            ):
                completed.add(oid)
            else:
                return 'unknown'
        if not observed <= completed | failed or not completed:
            return 'unknown'
        return 'partial' if failed else 'accepted'

    async def cancel(self, symbol: str, oid: str) -> Ack:
        status, raw = await Call(
            PREFIX + 'orders/' + oid, {'account': 'spot', 'currency_pair': symbol}, method='DELETE'
        ).send(ORIGIN, self.api.sign)
        data = row(raw)
        if status != 200 or data.get('label'):
            return reject(data.get('label')) if 400 <= status < 500 else Ack()
        if (
            data.get('id') != oid
            or data.get('currency_pair') != symbol
            or data.get('account') != 'spot'
            or data.get('status') != 'cancelled'
        ):
            return Ack()
        return Ack('accepted', oid)


def normalize(item: Row, symbol: str) -> Row:
    states = STATES.copy()
    reason = item.get('finish_as')
    if item.get('status') == 'closed' and reason != 'filled':
        states['closed'] = (
            'canceled'
            if reason
            in (
                'cancelled',
                'liquidate_cancelled',
                'small',
                'depth_not_enough',
                'trader_not_enough',
                'ioc',
                'poc',
                'fok',
                'stp',
                'price_protect_cancelled',
            )
            else 'unknown'
        )
    if item.get('status') == 'cancelled' and reason in ('open', 'filled'):
        raise ValueError('Contradictory Gate order result')
    data = records.order(
        item,
        symbol,
        client='text',
        status='status',
        quantity='amount',
        filled='filled_amount',
        key='id',
        states=states,
        unit='quote' if item.get('type') == 'market' and item.get('side') == 'buy' else 'base',
        extra='type price time_in_force filled_total avg_deal_price finish_as create_time_ms update_time_ms',
    )
    for key in ('stop_profit', 'stop_loss'):
        if item.get(key):
            data[key] = fields(row(item[key]), 'trigger_price order_price')
    return data


def batch_result(leg: OrderRef, payload: Row, item: Row, symbol: str) -> Ack:
    if (
        item.get('currency_pair') != symbol
        or item.get('account', 'spot') != 'spot'
        or (leg.order_id and leg.order_id != item.get('id'))
        or (leg.client_id and leg.client_id != item.get('text'))
    ):
        return Ack()
    if item.get('succeeded') is False:
        return reject(item.get('label'))
    if item.get('succeeded') is not True or item.get('label'):
        return Ack()
    if any(
        positive(item.get(k)) != positive(payload[k]) for k in ('amount', 'price') if k in payload
    ):
        return Ack()
    if 'side' in payload and payload['side'] != item.get('side'):
        return Ack()
    return Ack('accepted', order_id(text(item.get('id'))))


def price_order(item: Row, symbol: str) -> Row:
    put = row(item.get('put'))
    trigger = row(item.get('trigger'))
    if (
        item.get('market') != symbol
        or put.get('account') != 'normal'
        or put.get('side') not in ('buy', 'sell')
        or put.get('type') not in ('limit', 'market')
        or trigger.get('rule') not in ('>=', '<=')
        or put.get('auto_borrow')
        or put.get('auto_repay')
    ):
        raise ValueError('Expected a Gate cash trigger on the selected pair')
    positive(trigger.get('price'))
    positive(put.get('amount'))
    status = text(item.get('status'))
    state = {
        'open': 'live',
        'cancelled': 'canceled',
        'finish': 'triggered',
        'failed': 'failed',
        'expired': 'expired',
    }.get(status, 'unknown')
    if state in ('live', 'canceled') and item.get('fired_order_id') not in (None, 0, '0'):
        raise ValueError('Unexpected child on a Gate trigger')
    return {
        'instId': symbol,
        'algoId': order_id(records.reference(item, 'id')),
        'algoType': 'price',
        'state': state,
        'nativeStatus': status,
        'quantityUnit': 'base' if put['type'] == 'limit' or put['side'] == 'sell' else None,
        'trigger': fields(trigger, 'price rule expiration'),
        'put': fields(put, 'type side amount price time_in_force'),
        **fields(item, 'fired_order_id ctime ftime'),
    }
