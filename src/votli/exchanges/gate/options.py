"""Gate USDT options. Contract size is signed and only numeric IDs support direct lookup."""

import time
from decimal import Decimal

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.exchange import Operation, Registry
from votli.core.rest import Call, decimal_string, fields, one, recent_limit, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.gate import dated_history, option_bills, read, trade
from votli.exchanges.gate.cancel import NativeCancel
from votli.exchanges.gate.client import NETWORK, ORIGIN, OptionClient, client_id, get
from votli.exchanges.gate.client import OPTIONS as PREFIX
from votli.exchanges.gate.close import NativeClose
from votli.products.derivatives import models as dm
from votli.products.derivatives import options
from votli.products.derivatives.account import Account as DerivativeAccount
from votli.products.derivatives.positions import net_size
from votli.products.fees import rate
from votli.products.market.book import snapshot
from votli.products.market.candles import Grid, candle
from votli.products.market.interest import observation
from votli.products.market.prints import report
from votli.products.market.prints import trade as print_trade
from votli.products.receipts import Ack


INTERVALS = {
    '1m': 60,
    '5m': 300,
    '15m': 900,
    '30m': 1800,
    '1h': 3600,
    '4h': 14400,
    '8h': 28800,
    '1d': 86400,
}
POSITION = 'underlying contract size entry_price mark_price mark_iv realised_pnl unrealised_pnl pending_orders delta gamma vega theta'
FILL = 'id create_time contract order_id size price underlying_price role'


async def chain(base: str) -> list[Row]:
    family = base + '_USDT'
    data = rows(await get(Call(PREFIX + 'contracts', {'underlying': family})))
    if any(i.get('underlying') != family for i in data):
        raise ValueError('Unexpected Gate option family')
    return data


def parse(item: Row) -> dm.OptionInstrument:
    code = options.series('gate', text(item.get('name')))
    call = item.get('is_call')
    if (
        item.get('underlying') != code.family
        or item.get('is_active') is not True
        or type(call) is not bool
    ):
        raise ValueError('Inactive or mismatched Gate option')
    when = code.verify(
        str(item.get('expiration_time')) + '000',
        item.get('strike_price'),
        'call' if call else 'put',
    )
    minimum = positive(decimal_string(item.get('order_size_min')))
    maximum = positive(decimal_string(item.get('order_size_max')))
    if minimum % 1 or maximum % 1:
        raise ValueError('Expected whole Gate option contracts')
    return dm.OptionInstrument(
        venue='gate',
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
        trading_status='active',
        quantity_unit=m.QuantityUnit.CONTRACT,
        contract_size=positive(item.get('multiplier')),
        contract_value_currency=code.base,
        minimum=minimum,
        step=Decimal(1),
        limit_max=maximum,
        market_min=minimum,
        market_step=Decimal(1),
        market_max=maximum,
        price_tick=positive(item.get('order_price_round')),
        minimum_price=number(item.get('mark_price_down')),
        maximum_price=positive(item.get('mark_price_up')),
        public_fee_rates=(
            {name: rate(item[name + '_fee_rate']) for name in ('maker', 'taker')}
            if 'maker_fee_rate' in item and 'taker_fee_rate' in item
            else None
        ),
    )


async def instrument(symbol: str) -> dm.OptionInstrument:
    spec = parse(row(await get(Call(PREFIX + 'contracts/' + symbol))))
    if spec.symbol != symbol:
        raise ValueError('Unexpected Gate option')
    return spec


async def ticker(symbol: str) -> Row:
    family = options.series('gate', symbol).family
    item = one(
        rows(await get(Call(PREFIX + 'tickers', {'underlying': family, 'contract': symbol})))
    )
    if item.get('name') != symbol:
        raise ValueError('Unexpected Gate option ticker')
    return item


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    item = await ticker(symbol)
    return item.get('index_price' if index else 'mark_price'), None


async def interest(symbol: str) -> Row:
    item = await ticker(symbol)
    return observation(
        symbol, item.get('name'), item.get('position_size'), None, scope='long_positions'
    )


