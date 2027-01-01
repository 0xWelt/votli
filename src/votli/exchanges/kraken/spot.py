"""Kraken REST spot by AssetPairs altname, including cash OTO and bracket groups."""

from typing import TYPE_CHECKING
from uuid import uuid4

from votli.core.errors import UnsupportedError
from votli.core.rest import identifier, row, rows, text
from votli.core.values import Row, positive
from votli.exchanges.kraken import market, read
from votli.exchanges.kraken.client import NETWORK, Client
from votli.exchanges.kraken.strategy import KrakenStrategy
from votli.products.market.candles import Grid
from votli.products.market.catalog import CatalogExclusionError
from votli.products.receipts import Ack, OrderRef
from votli.products.spot import models as s
from votli.products.spot.base import GroupAck, Spot, supported


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core import models as m


def failure(status: int, errors: object) -> Ack:
    if (
        status < 500
        and isinstance(errors, list)
        and len(errors) == 1
        and errors[0]
        in (
            'EOrder:Insufficient funds',
            'EOrder:Order minimum not met',
            'EOrder:Cost minimum not met',
            'EOrder:Tick size check failed',
            'EOrder:Invalid price',
            'EAPI:Invalid key',
            'EAPI:Invalid signature',
            'EAPI:Invalid nonce',
            'EGeneral:Permission denied',
        )
    ):
        return Ack('rejected', code=str(errors[0]))
    return Ack()


