"""Bybit V5 USDT options. Order in base units with an explicit orderLinkId."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.cex import options
from votli.cex.bybit import market, read, trade
from votli.cex.bybit.client import ORIGIN, Client
from votli.cex.bybit.fees import fees
from votli.cex.common import Row, number, positive
from votli.cex.interest import observation
from votli.cex.rest import Call, fields, identifier, one, row, text
from votli.cex.runtime import UnsupportedError, emit


if TYPE_CHECKING:
    from votli.cex.orders import Ack


def parse(item: Row) -> m.OptionInstrument:
    code = options.series('bybit', text(item.get('symbol')))
    if (
        item.get('baseCoin') != code.base
        or item.get('quoteCoin') != code.premium
        or item.get('settleCoin') != code.premium
        or item.get('status') != 'Trading'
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
    return m.OptionInstrument(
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


async def instrument(symbol: str) -> m.OptionInstrument:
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

    def payload(self, req: m.PlaceOrder) -> Row:
        data = trade.order(req, self.items[0])
        data.pop('positionIdx')
        return {'category': 'option', **data}

    async def prepare(self) -> None:
        req = self.req
        self.api = Client()
        if (await permissions(self.api))['canTrade'] is not True:
            raise ValueError('Bybit OptionsTrade permission unavailable')
        if isinstance(req, m.CancelOrder):
            oid = req.order_ids[0]
            item = await read.detail(self.api, self.symbol, algo=False, order_id=oid)
            if item.get('orderStatus') not in ('New', 'PartiallyFilled'):
                raise ValueError('Expected an active Bybit option order')
            self.call = Call(
                '/v5/order/cancel',
                method='POST',
                payload={'symbol': self.symbol, 'category': 'option', 'orderId': oid},
            )
            return
        if not isinstance(req, m.PlaceOrder):
            raise UnsupportedError(req.operation)
        positions = await read.positions(self.api, self.symbol)
        pos = one(positions) if positions else {'size': '0'}
        size = number(pos.get('size'))
        if pos.get('positionIdx', 0) != 0 or (size and pos.get('side') not in ('Buy', 'Sell')):
            raise ValueError('Invalid Bybit option position')
        options.exposure(req, -size if pos.get('side') == 'Sell' else size)
        self.call = Call('/v5/order/create', method='POST', payload=self.payload(req))

    async def send(self) -> list[Ack]:
        status, body = await self.call.send(ORIGIN, self.api.sign)
        if status != 200:
            return []
        item = row(body)
        code = item.get('retCode')
        if type(code) is not int or code != 0:
            return [trade.rejected(code)]
        return [trade.receipt(self.items[0], row(item.get('result')), code, self.symbol)]


class BybitOptions(options.Options):
    name = 'bybit'
    capabilities = options.capabilities(
        unit=m.QuantityUnit.BASE,
        market_order=True,
        depth=25,
        recent=100,
        extra=(m.GetPermissions, m.GetFeeRates, m.GetOrderHistory, m.GetFillHistory, m.GetBills),
        position_history_kind='position_history',
    )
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
    async def _permissions() -> int:
        emit(venue='bybit', **await permissions(Client()))
        return 0

    @staticmethod
    async def _read(args: m.ReadRequest) -> int:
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
    async def _write(args: m.WriteRequest) -> int:
        return await OptionOrders(args).run()
