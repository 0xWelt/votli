"""Coinbase Advanced Trade spot orders. Use explicit sizes, never route to margin."""

from typing import TYPE_CHECKING
from uuid import uuid4

from votli.core.errors import UnsupportedError
from votli.core.rest import identifier, one, row, rows, text
from votli.core.values import Row, positive
from votli.exchanges.coinbase import market, preview, read
from votli.exchanges.coinbase.client import NETWORK, Client, public
from votli.products.market.candles import Grid
from votli.products.market.catalog import CatalogExclusionError
from votli.products.receipts import Ack, OrderRef
from votli.products.spot import batch
from votli.products.spot import models as s
from votli.products.spot.base import Spot, supported


if TYPE_CHECKING:
    from votli.core import models as m


def configuration(req: s.PlaceOrder) -> Row:
    qty: Row = {req.unit + '_size': req.quantity}
    if req.order_type == 'market':
        return {'market_market_ioc': qty}
    key = {'gtc': 'limit_limit_gtc', 'ioc': 'sor_limit_ioc', 'fok': 'limit_limit_fok'}[req.tif]
    qty['limit_price'] = req.price
    if req.tif == 'gtc':
        qty['post_only'] = req.post_only
    return {key: qty}


class CoinbaseSpot(Spot):
    candle_grid = Grid()
    name = 'coinbase'
    network_scope = NETWORK
    batch_read_delay = 0.06
    separator = '-'
    validate_id = staticmethod(identifier)
    capabilities = supported(
        permissions='portfolio',
        order_precheck='order_preview',
        amend_precheck='edit_preview',
        order_client_input=True,
        buy_bracket=True,
        exits=('limit',),
        bracket_sides=('sell',),
        fill_history=True,
        order_history=True,
        cancel_limit=None,
        amend='both',
        recent_trades_limit=100,
        book_limit=100,
        candle_window=True,
        intervals=market.INTERVALS,
        limit=350,
        buy=('base', 'quote'),
        sell=('base',),
    )
    api: Client
    _fees = staticmethod(read.fees)
    _book = staticmethod(market.book)
    _trades = staticmethod(market.prints)
    bars = staticmethod(market.candles)
    catalog = staticmethod(market.catalog)

    def authorize(self) -> None:
        self.api = Client()

    async def permissions(self) -> Row:
        data = await self.api.get('key_permissions')
        return {
            'canRead': data.get('can_view'),
            'canTrade': data.get('can_trade'),
            'canTransfer': data.get('can_transfer'),
        }

    @staticmethod
    def new_id() -> str:
        return str(uuid4())

    @classmethod
    def parse(cls, entry: Row) -> s.Instrument:
        if (
            entry.get('product_type') != 'SPOT'
            or entry.get('status') != 'online'
            or any(
                entry.get(k) is not False
                for k in (
                    'is_disabled',
                    'trading_disabled',
                    'cancel_only',
                    'auction_mode',
                    'view_only',
                )
            )
        ):
            raise CatalogExclusionError('unavailable', 'Unavailable Coinbase spot pair')
        types = ['LIMIT_MAKER']
        if entry.get('post_only') is False:
            types.append('LIMIT')
            if entry.get('limit_only') is False:
                types.append('MARKET')
        maximum = positive(entry.get('base_max_size'))
        notional = positive(entry.get('quote_min_size'))
        quote_max = positive(entry.get('quote_max_size'))
        return s.Instrument(
            **cls.pair(entry, 'product_id', 'base_currency_id', 'quote_currency_id'),
            price_tick=positive(entry.get('price_increment')),
            step=positive(entry.get('base_increment')),
            minimum=positive(entry.get('base_min_size')),
            market_max=maximum,
            limit_max=maximum,
            quote_step=positive(entry.get('quote_increment')),
            min_notional=notional,
            max_notional=quote_max,
            market_min_notional=notional,
            market_max_notional=quote_max,
            order_types=tuple(types),
        )

    async def ticker(self, symbol: str) -> Row:
        item = await public('products/' + symbol)
        if self.parse(item).symbol != symbol:
            raise ValueError('Coinbase product mismatch')
        return {'lastPrice': text(item.get('price'))}

    async def balance(self, asset: str | None) -> list[Row]:
        return await read.balance(self.api, asset)

    async def order_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        return await read.order_history(self.api, symbol, window)

    async def fill_history(self, symbol: str, window: tuple[int, int] | None) -> Row:
        return await read.fill_history(self.api, symbol, window)

    async def orders(self, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
        return await read.orders(self.api, req)

    def prepare_order(self, req: s.PlaceOrder | s.PlaceAlgoOrder, client: str, plan: Row) -> Row:
        payload = super().prepare_order(req, client, plan)
        if isinstance(req, s.PlaceOrder) and req.client_id is not None:
            plan['clientIdNotice'] = (
                'Coinbase can return an existing order for a reused client ID. Check its terms before attributing fills.'
            )
        return payload

    def validate(self, req: m.Request) -> None:
        super().validate(req)
        if isinstance(req, s.PlaceOrder) and req.precheck and req.client_id is not None:
            raise UnsupportedError(
                'Coinbase order previews exclude client IDs', capability='order_precheck'
            )

    async def _precheck(self, request: s.PlaceOrder) -> Row:
        self.authorize()
        return await preview.order(self.api, request, self.terms(request))

    def payload(self, req: s.PlaceOrder, client: str) -> Row:
        return self.terms(req) | {'client_order_id': client}

    @staticmethod
    def terms(req: s.PlaceOrder) -> Row:
        data: Row = {
            'product_id': req.symbol,
            'side': req.side.upper(),
            'order_configuration': configuration(req),
        }
        if req.bracket:
            limit, stop = req.bracket
            data['attached_order_configuration'] = {
                'trigger_bracket_gtc': {'limit_price': limit, 'stop_trigger_price': stop}
            }
        return data

    def algo_payload(self, req: s.PlaceAlgoOrder, client: str) -> Row:
        if req.bracket:
            limit, stop = req.bracket[:2]
            config = {
                'trigger_bracket_gtc': {
                    'base_size': req.quantity,
                    'limit_price': limit,
                    'stop_trigger_price': stop,
                }
            }
        else:
            (leg,) = req.legs()
            config = {
                'stop_limit_stop_limit_gtc': {
                    'base_size': req.quantity,
                    'limit_price': leg.limit,
                    'stop_price': leg.trigger,
                    'stop_direction': 'STOP_DIRECTION_STOP_UP'
                    if leg.above
                    else 'STOP_DIRECTION_STOP_DOWN',
                }
            }
        return {
            'product_id': req.symbol,
            'side': req.side.upper(),
            'client_order_id': client,
            'order_configuration': config,
        }

    async def place_algo(self, req: s.PlaceAlgoOrder, payload: Row, client: str) -> Ack:
        return await self.submit_cash(req, payload, client)

    async def place(self, req: s.PlaceOrder, payload: Row, client: str) -> Ack:
        return await self.submit_cash(req, payload, client)

    async def submit_cash(
        self, req: s.PlaceOrder | s.PlaceAlgoOrder, payload: Row, client: str
    ) -> Ack:
        status, data = await self.api.post('orders', payload)
        if status == 200 and data.get('success') is True:
            item = row(data.get('success_response'))
            if (
                item.get('client_order_id') == client
                and item.get('side') == req.side.upper()
                and item.get('product_id') == req.symbol
            ):
                return Ack('accepted', identifier(text(item.get('order_id'))))
        if status < 500 and data.get('success') is False:
            code = row(data.get('error_response')).get('error')
            if code in (
                'INSUFFICIENT_FUND',
                'INSUFFICIENT_FUNDS',
                'INVALID_ARGUMENT',
                'INVALID_PRODUCT_ID',
                'INVALID_SIZE_PRECISION',
                'INVALID_PRICE_PRECISION',
                'INVALID_ORDER_CONFIGURATION',
            ):
                return Ack('rejected', code=str(code))
        return Ack()

    def limit_terms(self, current: Row) -> tuple[str, bool]:
        if current.get('configuration') not in (
            'limit_limit_gtc',
            'limit_limit_gtd',
        ) or current.get('hasAttached'):
            raise ValueError('Expected a resting Coinbase limit without attached orders')
        return text(current.get('limit_price')), current.get('post_only') is True

    def amendment(self, req: s.AmendOrder, _current: Row | None) -> Row:
        return {'order_id': req.order_id, 'price': text(req.price), 'size': text(req.quantity)}

    async def _amend_precheck(self, request: s.AmendOrder, current: Row) -> Row:
        return await preview.edit(self.api, request, current, self.amendment(request, current))

    async def amend(self, req: s.AmendOrder, payload: Row) -> Ack:
        status, reply = await self.api.post('orders/edit', payload)
        if (
            status >= 500
            or reply.get('order_id', req.order_id) != req.order_id
            or reply.get('product_id', req.symbol) != req.symbol
        ):
            return Ack()
        if status == 200 and reply.get('success') is True and reply.get('errors') in (None, []):
            return Ack('accepted', req.order_id)
        if reply.get('success') is False and rows(reply.get('errors')):
            return Ack('rejected', code='edit_failed')
        return Ack()

    async def submit_batch(
        self, req: s.Batch, legs: list[OrderRef], _bodies: list[Row]
    ) -> list[Ack]:
        if not isinstance(req, s.CancelOrder):
            return []
        status, reply = await self.api.post(
            'orders/batch_cancel', {'order_ids': list(req.order_ids)}
        )
        results: dict[str, Ack] = {}
        if status != 200:
            return []
        for entry in rows(reply.get('results')):
            oid = identifier(text(entry.get('order_id')))
            if oid in results or entry.get('product_id', req.symbol) != req.symbol:
                return []
            results[oid] = cancellation(entry, oid)
        return batch.identify(legs, results)

    async def cancel(self, symbol: str, oid: str) -> Ack:
        status, reply = await self.api.post('orders/batch_cancel', {'order_ids': [oid]})
        result = one(rows(reply.get('results')))
        if (
            status != 200
            or result.get('order_id') != oid
            or result.get('product_id', symbol) != symbol
        ):
            return Ack()
        return cancellation(result, oid)


def cancellation(entry: Row, oid: str) -> Ack:
    if entry.get('success') is True and entry.get('failure_reason') in (
        None,
        '',
        'UNKNOWN_CANCEL_FAILURE_REASON',
    ):
        return Ack('accepted', oid)
    if entry.get('success') is False and entry.get('failure_reason') not in (
        None,
        '',
        'UNKNOWN_CANCEL_FAILURE_REASON',
    ):
        return Ack('rejected', code='cancel_failed')
    return Ack()