class KrakenSpot(Spot):
    name = 'kraken'
    strategy = KrakenStrategy
    candle_grid = Grid(week_offset_days=0)
    network_scope = NETWORK
    validate_id = staticmethod(read.txid)
    validate_client = staticmethod(read.client_id)
    validate_algo_id = staticmethod(read.txid)
    capabilities = supported(
        strategy=KrakenStrategy.support,
        display='displayvol',
        permissions='spot_and_margin',
        order_client_input=True,
        exits=('market', 'limit'),
        oco=True,
        algo_types=('oco', 'oto', 'bracket'),
        algo_operations=(s.CancelAlgoOrder,),
        attached='market-or-limit',
        attached_buy=('base',),
        attached_sell=('base',),
        attached_tif=('gtc', 'fok'),
        fill_history=True,
        order_history=True,
        amend='partial',
        bills=True,
        batch_limit=15,
        cancel_limit=50,
        recent_trades_limit=1000,
        book_limit=500,
        intervals=market.INTERVALS,
        candle_window=True,
        candle_retention_limit=market.RETAINED,
        limit=market.RETAINED,
        buy=('base', 'quote'),
        sell=('base',),
    )
    _fees = staticmethod(read.fees)
    api: Client

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.keys: dict[str, str] = {}

    def authorize(self) -> None:
        self.api = Client()

    async def permissions(self) -> Row:
        data = await self.api.get('GetApiKeyInfo')
        if 'api_key' in data and data['api_key'] != self.api.key:
            raise ValueError('Kraken API key mismatch')
        flags = data.get('permissions')
        if flags is None:
            return {}
        if not isinstance(flags, list) or not all(isinstance(v, str) and v.strip() for v in flags):
            raise ValueError('Invalid Kraken permissions')
        return {
            'canReadFunds': 'query-funds' in flags,
            'canReadOpenOrders': 'query-open-trades' in flags,
            'canTrade': 'modify-trades' in flags,
            'canWithdraw': 'withdraw-funds' in flags,
        }

    async def catalog(self, symbol: str | None) -> list[Row]:
        data = await market.catalog(symbol)
        if symbol and len(data) == 1 and data[0].get('altname') == symbol:
            self.keys[symbol] = text(data[0].get('nativeKey'))
        return data

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        if (
            entry.get('aclass_base') != 'currency'
            or entry.get('aclass_quote') != 'currency'
            or entry.get('lot_multiplier') != 1
        ):
            raise ValueError('Expected a Kraken currency pair')
        status = entry.get('status')
        if status not in ('online', 'post_only', 'limit_only'):
            raise CatalogExclusionError('unavailable', 'Unavailable Kraken pair')
        base, quote = text(entry.get('wsname')).split('/')
        kinds = (
            ('LIMIT_MAKER',)
            if status == 'post_only'
            else ('LIMIT', 'LIMIT_MAKER')
            if status == 'limit_only'
            else ('LIMIT', 'MARKET', 'LIMIT_MAKER')
        )
        pair = cls.pair(entry | {'lhs': base, 'rhs': quote}, 'altname', 'lhs', 'rhs')
        return s.Instrument(
            **pair,
            price_tick=positive(entry.get('tick_size')),
            minimum=positive(entry.get('ordermin')),
            step=s.precision(entry.get('lot_decimals')),
            quote_step=s.precision(entry.get('cost_decimals')),
            min_notional=s.optional(entry.get('costmin')),
            market_min_notional=s.optional(entry.get('costmin')),
            order_types=kinds,
            display_allowed=status != 'post_only',
            display_max_parts=15,
        )

    async def ticker(self, symbol: str) -> Row:
        return await market.ticker(symbol, self.keys[symbol])

    async def bars(self, req: m.GetCandles) -> list[Row]:
        return await market.candles(req, self.keys[req.symbol])

    async def _trades(self, req: m.GetRecentTrades) -> Row:
        return await market.prints(req, self.keys[req.symbol])

    async def _book(self, req: m.GetOrderBook) -> Row:
        return await market.book(req, self.keys[req.symbol])

    async def balance(self, asset: str | None) -> list[Row]:
        return await read.balances(self.api, asset)

    async def bills(self, asset: str) -> Row:
        return await read.bills(self.api, asset)

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        if symbol not in self.keys:
            await self.instrument(symbol)
        return await read.order_history(self.api, symbol, self.keys[symbol], window)

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        if symbol not in self.keys:
            await self.instrument(symbol)
        return await read.fill_history(self.api, symbol, self.keys[symbol], window)

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        if req.symbol not in self.keys:
            await self.instrument(req.symbol)
        return await read.orders(self.api, req, self.keys[req.symbol])

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        data: Row = {
            'pair': req.symbol,
            'type': req.side,
            'ordertype': req.order_type,
            'volume': req.quantity,
            'cl_ord_id': client,
        }
        if req.display_quantity is not None:
            data.update(ordertype='iceberg', displayvol=req.display_quantity)
        if req.unit == 'quote':
            data['oflags'] = 'viqc'
        if req.price:
            data['price'] = req.price
            if req.post_only:
                data['oflags'] = 'post'
            else:
                data['timeinforce'] = req.tif.upper()
        if not req.attached:
            return data
        exits = exit_orders(req, 'sell' if req.side == 'buy' else 'buy')
        if len({client, *(leg['cl_ord_id'] for leg in exits)}) != len(exits) + 1:
            raise ValueError('Duplicate Kraken client order ID')
        return {
            'group_type': 'oto' if len(exits) == 1 else 'bracket',
            'primary_order': data,
            'orders': exits,
        }

    def algo_payload(self, req: s.PlaceAlgoOrder, client: str) -> Row:
        exits = exit_orders(req, req.side)
        exits[0]['cl_ord_id'] = client
        if len(exits) == 1:
            return exits[0]
        if exits[1]['cl_ord_id'] == client:
            raise ValueError('Duplicate Kraken client order ID')
        return {'group_type': 'oco', 'orders': exits}

    async def place_algo(self, req: s.PlaceAlgoOrder, payload: Row, _client: str) -> Ack:
        return await self.submit_cash(payload, 2 if len(req.legs()) == 2 else 0)

    async def place(self, req: s.PlaceOrder, payload: Row, _client: str) -> Ack:
        return await self.submit_cash(
            payload, (3 if req.tp and req.sl else 2) if req.attached else 0
        )

    async def submit_cash(self, payload: Row, group_size: int) -> Ack:
        if group_size:
            status, reply = await self.api.request('AddGroup', **payload)
            if status != 200 or reply.get('error') != []:
                return failure(status, reply.get('error'))
            return group_result(row(reply.get('result')), group_size)
        status, reply = await self.api.request('AddOrder', **payload)
        if status == 200 and reply.get('error') == []:
            ids = row(reply.get('result')).get('txid')
            if isinstance(ids, list) and len(ids) == 1:
                return Ack('accepted', read.txid(text(ids[0])))
            return Ack()
        return failure(status, reply.get('error'))

    async def active_algo(self, req: s.CancelAlgoOrder) -> Row:
        data = row((await self.api.get('OpenOrders')).get('open'))
        group = read.active_group(req, self.keys[req.symbol], data)
        members = tuple(text(item['ordId']) for item in rows(group['orders']))
        return group | {'groupLookups': self.group_lookups(req.symbol, members)}

    async def cancel_algo(self, req: s.CancelAlgoOrder, current: Row) -> Ack:
        expected = {text(item['ordId']) for item in rows(current['orders'])}
        status, reply = await self.api.request('CancelGroup', group_id=req.algo_id)
        if status != 200 or reply.get('error') != []:
            return Ack() if reply.get('result') else failure(status, reply.get('error'))
        result = row(reply.get('result'))
        ids = result.get('order_ids')
        if not isinstance(ids, list) or result.get('group_id', req.algo_id) != req.algo_id:
            return Ack()
        members = tuple(read.txid(text(oid)) for oid in ids)
        if len(members) != len(expected) or set(members) != expected:
            return Ack()
        return GroupAck('accepted', req.algo_id, group_id=req.algo_id, member_ids=members)

    async def active(self, symbol: str, oid: str) -> Row:
        current = await super().active(symbol, oid)
        if any(current.get(key) for key in ('group_role', 'group_type', 'group_id')):
            raise UnsupportedError(
                'A group edit or cancellation can affect other orders',
                capability='group_management',
            )
        return current

    def limit_terms(self, current: Row) -> tuple[str, bool]:
        if current.get('orderType') != 'limit':
            raise ValueError('Expected a Kraken cash limit')
        return text(current.get('limitPrice')), 'post' in str(current.get('oflags', '')).split(',')

    def amendment(self, req: s.AmendOrder, current: Row | None) -> Row:
        data: Row = {'txid': read.txid(req.order_id), 'pair': req.symbol}
        if req.price is not None:
            data['limit_price'] = req.price
            if current and self.limit_terms(current)[1]:
                data['post_only'] = True
        if req.quantity is not None:
            data['order_qty'] = req.quantity
        return data

    async def amend(self, req: s.AmendOrder, payload: Row) -> Ack:
        status, reply = await self.api.request('AmendOrder', **payload)
        if status == 200 and reply.get('error') == []:
            result = row(reply.get('result'))
            if result.get('txid', req.order_id) != req.order_id:
                return Ack()
            return Ack('accepted', req.order_id, amend_id=identifier(text(result.get('amend_id'))))
        return failure(status, reply.get('error')) if not reply.get('result') else Ack()

    async def check_cancellations(self, req: s.CancelOrder) -> None:
        result = await self.api.get('QueryOrders', txid=','.join(req.order_ids))
        if set(result) != set(req.order_ids):
            raise ValueError('Kraken returned different orders')
        for oid, raw in result.items():
            item = row(raw)
            data = read.parse(item, req.symbol, self.keys[req.symbol], oid)
            if data.get('state') not in ('live', 'partially_filled') or item.get('group_id'):
                raise ValueError('Expected independent active cash orders')

    async def submit_batch(
        self, req: s.Batch, legs: list[OrderRef], bodies: list[Row]
    ) -> list[Ack]:
        cancel = isinstance(req, s.CancelOrder)
        if isinstance(req, s.CancelOrder):
            status, reply = await self.api.request('CancelOrderBatch', orders=list(req.order_ids))
        else:
            items = [{k: v for k, v in i.items() if k != 'pair'} for i in bodies]
            status, reply = await self.api.request('AddOrderBatch', pair=req.symbol, orders=items)
        if status != 200 or reply.get('error') != []:
            return (
                [failure(status, reply.get('error'))] * len(legs) if not reply.get('result') else []
            )
        result = row(reply.get('result'))
        if cancel:
            count = result.get('count')
            if type(count) is not int or count != len(legs):
                return []
            return [Ack('accepted', leg.order_id) for leg in legs]
        responses = rows(result.get('orders'))
        if len(responses) != len(legs):
            return []
        # Kraken specifies that this array is in request order.
        return [
            submission(leg, item, req.symbol) for leg, item in zip(legs, responses, strict=True)
        ]

    async def cancel(self, symbol: str, oid: str) -> Ack:
        status, reply = await self.api.request('CancelOrder', pair=symbol, txid=read.txid(oid))
        if status == 200 and reply.get('error') == []:
            count = row(reply.get('result')).get('count')
            return Ack('accepted', oid) if type(count) is int and count == 1 else Ack()
        return failure(status, reply.get('error'))


