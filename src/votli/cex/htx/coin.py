"""Classic coin swaps have a contract-specific margin account and no market price type."""

import re
from decimal import Decimal

from votli import models as m
from votli.cex.common import Row, number, positive
from votli.cex.fees import rates, schedule
from votli.cex.funding import entry
from votli.cex.htx import market
from votli.cex.htx.adapter import HTX
from votli.cex.htx.client import Client, envelope, public
from votli.cex.htx.trade import HTXOrders
from votli.cex.interest import observation
from votli.cex.orders import Ack, Orders
from votli.cex.rest import decimal_string, fields, one, recent_limit, row, rows, text
from votli.cex.runtime import UnsupportedError, emit, order_id


PREFIX = '/swap-api/v1/swap_'
ORDER = 'contract_code order_id order_id_str client_order_id direction offset volume price lever_rate status order_price_type trade_volume trade_avg_price created_at tp_trigger_price sl_trigger_price trigger_price order_price'
POSITION = 'contract_code direction volume available frozen cost_open cost_hold profit_unreal lever_rate position_margin last_price'
FILL = 'order_id_str trade_volume trade_price trade_turnover fee_asset trade_fee contract_code direction offset create_date role match_id'


def normalize(symbol: str) -> str:
    if not re.fullmatch(r'[A-Z0-9]{1,24}-USD', symbol):
        raise ValueError('Expected an HTX coin swap')
    return symbol


def parse(item: Row) -> m.Instrument:
    name = normalize(text(item.get('contract_code')))
    base = text(item.get('symbol'))
    if name != base + '-USD' or item.get('contract_status') != 1 or item.get('delivery_time') != '':
        raise ValueError('Unavailable HTX coin swap')
    return m.Instrument(
        venue='htx',
        product='coin_perpetual',
        symbol=name,
        base=base,
        quote='USD',
        settle=base,
        inverse=True,
        contract_value_currency='USD',
        contract_size=positive(decimal_string(item.get('contract_size'))),
        quantity_unit=m.QuantityUnit.CONTRACT,
        price_tick=positive(decimal_string(item.get('price_tick'))),
        minimum=Decimal(1),
        step=Decimal(1),
        limit_max=None,
        market_step=None,
        market_max=None,
        market_min=None,
    )


def scoped(items: object, symbol: str) -> list[Row]:
    data = rows(items)
    if any(i.get('contract_code') != symbol for i in data):
        raise ValueError('Unexpected HTX coin swap')
    return data


async def instrument(symbol: str) -> m.Instrument:
    raw = await public(PREFIX + 'contract_info', contract_code=symbol)
    return parse(one(scoped(raw.get('data'), symbol)))


async def instruments() -> list[Row]:
    return rows((await public(PREFIX + 'contract_info')).get('data'))


async def interest(symbol: str) -> Row:
    raw = await public(PREFIX + 'open_interest', contract_code=symbol)
    data = one(scoped(raw.get('data'), symbol))
    return observation(
        symbol,
        data.get('contract_code'),
        data.get('volume'),
        raw.get('ts'),
        baseAmount=data.get('amount'),
    )


async def funding(symbol: str, limit: int | None) -> list[Row]:
    if limit is None:
        latest = row((await public(PREFIX + 'funding_rate', contract_code=symbol)).get('data'))
        data = scoped([latest], symbol)
    else:
        page = row(
            (
                await public(
                    PREFIX + 'historical_funding_rate', contract_code=symbol, page_size=limit
                )
            ).get('data')
        )
        data = scoped(page.get('data'), symbol)
    return [
        entry(
            i.get('funding_rate'),
            i.get('funding_time'),
            'funding_rate',
            kind='latest' if limit is None else 'settled',
        )
        for i in data
    ]


async def signed(api: Client, method: str, symbol: str, **params: object) -> object:
    status, reply = await api.request(PREFIX + method, {'contract_code': symbol, **params})
    return envelope(status, reply, v5=False).get('data')