async def book(req: m.GetOrderBook) -> Row:
    data = row(
        await get(
            Call(
                PREFIX + 'order_book',
                {'contract': req.symbol, 'limit': req.limit, 'with_id': 'true'},
            )
        )
    )

    def side(key: str) -> list[list[object]]:
        return [[i.get('p'), i.get('s')] for i in rows(data.get(key))]

    return snapshot(
        req,
        side('bids'),
        side('asks'),
        int(number(decimal_string(data.get('update'))) * 1000),
        data.get('id'),
    )


async def trades(req: m.GetRecentTrades) -> Row:
    data = rows(await get(Call(PREFIX + 'trades', {'contract': req.symbol, 'limit': req.limit})))
    result = []
    for item in data:
        qty = options.net(item.get('size'))
        result.append(
            print_trade(
                req,
                item.get('contract'),
                item.get('id'),
                item.get('price'),
                abs(qty),
                'buy' if qty > 0 else 'sell',
                int(number(decimal_string(item.get('create_time'))) * 1000),
            )
        )
    return report(req, result)


async def candles(req: m.GetCandles) -> list[Row]:
    symbol, interval, limit = req.symbol, req.interval, req.limit
    # A limit without an explicit time range can return the oldest bars.
    if window := req.window():
        start, end = window[0] // 1000, (window[1] - 1) // 1000
    else:
        end = time.time_ns() // 1_000_000_000
        span = INTERVALS[interval]
        start = end // span * span - (limit - 1) * span
    data = rows(
        await get(
            Call(
                PREFIX + 'candlesticks',
                {'contract': symbol, 'interval': interval, 'from': start, 'to': end},
            )
        )
    )
    return [
        candle(
            [
                str(i.get('t')) + '000',
                i.get('o'),
                i.get('h'),
                i.get('l'),
                i.get('c'),
                decimal_string(i.get('v')),
            ],
            quote_at=None,
        )
        for i in data
    ]


async def positions(api: OptionClient, symbol: str) -> list[Row]:
    family = options.series('gate', symbol).family
    items = rows(await api.get('positions', underlying=family))
    if any(
        options.series('gate', text(i.get('contract'))).family != family
        or i.get('underlying', family) != family
        for i in items
    ):
        raise ValueError('Unexpected Gate position family')
    return [i for i in items if i['contract'] == symbol]


async def detail(api: OptionClient, symbol: str, oid: str) -> Row:
    item = read.scoped(row(await api.get('orders/' + oid)), symbol)
    if read.order_id(item) != oid:
        raise ValueError('Gate option ID mismatch')
    return item


async def account(api: OptionClient) -> Row:
    item = row(await api.get('accounts'))
    if item.get('currency') != 'USDT':
        raise ValueError('Unexpected Gate options currency')
    return item


async def query(api: OptionClient, req: dm.ReadRequest) -> Row:
    if isinstance(req, m.GetBalance):
        item = await account(api)
        return {
            'data': [
                fields(
                    item,
                    'currency total equity available initial_margin maintenance_margin unrealised_pnl',
                )
            ]
        }
    if isinstance(req, m.GetPositions):
        return {'data': [fields(i, POSITION) for i in await positions(api, req.symbol)]}
    if isinstance(req, m.GetOrder):
        return {'data': [read.order(await detail(api, req.symbol, text(req.order_id)), algo=False)]}
    if not isinstance(req, (m.GetFills, m.GetOpenOrders)):
        raise UnsupportedError(req.operation)
    limit = recent_limit(req.limit, 100)
    fills = isinstance(req, m.GetFills)
    params: Row = {
        'contract': req.symbol,
        'underlying': options.series('gate', req.symbol).family,
        'limit': limit,
    }
    if not fills:
        params['status'] = 'open'
    path = 'my_trades' if fills else 'orders'
    items = [read.scoped(i, req.symbol) for i in rows(await api.get(path, **params))]
    if len(items) > limit or (not fills and any(i.get('status') != 'open' for i in items)):
        raise ValueError('Unexpected Gate order page')
    return {
        'data': [fields(i, FILL) if fills else read.order(i, algo=False) for i in items],
        'possiblyTruncated': len(items) == limit,
    }