def submission(leg: OrderRef, item: Row, symbol: str) -> Ack:
    if item.get('cl_ord_id', leg.client_id) != leg.client_id or item.get('pair', symbol) != symbol:
        return Ack()
    if item.get('error'):
        return Ack() if item.get('txid') else failure(200, [item['error']])
    return Ack('accepted', read.txid(text(item.get('txid'))))


def exit_orders(req: s.PlaceOrder | s.PlaceAlgoOrder, side: str) -> list[Row]:
    return [
        {
            'pair': req.symbol,
            'type': side,
            'volume': req.quantity,
            'ordertype': kind if limit is None else kind + '-limit',
            'trigger': 'last',
            'price': trigger,
            'cl_ord_id': uuid4().hex,
            **({'price2': limit} if limit is not None else {}),
        }
        for kind, trigger, limit in (
            ('take-profit', req.tp, req.tp_limit),
            ('stop-loss', req.sl, req.sl_limit),
        )
        if trigger is not None
    ]


def group_result(reply: Row, expected: int) -> Ack:
    group = read.txid(text(reply.get('group_id')))
    ids = reply.get('order_ids')
    if not isinstance(ids, list) or len(ids) != expected:
        return Ack()
    members = tuple(read.txid(text(oid)) for oid in ids)
    if len(set(members)) != expected or group in members:
        return Ack()
    # Kraken includes templates, and does not promise the parent's position.
    return GroupAck('accepted', group_id=group, member_ids=members)