async def fees(symbol: str, *, spot: bool) -> Row:
    if spot:
        raise ValueError('Expected a swap')
    item = one(scoped(await signed(Client(), 'fee', symbol), symbol))
    return schedule(
        symbol,
        [
            rates(item.get(k + '_maker_fee'), item.get(k + '_taker_fee')) | {'effect': k}
            for k in ('open', 'close')
        ],
    )


async def detail(api: Client, symbol: str, oid: str | None, client: str | None = None) -> Row:
    key = 'order_id' if oid else 'client_order_id'
    value = oid or client
    item = one(scoped(await signed(api, 'order_info', symbol, **{key: value}), symbol))
    if str(item.get(key)) != value:
        raise ValueError('Unexpected HTX coin order ID')
    return item


async def query(api: Client, req: m.ReadRequest) -> Row:
    if isinstance(req, m.GetBalance):
        symbol = normalize(text(req.asset) + '-USD')
        account = one(scoped(await signed(api, 'account_info', symbol), symbol))
        return {
            'data': [
                fields(
                    account,
                    'contract_code symbol margin_balance margin_available margin_position margin_frozen lever_rate',
                )
            ]
        }
    if isinstance(req, m.GetPositions):
        return {
            'data': [
                fields(i, POSITION)
                for i in scoped(await signed(api, 'position_info', req.symbol), req.symbol)
            ]
        }
    if isinstance(req, m.GetOrder):
        return {'data': [fields(await detail(api, req.symbol, req.order_id, req.client_id), ORDER)]}
    if isinstance(req, m.GetFills):
        limit = recent_limit(req.limit, 50)
        raw = await api.request(
            '/swap-api/v3/swap_matchresults', {'contract': req.symbol, 'trade_type': 0}
        )
        items = scoped(envelope(*raw, v5=True).get('data'), req.symbol)
        return {
            'data': [fields(i, FILL) for i in items[:limit]],
            'possiblyTruncated': len(items) >= limit,
        }
    if isinstance(req, (m.GetOpenOrders, m.GetOpenAlgoOrders)):
        limit = recent_limit(req.limit, 50)
        path = 'openorders' if isinstance(req, m.GetOpenOrders) else 'tpsl_openorders'
        page = row(await signed(api, path, req.symbol, page_size=limit))
        items = scoped(page.get('orders'), req.symbol)
        if len(items) > limit:
            raise ValueError('Unexpected page')
        return {
            'scope': path,
            'data': [fields(i, ORDER) for i in items],
            'possiblyTruncated': len(items) == limit,
        }
    raise UnsupportedError(req.operation)