class OptionOrders(options.OptionOrders):
    venue = 'gate'
    instrument = staticmethod(instrument)
    client_lookup = False
    new_id = staticmethod(trade.GateOrders.new_id)
    api: OptionClient
    call: Call

    original: Row

    async def snapshot(self, req: dm.AmendOrder) -> Row:
        item = await detail(self.api, self.symbol, req.order_id)
        size = options.net(item.get('size'))
        left = abs(options.net(item.get('left')))
        if (
            item.get('status') != 'open'
            or item.get('is_close') is not False
            or type(item.get('is_reduce_only')) is not bool
            or item.get('tif') not in ('gtc', 'poc')
            or not size
            or size % 1
            or not left
            or left > abs(size)
        ):
            raise ValueError('Expected a live Gate limit option')
        if left != abs(size):
            raise UnsupportedError(
                'Gate option edit size after partial fills is ambiguous',
                capability='amend_unfilled_only',
            )
        options.amended(
            self.spec,
            self.items[0],
            quantity=format(abs(size), 'f'),
            filled='0',
            price=item.get('price'),
        )
        return read.order(item, algo=False)

    async def amend(self, req: dm.AmendOrder) -> Call:
        self.original = await self.snapshot(req)
        total = int(positive(req.quantity))
        size = -total if options.net(self.original.get('size')) < 0 else total
        spec = await instrument(self.symbol)
        # Price bands can move with the mark. Validate the requested premium again.
        if spec.expires_at != self.spec.expires_at or spec.contract_size != self.spec.contract_size:
            raise ValueError('Gate option changed')
        options.check_quantity(spec, req.quantity)
        options.check_price(spec, positive(req.price))
        if self.original != await self.snapshot(req):
            raise ValueError('Gate order changed before amendment')
        return Call(
            PREFIX + 'orders/' + req.order_id,
            method='PUT',
            payload={'contract': self.symbol, 'price': req.price, 'size': size},
        )

    def payload(self, req: dm.PlaceOrder) -> Row:
        quantity = positive(req.quantity)
        if quantity % 1:
            raise ValueError('Gate options require whole contracts')
        return {
            'contract': self.symbol,
            'size': int(quantity) if req.side == 'buy' else -int(quantity),
            'price': req.price or '0',
            'tif': ('poc' if req.post_only else req.tif) if req.price else 'ioc',
            'text': self.items[0].client_id,
            'reduce_only': req.action == 'close',
        }

    async def prepare(self) -> None:
        self.api = OptionClient()
        req = self.req
        if isinstance(req, dm.AmendOrder):
            self.call = await self.amend(req)
            return
        if isinstance(req, dm.CancelOrder):
            oid = req.order_ids[0]
            if (await detail(self.api, self.symbol, oid)).get('status') != 'open':
                raise ValueError('Gate option order is no longer active')
            self.call = Call(PREFIX + 'orders/' + oid, method='DELETE')
            return
        if not isinstance(req, dm.PlaceOrder):
            raise UnsupportedError(req.operation)
        items = await positions(self.api, self.symbol)
        options.exposure(req, options.net(one(items).get('size') if items else '0'))
        self.call = Call(PREFIX + 'orders', method='POST', payload=self.payload(req))

    async def send(self) -> list[Ack]:
        status, raw = await self.call.send(ORIGIN, self.api.sign)
        data = row(raw)
        if status not in (200, 201):
            return [trade.reject(data.get('label'))] if 400 <= status < 500 else []
        oid = read.order_id(read.scoped(data, self.symbol))
        if isinstance(self.req, dm.CancelOrder):
            if (
                oid != self.items[0].order_id
                or data.get('status') != 'finished'
                or data.get('finish_as') != 'cancelled'
            ):
                return []
        elif isinstance(self.req, dm.AmendOrder):
            if (
                oid != self.req.order_id
                or data.get('status') not in ('open', 'finished')
                or data.get('is_reduce_only') is not self.original['is_reduce_only']
                or data.get('is_close') is not False
                or options.net(data.get('size')) != options.net(row(self.call.payload)['size'])
                or positive(data.get('price')) != positive(self.req.price)
            ):
                return []
        elif (
            data.get('text') != self.items[0].client_id
            or data.get('status') not in ('open', 'finished')
            or options.net(data.get('size')) != options.net(row(self.call.payload)['size'])
            or data.get('is_reduce_only') is not (self.req.action == 'close')
        ):
            return []
        return [Ack('accepted', oid)]


