"""HTX cash spot. Resolve the working spot account without exposing its ID."""

from votli.core import models as m
from votli.core.rest import decimal_string, one, row, rows, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.htx import market, read
from votli.exchanges.htx.client import SPOT_NETWORK, Client, envelope, public
from votli.products.fees import rates, schedule
from votli.products.market.catalog import CatalogExclusionError
from votli.products.receipts import Ack, OrderRef, order_id
from votli.products.spot import batch, records
from votli.products.spot import models as s
from votli.products.spot.base import SingleWrite, Spot, supported


PATH = '/v1/order/orders/'
STATES = {
    'submitted': 'live',
    'partial-filled': 'partially_filled',
    'filled': 'filled',
    'partial-canceled': 'canceled',
    'canceled': 'canceled',
}


def size(item: Row, key: str) -> str:
    return decimal_string(item.get(key))


def side(item: Row) -> str:
    return text(item.get('type')).split('-', 1)[0]


def receipt(status: int, reply: Row, oid: str | None = None) -> Ack:
    if status == 200 and reply.get('status') == 'ok':
        actual = order_id(decimal_string(reply.get('data')))
        if not oid or actual == oid:
            return Ack('accepted', actual)
    code = reply.get('err-code')
    if (
        status < 500
        and reply.get('status') == 'error'
        and code
        in (
            'order-value-min-error',
            'order-limitorder-price-error',
            'order-accountbalance-error',
            'order-amounttoobig',
            'invalid-parameter',
        )
    ):
        return Ack('rejected', code=str(code))
    return Ack()


def fill(item: Row, symbol: str) -> Row:
    return records.fill(
        item,
        symbol,
        trade='trade-id',
        order_key='order-id',
        price='price',
        qty='filled-amount',
        side=side(item),
        extra='filled-fees fee-currency created-at role source match-id filled-points fee-deduct-currency fee-deduct-state',
    )


async def history_page(
    api: Client, symbol: str, start: int, end: int, *, states: str = ''
) -> list[Row]:
    # The cursor is a non-sequential record ID, not the public trade ID.
    path = '/v1/order/orders' if states else '/v1/order/matchresults'
    limit = 100 if states else 500
    params: Row = {'symbol': symbol, 'size': limit, 'start-time': start, 'end-time': end - 1}
    if states:
        params['states'] = states
    found: dict[str, Row] = {}

    async def page(cursor: str | None) -> tuple[list[Row], str | None]:
        extra = {'from': cursor, 'direct': 'next'} if cursor else {}
        items = rows(await api.get(path, **(params | extra)))
        if len(items) > limit:
            raise ValueError('Oversized HTX history page')
        next_id = order_id(records.reference(items[-1], 'id')) if len(items) == limit else None
        return records.scoped(items, symbol), next_id

    last = None
    async for items in records.pages(page):
        for index, item in enumerate(items):
            key = order_id(records.reference(item, 'id'))
            if not start <= epoch_ms(item.get('created-at')) < end:
                raise ValueError('HTX history outside requested window')
            if key in found:
                if not index and key == last and item == found[key]:
                    continue
                raise ValueError('Repeated HTX history ID')
            found[key] = item
            last = key
    return list(found.values())