class CoinOrders(Orders):
    product = 'coin_perpetual'
    venue = 'htx'
    instrument = staticmethod(instrument)
    ticker = staticmethod(market.ticker)
    new_id = staticmethod(HTXOrders.new_id)
    api: Client
    path: str
    data: Row

    def placement(self, req: m.PlaceOrder) -> Row:
        volume = positive(req.quantity)
        if volume % 1:
            raise ValueError('HTX coin swap volume is a whole number')
        kind = 'post_only' if req.post_only else 'limit' if req.tif == 'gtc' else req.tif
        data: Row = {
            'contract_code': self.symbol,
            'direction': req.side,
            'offset': req.action,
            'client_order_id': int(text(self.items[0].client_id)),
            'price': req.price,
            'volume': int(volume),
            'order_price_type': kind,
        }
        for name, level, price in (('tp', req.tp, req.tp_limit), ('sl', req.sl, req.sl_limit)):
            if level:
                data.update(
                    {
                        name + '_trigger_price': level,
                        name + '_order_price': price,
                        name + '_order_price_type': 'limit',
                        'price_protect': False,
                    }
                )
        return data

    def preview(self, terms: Row) -> Row:
        plan = super().preview(terms)
        if isinstance(self.req, m.PlaceOrder):
            plan.update(
                nativeOrder=self.placement(self.req),
                leverageSource='current_contract_account',
                orderCeilingChecked=False,
            )
        return plan

    async def prepare(self) -> None:
        req = self.req
        self.api = Client()
        if isinstance(req, m.CancelOrder):
            oid = req.order_ids[0]
            item = await detail(self.api, self.symbol, oid)
            if item.get('status') not in (3, 4):
                raise ValueError('Expected active HTX order')
            self.path = PREFIX + 'cancel'
            self.data = {'contract_code': self.symbol, 'order_id': oid}
            return
        if not isinstance(req, m.PlaceOrder):
            raise UnsupportedError(req.operation)
        self.path = PREFIX + 'order'
        self.data = self.placement(req)
        item = one(
            scoped(await signed(self.api, 'account_position_info', self.symbol), self.symbol)
        )
        leverage = positive(decimal_string(item.get('lever_rate')))
        if leverage % 1:
            raise ValueError('Invalid contract leverage')
        self.data['lever_rate'] = int(leverage)
        if req.action == 'close':
            direction = 'buy' if req.position_side == 'long' else 'sell'
            pos = one(
                [
                    i
                    for i in scoped(item.get('positions'), self.symbol)
                    if i.get('direction') == direction
                ]
            )
            if number(decimal_string(pos.get('available'))) < positive(req.quantity):
                raise ValueError('Insufficient HTX contracts')
        emit(venue=self.venue, action=req.operation, change=self.data, instId=self.symbol)

    async def send(self) -> list[Ack]:
        status, raw = await self.api.request(self.path, self.data)
        if status != 200 or raw.get('status') != 'ok':
            return []
        data = row(raw.get('data'))
        if isinstance(self.req, m.CancelOrder):
            oid = self.items[0].order_id
            return (
                [Ack('accepted', oid)]
                if data.get('successes') == oid and data.get('errors') == []
                else []
            )
        oid = order_id(str(data.get('order_id')))
        if (
            data.get('order_id_str', oid) != oid
            or str(data.get('client_order_id', self.items[0].client_id)) != self.items[0].client_id
        ):
            return []
        return [Ack('accepted', oid)]


class HTXInverse(HTX):
    product = 'coin_perpetual'
    capabilities = m.Capabilities(
        native_unit=m.QuantityUnit.CONTRACT,
        native_margin_only=True,
        balance_asset_required=True,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetOpenInterest,
                m.GetCandles,
                m.GetIndexPrice,
                m.GetMarkPrice,
                m.GetOrderBook,
                m.GetRecentTrades,
                m.GetFundingRate,
                m.GetFundingRateHistory,
                m.GetOrder,
                m.GetOpenOrders,
                m.GetOpenAlgoOrders,
                m.GetFills,
                m.GetPositions,
                m.GetBalance,
                m.GetFeeRates,
                m.PlaceOrder,
                m.CancelOrder,
            }
        ),
        position_modes=('hedge',),
        limit_order=True,
        reduce_only=True,
        hedge_reduce_only_via='trade-side',
        time_in_force=('gtc', 'ioc', 'fok'),
        post_only=True,
        attached_protection=True,
        attached_limit_protection=True,
        cancel_limit=1,
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=1000,
        book_limit=100,
        recent_trades_limit=100,
        funding_history_limit=50,
    )
    normalize_symbol = staticmethod(normalize)
    _instrument = staticmethod(instrument)
    _parse_instrument = staticmethod(parse)
    _instruments = staticmethod(instruments)
    _fees = staticmethod(fees)
    _funding = staticmethod(funding)
    _interest = staticmethod(interest)

    def validate(self, request: m.Request) -> None:
        super().validate(request)
        if (
            isinstance(request, m.PlaceOrder)
            and (request.tp or request.sl)
            and not request.limit_only
        ):
            raise UnsupportedError(
                'HTX coin protection requires explicit limit prices',
                capability='attached_limit_protection',
            )

    @staticmethod
    async def _read(args: m.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await instrument(args.symbol)
            result = {'data': [await market.ticker(args.symbol)]}
        else:
            result = await query(Client(), args)
        emit(venue='htx', action=args.operation, instId=getattr(args, 'symbol', None), **result)
        return 0

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await CoinOrders(args).run()
