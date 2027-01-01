"""Bybit V5 USDT options. Order in base units with an explicit orderLinkId."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.rest import Call, fields, identifier, one, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.bybit import market, precheck, read, trade
from votli.exchanges.bybit.cancel import NativeCancel
from votli.exchanges.bybit.client import NETWORK, Client
from votli.exchanges.bybit.fees import fees
from votli.products.derivatives import models as dm
from votli.products.derivatives import options
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.interest import observation


if TYPE_CHECKING:
    from votli.products.derivatives.orders import Leg
    from votli.products.receipts import Ack


def parse(item: Row) -> dm.OptionInstrument:
    if item.get('status') != 'Trading':
        raise CatalogExclusionError('unavailable', 'Inactive option series')
    code = options.series('bybit', text(item.get('symbol')))
    if (
        item.get('baseCoin') != code.base
        or item.get('quoteCoin') != code.premium
        or item.get('settleCoin') != code.premium
    ):
        raise ValueError('Unexpected Bybit option series')
    # V5 encodes the strike only in the symbol.
    when = code.verify(
        item.get('deliveryTime'),
        item.get('strike', code.strike),
        {'Call': 'call', 'Put': 'put'}.get(text(item.get('optionsType'))),
    )
    prices = row(item.get('priceFilter'))
    steps = options.bands(prices.get('tickSizeStep'), lower='min', upper='max', tick='tickSize')
    lot = row(item.get('lotSizeFilter'))
    minimum = positive(lot.get('minOrderQty'))
    maximum = positive(lot.get('maxOrderQty'))
    step = positive(lot.get('qtyStep'))
    return dm.OptionInstrument(
        venue='bybit',
        symbol=code.symbol,
        base=code.base,
        quote=code.premium,
        settle=code.premium,
        underlying=code.family,
        option_type=code.kind,
        strike_price=code.strike,
        strike_currency=code.strike_currency,
        premium_currency=code.premium,
        expires_at=when,
        trading_status='Trading',
        quantity_unit=m.QuantityUnit.BASE,
        contract_size=None,
        minimum=minimum,
        step=step,
        limit_max=maximum,
        market_min=minimum,
        market_step=step,
        market_max=maximum,
        price_tick=min(b.tick for b in steps),
        price_bands=steps,
        minimum_price=number(prices.get('minPrice')),
        maximum_price=positive(prices.get('maxPrice')),
    )


async def chain(base: str) -> list[Row]:
    data = await market.instruments(category='option', base=base)
    if any(item.get('baseCoin') != base for item in data):
        raise ValueError('Unexpected Bybit option underlying')
    return data


async def instrument(symbol: str) -> dm.OptionInstrument:
    return parse(await market.product('instruments-info', symbol))


async def interest(symbol: str) -> Row:
    item = await market.product('tickers', symbol)
    return observation(symbol, item.get('symbol'), item.get('openInterest'), None)


async def permissions(api: Client) -> Row:
    key = await api.get('user/query-api')
    read_only = key.get('readOnly')
    rights = row(key.get('permissions')).get('Options')
    if type(read_only) is not int or read_only not in (0, 1) or not isinstance(rights, list):
        raise ValueError('Missing Bybit option permissions')
    return {'authenticated': True, 'canTrade': read_only == 0 and 'OptionsTrade' in rights}


class OptionOrders(options.OptionOrders):
    venue = 'bybit'
    instrument = staticmethod(instrument)
    api: Client
    call: Call

    def payload(self, req: dm.PlaceOrder) -> Row:
        return {'category': 'option', **self.entry(req, self.items[0])}

    @staticmethod
    def entry(req: dm.PlaceOrder | dm.PlaceBatchOrders, leg: Leg) -> Row:
        data = trade.order(req, leg)
        data.pop('positionIdx')
        return data

    async def mark(self, req: dm.PlaceOrder) -> str:
        mark = positive((await market.product('tickers', self.symbol)).get('markPrice'))
        self.items[0].check_prices(req.position_side, mark, mark, tp_type='mark', sl_type='mark')
        return format(mark, 'f')

    async def check(self) -> Row:
        result = await super().check()
        req = self.req
        if isinstance(req, dm.PlaceOrder) and req.protect_full_position:
            leg = self.items[0]
            for trigger in (leg.tp, leg.sl):
                if trigger:
                    options.check_price(self.spec, positive(trigger))
            result['markPrice'] = await self.mark(req)
        return result

    def preview(self, terms: Row) -> Row:
        result = super().preview(terms)
        if isinstance(self.req, dm.PlaceOrder) and self.req.protect_full_position:
            result.update(
                warning='Market exits apply to the entire option position, including earlier fills. Verify each trigger after execution.'
            )
        if isinstance(self.req, dm.PlaceBatchOrders):
            result['nativeOrders'] = [self.entry(self.req, leg) for leg in self.items]
        return result

    @staticmethod
    def request(path: str, entries: list[Row]) -> Call:
        many = len(entries) > 1
        payload: Row = {'request': entries} if many else entries[0]
        return Call(
            '/v5/order/' + path + ('-batch' if many else ''),
            method='POST',
            payload={'category': 'option'} | payload,
        )

    async def snapshots(self) -> list[Row]:
        items = []
        for leg in self.items:
            item = await read.detail(self.api, self.symbol, algo=False, order_id=leg.order_id)
            done = number(item.get('cumExecQty'))
            if (
                item.get('orderStatus') != ('PartiallyFilled' if done else 'New')
                or item.get('orderType') != 'Limit'
                or item.get('placeType') != 'price'
                or item.get('side') not in ('Buy', 'Sell')
                or item.get('positionIdx', 0) != 0
                or item.get('category', 'option') != 'option'
                or item.get('settleCoin', 'USDT') != 'USDT'
                or type(item.get('reduceOnly')) is not bool
                or positive(item.get('leavesQty')) + done != positive(item.get('qty'))
            ):
                raise ValueError('Expected a live Bybit premium order with consistent fills')
            options.amended(
                self.spec,
                leg,
                quantity=item['qty'],
                filled=item['cumExecQty'],
                price=item.get('price'),
            )
            snapshot = fields(item, read.ORDER)
            snapshot.pop('orderIv', None)
            items.append(snapshot)
        return items

    async def prepare(self) -> None:
        req = self.req
        self.api = Client()
        if (await permissions(self.api))['canTrade'] is not True:
            raise ValueError('Bybit OptionsTrade permission unavailable')
        if isinstance(req, (dm.AmendOrder, dm.AmendBatchOrders)):
            current = await self.snapshots()
            if self.spec != await instrument(self.symbol) or current != await self.snapshots():
                raise ValueError('Bybit option terms or order changed')
            self.call = self.request(
                'amend', [trade.amendment(self.symbol, leg) for leg in self.items]
            )
            return
        if isinstance(req, dm.CancelOrder):
            for oid in req.order_ids:
                item = await read.detail(self.api, self.symbol, algo=False, order_id=oid)
                if item.get('orderStatus') not in ('New', 'PartiallyFilled'):
                    raise ValueError('Expected an active Bybit option order')
            self.call = self.request(
                'cancel', [{'symbol': self.symbol, 'orderId': oid} for oid in req.order_ids]
            )
            return
        if not isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders)):
            raise UnsupportedError(req.operation)
        await self.check_position(req)
        self.call = self.request('create', [self.entry(req, i) for i in self.items])

    async def check_position(self, req: dm.PlaceOrder | dm.PlaceBatchOrders) -> None:
        positions = await read.positions(self.api, self.symbol)
        pos = one(positions) if positions else {'size': '0'}
        size = number(pos.get('size'))
        if pos.get('positionIdx', 0) != 0 or (size and pos.get('side') not in ('Buy', 'Sell')):
            raise ValueError('Invalid Bybit option position')
        options.exposure(req, -size if pos.get('side') == 'Sell' else size)
        if isinstance(req, dm.PlaceOrder) and req.protect_full_position:
            if size and any(
                pos.get(k) != '' and number(pos.get(k)) for k in ('takeProfit', 'stopLoss')
            ):
                raise ValueError('Existing option protection could be replaced')
            await self.mark(req)

    async def send(self) -> list[Ack]:
        return await trade.send_orders(self.call, self.api, self.items, self.symbol)


class OptionCancel(NativeCancel):
    async def pending(self) -> tuple[list[str], bool]:
        if self.initial is None and (await permissions(self.api))['canTrade'] is not True:
            raise ValueError('Bybit OptionsTrade permission unavailable')
        return await super().pending()


class BybitOptions(options.Options):
    _account_type = options.Account
    name = 'bybit'
    network_scope = NETWORK
    capabilities = options.capabilities(
        order_precheck='margin_rates',
        fill_history_window_days=7,
        order_history_window_days=7,
        order_client_input=True,
        unit=m.QuantityUnit.BASE,
        market_order=True,
        attached_protection=True,
        attached_market_only=True,
        attached_full_position=True,
        attached_default_trigger='mark',
        depth=25,
        recent=100,
        extra=(
            options.GetGreeks,
            m.GetPermissions,
            m.GetFeeRates,
            m.GetOrderHistory,
            m.GetFillHistory,
            m.GetBills,
            dm.PlaceBatchOrders,
            m.CancelAllOrders,
            dm.AmendOrder,
            dm.AmendBatchOrders,
        ),
        batch_limit=5,
        partial_amend=True,
        amend_batch_limit=5,
        cancel_limit=5,
        cancel_all_kinds=('ordinary',),
        position_history_kind='position_history',
    )
    amend_batch = OptionOrders
    cancellation = OptionCancel
    chain = staticmethod(chain)
    _parse_instrument = staticmethod(parse)
    _instrument = staticmethod(instrument)
    validate_client_id = staticmethod(identifier)
    validate_order_id = staticmethod(identifier)
    _book = staticmethod(market.book)
    _trades = staticmethod(market.trades)
    _interest = staticmethod(interest)
    _reference = staticmethod(market.reference)
    _fees = staticmethod(fees)

    @staticmethod
    async def _greeks(asset: str | None) -> Row:
        query = {'baseCoin': asset} if asset else {}
        reply = await Client().get('asset/coin-greeks', **query)
        return {
            'source': '/v5/asset/coin-greeks',
            'data': options.account_greeks(
                rows(reply.get('list')),
                asset,
                currency='baseCoin',
                fields=('totalDelta', 'totalGamma', 'totalVega', 'totalTheta'),
            ),
        }

    @staticmethod
    async def _permissions() -> int:
        emit(venue='bybit', **await permissions(Client()))
        return 0

    @staticmethod
    async def _read(args: dm.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await instrument(args.symbol)
            item = await market.product('tickers', args.symbol)
            result = {
                'data': [
                    fields(
                        item,
                        'symbol bid1Price ask1Price lastPrice markPrice markIv underlyingPrice indexPrice delta gamma vega theta',
                    )
                ]
            }
        else:
            result = await read.query(Client(), args)
        emit(
            venue='bybit',
            **({'action': args.operation, 'instId': getattr(args, 'symbol', None)} | result),
        )
        return 0

    @staticmethod
    async def _precheck(request: dm.PlaceOrder) -> Row:
        orders = OptionOrders(request)
        await orders.check()
        orders.api, mode = await precheck.account('option', request.margin_mode)
        await orders.check_position(request)
        return await precheck.rates(orders.api, mode, orders.payload(request))

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await OptionOrders(args).run()