class HTXSpot(Spot):
    name = 'htx'
    order_retention_days = 180
    network_scope = SPOT_NETWORK

    @staticmethod
    def validate_client(value: str) -> str:
        if not value or len(value) > 64 or not value.isprintable():
            raise ValueError('Invalid HTX cash client ID')
        return value

    capabilities = supported(
        permissions='parent_key',
        order_client_input=True,
        exits=('limit',),
        fill_history=True,
        order_history=True,
        cancel_all_kinds=('all',),
        cancel_all_limit=100,
        batch_limit=10,
        cancel_limit=50,
        bills=True,
        recent_trades_limit=100,
        book_limit=100,
        intervals=market.INTERVALS,
        limit=1000,
        buy=('quote',),
        sell=('base',),
    )
    api: Client
    fill_warning = 'Verify the account source on each HTX fill. Margin fills are excluded.'

    async def permissions(self) -> Row:
        return await read.permissions(self.api)

    def authorize(self) -> None:
        self.api = Client(spot=True)
        self.spot_id: str | None = None

    @staticmethod
    async def _fees(symbol: str, *, spot: bool) -> Row:
        data = one(
            rows(
                await Client(spot=spot).get(
                    '/v2/reference/transact-fee-rate', symbols=symbol.lower()
                )
            )
        )
        if data.get('symbol') != symbol.lower():
            raise ValueError('Unexpected HTX fee symbol')
        return schedule(symbol, [rates(data.get('actualMakerRate'), data.get('actualTakerRate'))])

    async def catalog(self, symbol: str | None) -> list[Row]:
        items = rows((await public('/v1/common/symbols', spot=True)).get('data'))
        return [i for i in items if not symbol or i.get('symbol') == symbol.lower()]

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        if entry.get('state') != 'online' or entry.get('api-trading') != 'enabled':
            raise CatalogExclusionError('unavailable', 'Unavailable HTX spot pair')
        pair: Row = {
            key: text(entry.get(key)).upper()
            for key in ('symbol', 'base-currency', 'quote-currency')
        }
        minimum = positive(size(entry, 'min-order-value'))
        return s.Instrument(
            **cls.pair(pair, 'symbol', 'base-currency', 'quote-currency'),
            price_tick=s.precision(entry.get('price-precision')),
            step=s.precision(entry.get('amount-precision')),
            quote_step=s.precision(entry.get('value-precision')),
            minimum=positive(size(entry, 'limit-order-min-order-amt')),
            limit_max=positive(size(entry, 'limit-order-max-order-amt')),
            market_min=positive(size(entry, 'sell-market-min-order-amt')),
            market_max=positive(size(entry, 'sell-market-max-order-amt')),
            min_notional=minimum,
            market_min_notional=minimum,
            market_max_notional=positive(size(entry, 'buy-market-max-order-value')),
        )

    async def ticker(self, symbol: str) -> Row:
        return await market.ticker(symbol, spot=True)

    async def _book(self, req: m.GetOrderBook) -> Row:
        return await market.book(req, spot=True)

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        return await market.trades(req, spot=True)

    async def bars(self, req: m.GetCandles) -> list[Row]:
        return await market.candles(req, spot=True)

    async def account_id(self) -> str:
        if self.spot_id is not None:
            return self.spot_id
        data = rows(await self.api.get('/v1/account/accounts'))
        account = one([i for i in data if i.get('type') == 'spot' and i.get('state') == 'working'])
        self.spot_id = order_id(decimal_string(account.get('id')))
        return self.spot_id

    async def balance(self, asset: str | None) -> list[Row]:
        account = await self.account_id()
        item = row(await self.api.get(f'/v1/account/accounts/{account}/balance'))
        if str(item.get('id')) != account or item.get('type') != 'spot':
            raise ValueError('HTX account mismatch')
        result: dict[str, Row] = {}
        for entry in rows(item.get('list')):
            name = s.asset(entry.get('currency')).upper()
            if asset and name != asset.upper():
                continue
            kind = text(entry.get('type'))
            key = {'trade': 'free', 'frozen': 'locked'}.get(kind)
            if key:
                account_row = result.setdefault(name, {'asset': name})
                if key in account_row:
                    raise ValueError('Duplicate HTX balance')
                account_row[key] = format(number(entry.get('balance')), 'f')
        return list(result.values())

    async def bills(self, asset: str) -> Row:
        account = await self.account_id()
        archive = records.Ledger(asset, '/v1/account/history', 'transact-time')
        hour = 3_600_000
        calls = 0
        for start in range(archive.start, archive.end, hour):
            query: Row = {
                'account-id': account,
                'currency': asset.lower(),
                'start-time': start,
                'end-time': start + hour - 1,
                'sort': 'asc',
                'size': 500,
            }
            cursor = None
            seen = set()
            while True:
                if calls >= 256:
                    raise ValueError('Incomplete HTX account history')
                if calls:
                    await records.sleep(0.42)
                calls += 1
                if cursor is not None:
                    query['from-id'] = cursor
                reply = envelope(*await self.api.request(archive.source, **query), v5=False)
                entries = rows(reply.get('data'))
                if len(entries) > 500:
                    raise ValueError('Oversized HTX account page')
                for item in entries:
                    stamp = epoch_ms(item.get('transact-time'))
                    if (
                        not start <= stamp < start + hour
                        or decimal_string(item.get('account-id')) != account
                    ):
                        raise ValueError('Unexpected HTX account history scope')
                    archive.entry(
                        item,
                        asset='currency',
                        key='record-id',
                        value='transact-amt',
                        kind='transact-type',
                        extra='avail-balance acct-balance',
                    )
                if reply.get('next-id') is None:
                    break
                cursor = order_id(decimal_string(reply['next-id']))
                if cursor in seen:
                    raise ValueError('Repeated HTX ledger cursor')
                seen.add(cursor)
        return archive.summary(
            'spot/account', 'Working spot account only. Rebates can cover multiple trades.'
        )

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        account = await self.account_id()
        archive = records.OrderHistory(symbol, '/v1/order/orders', 'created-at', window)
        excluded = 0
        width = 48 * 3600 * 1000
        # Requests containing 'canceled' have a separate rolling two-hour window.
        cutoff = archive.now - 2 * 3_600_000
        start = archive.start
        while start < archive.end:
            states = 'filled,partial-canceled'
            stop = min(start + width, archive.end)
            if start < cutoff:
                stop = min(stop, cutoff)
            else:
                states += ',canceled'
            entries = await history_page(self.api, symbol.lower(), start, stop, states=states)
            start = stop
            for item in entries:
                if order_id(decimal_string(item.get('account-id'))) != account:
                    excluded += 1
                    continue
                if item.get('state') not in states.split(','):
                    raise ValueError('Expected a terminal HTX order')
                archive.add(normalize(item, symbol))
        return archive.report() | {
            'scope': 'completed',
            'excluded': excluded,
            'warning': 'Only the selected cash account. Canceled API orders disappear after two hours. Check open orders separately.',
        }

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        archive = records.FillHistory(symbol, '/v1/order/matchresults', 'created-at', window)
        excluded = 0
        width = 48 * 3600 * 1000
        for start in range(archive.start, archive.end, width):
            items = await history_page(
                self.api, symbol.lower(), start, min(archive.end, start + width)
            )
            for item in items:
                if not text(item.get('source')).startswith('spot-'):
                    excluded += 1
                    continue
                archive.add(fill(item, symbol))
        return archive.report() | {'excluded': excluded}

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        symbol = req.symbol.lower()
        if isinstance(req, m.GetFills):
            data = rows(await self.api.get('/v1/order/matchresults', symbol=symbol, size=req.limit))
            return [
                fill(i, req.symbol)
                for i in records.scoped(data, symbol)
                if text(i.get('source')).startswith('spot-')
            ]
        account = await self.account_id()
        if isinstance(req, m.GetOrder):
            data = [
                row(
                    await self.api.get(PATH + req.order_id)
                    if req.order_id
                    else await self.api.get(PATH + 'getClientOrder', clientOrderId=req.client_id)
                )
            ]
        else:
            data = rows(
                await self.api.get(
                    '/v1/order/openOrders', symbol=symbol, size=req.limit, **{'account-id': account}
                )
            )
        if any(str(i.get('account-id')) != account for i in data):
            raise ValueError('Order belongs to a different account')
        return [normalize(i, req.symbol) for i in records.scoped(data, symbol)]

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        typ = (
            'market'
            if req.order_type == 'market'
            else 'limit-maker'
            if req.post_only
            else {'gtc': 'limit', 'fok': 'limit-fok', 'ioc': 'ioc'}[req.tif]
        )
        data: Row = {
            'symbol': req.symbol.lower(),
            'amount': req.quantity,
            'source': 'spot-api',
            'type': req.side + '-' + typ,
            'client-order-id': client,
        }
        if req.price:
            data['price'] = req.price
        return data

    async def prepare_batch(self, _req: s.Batch) -> None:
        self.authorize()
        if isinstance(_req, s.PlaceBatchOrders):
            await self.account_id()

    async def preflight(self, req: SingleWrite, plan: Row) -> None:
        await super().preflight(req, plan)
        if req.submit and isinstance(req, (s.PlaceOrder, s.PlaceAlgoOrder)):
            await self.account_id()

    def algo_payload(self, req: s.PlaceAlgoOrder, client: str) -> Row:
        (leg,) = req.legs()
        return {
            'symbol': req.symbol.lower(),
            'source': 'spot-api',
            'client-order-id': client,
            'type': req.side + '-stop-limit',
            'amount': req.quantity,
            'price': leg.limit,
            'stop-price': leg.trigger,
            'operator': 'gte' if leg.above else 'lte',
        }

    async def place_algo(self, _req: s.PlaceAlgoOrder, payload: Row, _client: str) -> Ack:
        return await self.submit_cash(payload)

    async def place(self, _req: s.PlaceOrder, payload: Row, _client: str) -> Ack:
        return await self.submit_cash(payload)

    async def submit_cash(self, payload: Row) -> Ack:
        status, reply = await self.api.request(
            PATH + 'place', payload | {'account-id': text(self.spot_id)}
        )
        return receipt(status, reply)

    async def submit_batch(
        self, req: s.Batch, legs: list[OrderRef], bodies: list[Row]
    ) -> list[Ack]:
        if isinstance(req, s.CancelOrder):
            status, reply = await self.api.request(
                PATH + 'batchcancel', {'order-ids': list(req.order_ids)}
            )
            if status != 200 or reply.get('status') != 'ok':
                return []
            return cancellation(legs, row(reply.get('data')))
        data = [body | {'account-id': text(self.spot_id)} for body in bodies]
        status, reply = await self.api.request('/v1/order/batch-orders', data)
        if status != 200 or reply.get('status') != 'ok':
            return []
        results: dict[str, Ack] = {}
        for item in rows(reply.get('data')):
            client = text(item.get('client-order-id'))
            if client in results or item.get('symbol', req.symbol.lower()) != req.symbol.lower():
                return []
            if 'order-id' in item and not item.get('err-code'):
                results[client] = Ack('accepted', order_id(decimal_string(item['order-id'])))
            elif 'order-id' not in item:
                results[client] = receipt(status, item | {'status': 'error'})
            else:
                return []
        return batch.identify(legs, results)

    async def cancel_pair(self, req: m.CancelAllOrders, observed: set[str]) -> str:
        status, reply = await self.api.request(
            PATH + 'batchCancelOpenOrders',
            {
                'symbol': req.symbol.lower(),
                'account-id': text(self.spot_id),
                'size': 100,
            },
        )
        if status != 200 or reply.get('status') != 'ok':
            return 'unknown'
        data = row(reply.get('data'))
        accepted, failed, cursor = (
            data.get('success-count'),
            data.get('failed-count'),
            data.get('next-id'),
        )
        if (
            type(accepted) is not int
            or type(failed) is not int
            or type(cursor) is not int
            or accepted <= 0
            or failed < 0
            or not len(observed) <= accepted + failed <= 100
            or cursor < -1
        ):
            return 'unknown'
        return 'partial' if failed or cursor != -1 else 'accepted'

    async def cancel(self, symbol: str, oid: str) -> Ack:
        self.normalize(symbol)
        status, reply = await self.api.request(PATH + oid + '/submitcancel', {})
        return receipt(status, reply, oid)


def normalize(item: Row, symbol: str) -> Row:
    return records.order(
        item | {'side': side(item)},
        symbol,
        key='id',
        client='client-order-id',
        status='state',
        quantity='amount',
        filled='filled-amount' if 'filled-amount' in item else 'field-amount',
        states=STATES,
        unit='quote' if item.get('type') == 'buy-market' else 'base',
        extra='source price type stop-price operator created-at canceled-at finished-at filled-cash-amount field-cash-amount',
    )


def cancellation(legs: list[OrderRef], data: Row) -> list[Ack]:
    succeeded = data.get('success')
    if not isinstance(succeeded, list):
        return []
    results: dict[str, Ack] = {}
    for key in succeeded:
        oid = order_id(text(key))
        if oid in results:
            return []
        results[oid] = Ack('accepted', oid)
    for item in rows(data.get('failed')):
        oid = order_id(text(item.get('order-id')))
        if oid in results:
            return []
        code = item.get('err-code')
        results[oid] = (
            Ack('rejected', code='order-orderstate-error')
            if code == 'order-orderstate-error'
            else Ack()
        )
    return batch.identify(legs, results)