class OptionClose(NativeClose):
    def __init__(self, req: dm.ClosePosition):
        super().__init__(req)
        self.payload['size'] = 0

    async def authorize(self) -> None:
        self.api = self.session = OptionClient()
        await account(self.session)

    async def position(self) -> Decimal:
        items = await positions(self.session, self.symbol)
        if not items:
            return Decimal(0)
        return net_size(decimal_string(one(items).get('size')), self.side)


class OptionCancel(NativeCancel):
    def __init__(self, req: m.CancelAllOrders):
        super().__init__(req, OptionClient())


OPERATIONS: Registry = {group: dict(actions) for group, actions in options.OPERATIONS.items()}


class Account(DerivativeAccount):
    _registry = OPERATIONS
    get_greeks = Operation(options.GetGreeks)
    get_bills = Operation(option_bills.GetBills)


class Market(options.Market):
    _registry = OPERATIONS


class Trade(options.Trade):
    _registry = OPERATIONS


class GateOptions(options.Options[Account]):
    operations = OPERATIONS
    market_type = Market
    _account_type = Account
    trade_type = Trade
    candle_grid = Grid()
    name = 'gate'
    network_scope = NETWORK
    capabilities = options.capabilities(
        unit=m.QuantityUnit.CONTRACT,
        fill_history_window_days=7,
        order_history_window_days=7,
        client_lookup=False,
        extra=(
            m.GetPermissions,
            option_bills.GetBills,
            m.GetOrderHistory,
            m.GetFillHistory,
            dm.AmendOrder,
            m.CancelAllOrders,
            dm.ClosePosition,
        ),
        cancel_all_kinds=('ordinary',),
        close_position_method='close-order',
        position_history_kind='position_close',
        amend_unfilled_only=True,
        market_order=True,
        candle_window=True,
        intervals=tuple(INTERVALS),
        candle_limit=1000,
        tif=('gtc', 'ioc'),
    )
    cancellation = OptionCancel
    closing = OptionClose
    chain = staticmethod(chain)
    _parse_instrument = staticmethod(parse)
    _instrument = staticmethod(instrument)
    validate_client_id = staticmethod(client_id)
    _book = staticmethod(book)
    _trades = staticmethod(trades)
    _interest = staticmethod(interest)
    _candles = staticmethod(candles)
    _reference = staticmethod(reference)

    @staticmethod
    async def _permissions() -> int:
        item = await account(OptionClient())
        flags = {}
        for name in ('short_enabled', 'mmp_enabled', 'liq_triggered'):
            if name in item:
                if type(item[name]) is not bool:
                    raise ValueError('Unexpected Gate option account flag')
                flags[name] = item[name]
        emit(
            venue='gate',
            scope='option_account',
            authenticated=True,
            canRead=True,
            canTrade=None,
            perm='unknown',
            **flags,
        )
        return 0

    async def _dispatch(self, request: m.Request) -> int:
        if isinstance(request, option_bills.GetBills):
            emit(**await option_bills.fetch(request))
            return 0
        return await super()._dispatch(request)

    def _event(self, request: m.Request, event: Row) -> Row:
        if isinstance(request, option_bills.GetBills):
            return option_bills.report(request, event)
        return super()._event(request, event)

    @staticmethod
    async def _read(args: dm.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await instrument(args.symbol)
            result = {
                'data': [
                    fields(
                        await ticker(args.symbol),
                        'name last_price mark_price index_price underlying_price mark_iv bid1_price ask1_price gamma delta vega theta rho',
                    )
                ]
            }
        elif isinstance(args, m.Archive):
            result = await dated_history.fetch(OptionClient(), args)
        else:
            result = await query(OptionClient(), args)
        emit(
            venue='gate',
            **({'action': args.operation, 'instId': getattr(args, 'symbol', None)} | result),
        )
        return 0

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await OptionOrders(args).run()
