"""OKX option premiums use px, never pxUsd or pxVol. Keep each book's tick bands."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.rest import one, recent_limit, rows, text
from votli.core.values import Row, positive
from votli.exchanges.okx import adapter, greeks, market, precheck, queries
from votli.exchanges.okx import client as api
from votli.exchanges.okx.fees import fees
from votli.products.derivatives import models as dm
from votli.products.derivatives import options
from votli.products.market.catalog import CatalogExclusionError
from votli.products.receipts import Ack, client_id, remaining


if TYPE_CHECKING:
    from votli.products.derivatives.orders import Leg


async def chain(base: str, symbol: str | None = None) -> list[Row]:
    params = (
        {'instFamily': symbol.rsplit('-', 3)[0], 'instId': symbol}
        if symbol
        else {'uly': base + '-USD'}
    )
    items = await api.get(api.INSTRUMENTS, None, instType='OPTION', **params)
    steps = await api.get(api.OPTION_BANDS, instType='OPTION')
    table: dict[str, object] = {}
    for item in steps:
        key = text(item.get('instFamily'))
        if item.get('instType') != 'OPTION' or key in table:
            raise ValueError('Invalid option tick bands')
        table[key] = item.get('tickBand')
    result = []
    for item in items:
        if item.get('uly') != base + '-USD' or (symbol and item.get('instId') != symbol):
            raise ValueError('Unexpected OKX option')
        result.append(item | {'bands': table.get(text(item.get('instFamily')))})
    return result


def parse(item: Row) -> dm.OptionInstrument:
    if item.get('state') != 'live':
        raise CatalogExclusionError('unavailable', 'Inactive option series')
    code = options.series('okx', text(item.get('instId')))
    inverse = code.premium == code.base
    if (
        item.get('instType') != 'OPTION'
        or item.get('instFamily') != code.family
        or item.get('uly') != code.base + '-USD'
        or item.get('ctValCcy') != code.base
        or item.get('ctType') != ('inverse' if inverse else 'linear')
        or item.get('settleCcy') != code.premium
        or item.get('ruleType') != 'normal'
    ):
        raise ValueError('Unexpected OKX option terms')
    when = code.verify(
        item.get('expTime'),
        item.get('stk'),
        {'C': 'call', 'P': 'put'}.get(text(item.get('optType'))),
    )
    bands = options.bands(item.get('bands'), lower='minPx', upper='maxPx', tick='tickSz')
    if positive(item.get('tickSz')) != min(b.tick for b in bands):
        raise ValueError('Inconsistent OKX option increments')
    return dm.OptionInstrument(
        venue='okx',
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
        trading_status='live',
        inverse=inverse,
        quantity_unit=m.QuantityUnit.CONTRACT,
        contract_size=positive(item.get('ctVal')) * positive(item.get('ctMult')),
        contract_value_currency=code.base,
        minimum=positive(item.get('minSz')),
        step=positive(item.get('lotSz')),
        limit_max=positive(item.get('maxLmtSz')),
        market_min=None,
        market_step=None,
        market_max=None,
        price_tick=positive(item.get('tickSz')),
        price_bands=bands,
    )


async def instrument(symbol: str) -> dm.OptionInstrument:
    return parse(one(await chain(options.series('okx', symbol).base, symbol)))


CLOSE_WARNING = (
    'Ordinary OKX option order. No native reduce-only guarantee. '
    'A position change can reverse exposure.'
)


class OptionOrders(options.OptionOrders):
    venue = 'okx'
    instrument = staticmethod(instrument)
    auth: api.Auth
    path: str
    entries: list[Row]

    def payload(self, req: dm.PlaceOrder) -> Row:
        return self.entry(req, self.items[0])

    def entry(self, req: dm.PlaceOrder | dm.PlaceBatchOrders, leg: Leg) -> Row:
        return {
            'instId': self.symbol,
            'clOrdId': leg.client_id,
            'side': req.side,
            'tdMode': req.margin_mode,
            'ordType': 'post_only' if req.post_only else 'limit' if req.tif == 'gtc' else req.tif,
            'px': leg.price,
            'sz': leg.quantity,
        }

    def preview(self, terms: Row) -> Row:
        result = super().preview(terms)
        if isinstance(self.req, dm.PlaceBatchOrders):
            result.update(nativeOrders=[self.entry(self.req, leg) for leg in self.items])
        if isinstance(self.req, dm.PlaceOrder) and self.req.action == 'close':
            result.update(
                nativeReduceOnly=False,
                warning=CLOSE_WARNING,
            )
        return result

    async def snapshots(self) -> list[Row]:
        snapshots = []
        for leg in self.items:
            row = await queries.detail(self.symbol, self.auth, ordId=text(leg.order_id))
            remaining(row)
            if (
                row.get('pxType') != 'px'
                or row.get('ordType') not in ('limit', 'post_only')
                or row.get('posSide') != 'net'
                or row.get('tdMode') not in ('cross', 'isolated')
                or row.get('side') not in ('buy', 'sell')
                or row.get('attachAlgoOrds') not in (None, [])
            ):
                raise ValueError('Expected an ordinary net option order priced with px')
            options.amended(
                self.spec, leg, quantity=row['sz'], filled=row['accFillSz'], price=row.get('px')
            )
            snapshots.append(queries.pick(row, queries.ORDER_FIELDS))
        return snapshots

    async def prepare(self) -> None:
        req = self.req
        self.auth = api.credentials()
        config = api.one(await api.get(api.CONFIG, self.auth))
        if 'trade' not in api.account_permissions(config.get('perm')).split(','):
            raise ValueError('OKX trading permission unavailable')
        if isinstance(req, (dm.AmendOrder, dm.AmendBatchOrders)):
            self.entries = []
            for leg in self.items:
                entry: Row = {'instId': self.symbol, 'ordId': leg.order_id}
                if leg.quantity:
                    entry['newSz'] = leg.quantity
                if leg.price:
                    entry['newPx'] = leg.price
                self.entries.append(entry)
            self.path = api.AMEND if len(self.entries) == 1 else api.AMEND_BATCH
            current = await self.snapshots()
            if self.spec != await instrument(self.symbol) or current != await self.snapshots():
                raise ValueError('OKX option terms or order changed')
            return
        if isinstance(req, dm.CancelOrder):
            self.entries = []
            for oid in req.order_ids:
                item = await queries.detail(self.symbol, self.auth, ordId=oid)
                if item.get('state') not in ('live', 'partially_filled'):
                    raise ValueError('Expected an active OKX option order')
                self.entries.append({'instId': self.symbol, 'ordId': oid})
            self.path = api.CANCEL if len(self.entries) == 1 else api.CANCEL_BATCH
            return
        if not isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders)):
            raise UnsupportedError(req.operation)
        await self.check_position(req, config)
        self.path = api.ORDER if isinstance(req, dm.PlaceOrder) else api.BATCH
        self.entries = [self.entry(req, leg) for leg in self.items]

    async def check_position(self, req: dm.PlaceOrder | dm.PlaceBatchOrders, config: Row) -> None:
        if (
            req.margin_mode == 'cross'
            and req.position_side == 'long'
            and req.action in ('open', 'batch')
            and config.get('acctLv') != '4'
        ):
            raise UnsupportedError(
                'OKX long option cross margin requires portfolio margin', capability='margin_mode'
            )
        positions = await queries.scoped(api.POSITIONS, self.symbol, self.auth, instType='OPTION')
        if any(
            i.get('posSide') != 'net' or i.get('mgnMode') not in ('cross', 'isolated')
            for i in positions
        ):
            raise ValueError('Unexpected OKX option position')
        selected = [i for i in positions if i['mgnMode'] == req.margin_mode]
        options.exposure(req, options.net(one(selected).get('pos') if selected else '0'))

    async def send(self) -> list[Ack]:
        reply = await api.post(self.path, self.auth, self.entries, receipt={})
        results = api.results(self.entries, reply)
        if any(item.get('instId', self.symbol) != self.symbol for item in rows(reply.get('data'))):
            return []
        return [
            Ack(
                text(item.get('status')),
                str(item['ordId']) if item.get('ordId') else None,
                str(item.get('sCode', item.get('code'))),
            )
            for item in results
        ]


class OKXOptions(options.Options):
    _account_type = options.Account
    name = 'okx'
    network_scope = api.NETWORK
    capabilities = options.capabilities(
        order_precheck='margin_change',
        fill_history_window_days=7,
        fill_history_retention_months=3,
        order_history_window_days=7,
        order_history_retention_days=7,
        order_client_input=True,
        unit=m.QuantityUnit.CONTRACT,
        tier_margin_mode=True,
        extra=(
            options.GetOptionSummary,
            options.GetGreeks,
            dm.GetPositionTiers,
            m.GetPermissions,
            m.GetFeeRates,
            m.GetFillHistory,
            m.GetOrderHistory,
            m.GetBills,
            dm.PlaceBatchOrders,
            dm.AmendOrder,
            dm.AmendBatchOrders,
        ),
        batch_limit=20,
        partial_amend=True,
        amend_batch_limit=20,
        cancel_limit=20,
        position_history_kind='updates',
        native_margin=False,
        reduce_only=False,
        balance_asset=True,
        candle_window=True,
        intervals=tuple(market.INTERVALS),
        candle_limit=300,
        depth=400,
        recent=500,
    )
    amend_batch = OptionOrders
    chain = staticmethod(chain)
    _parse_instrument = staticmethod(parse)
    _instrument = staticmethod(instrument)
    validate_client_id = staticmethod(client_id)
    _book = staticmethod(market.book)
    _trades = staticmethod(market.trades)
    _interest = staticmethod(market.interest)
    _tiers = staticmethod(market.tiers)
    _summary = staticmethod(greeks.summary)
    _greeks = staticmethod(greeks.account)
    _candles = staticmethod(market.candles)
    _reference = staticmethod(market.reference)
    _fees = staticmethod(fees)
    _permissions = staticmethod(adapter.check_account)

    @staticmethod
    async def _read(args: dm.ReadRequest) -> int:
        if isinstance(args, m.GetOpenOrders):
            limit = recent_limit(args.limit, 100)
            items = await queries.scoped(
                api.PENDING,
                args.symbol,
                api.credentials(),
                instType='OPTION',
                limit=str(limit),
            )
            emit(
                instId=args.symbol,
                venue='okx',
                action=args.operation,
                data=[queries.summary(i, 'pending') for i in items],
                possiblyTruncated=len(items) >= limit,
            )
            return 0
        if isinstance(args, m.GetTicker):
            await instrument(args.symbol)
        return await adapter.query(args)

    @staticmethod
    async def _precheck(request: dm.PlaceOrder) -> Row:
        if request.client_id is not None:
            raise UnsupportedError('OKX precheck excludes client IDs', capability='order_precheck')
        orders = OptionOrders(request)
        await orders.check()
        orders.auth = api.credentials()
        config = api.one(await api.get(api.CONFIG, orders.auth))
        level = precheck.level(config)
        await orders.check_position(request, config)
        payload = orders.payload(request)
        del payload['clOrdId']
        report = await precheck.margin(orders.auth, level, payload)
        if request.action == 'close':
            report['warning'] = CLOSE_WARNING
        return report

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await OptionOrders(args).run()
