"""Aster V3 native limits. A size-only edit also resets queue priority."""

from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import Field

from votli.core import models as m
from votli.core.events import emit
from votli.core.rest import json_body, one, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.aster import auth, batch, market, read, trade
from votli.products.native import batch_result


if TYPE_CHECKING:
    from votli.products.native import Send


class AmendOrder(read.GetOrder, m.Write):
    """Edit an ordinary limit by order ID or client ID. Loses time priority."""

    price: str
    quantity: str = Field(description='New total base size, including earlier fills.')
    unit: Literal['base']
    side: Literal['buy', 'sell'] | None = None

    def changes(self) -> list[Row]:
        change = self.params() | {'price': self.price, 'quantity': self.quantity}
        if self.side:
            change['side'] = self.side.upper()
        return [change]


class AmendBatchOrders(m.Symbol, m.Write, auth.Auth):
    """Modify active ordinary limits independently in one V3 batch."""

    execution: ClassVar[m.Execution] = 'native_batch'
    unit: Literal['base']
    order: tuple[tuple[str, ...], ...] = Field(
        min_length=2, max_length=5, description='Repeat ORDER_ID PRICE TOTAL for this contract.'
    )

    def changes(self) -> list[Row]:
        changes: list[Row] = []
        for oid, price, qty in self.order:
            read.order_id(oid)
            changes.append({'symbol': self.symbol, 'orderId': oid, 'price': price, 'quantity': qty})
        if len({i['orderId'] for i in changes}) != len(changes):
            raise ValueError('Repeated Aster amendment')
        return changes


Request = AmendOrder | AmendBatchOrders


async def bounds(symbol: str, changes: list[Row]) -> Row:
    listings, _, _ = await market.universe(product='usdt_perpetual')
    item = one([i for i in listings if i.get('symbol') == symbol])
    spec = market.parse(item, product='usdt_perpetual')
    if 'LIMIT' not in spec.order_types:
        raise ValueError('Inactive limit book')
    for change in changes:
        price, qty = positive(change['price']), positive(change['quantity'])
        if (
            not spec.minimum <= qty <= spec.limit_max
            or qty % spec.step
            or not spec.price_min <= price <= spec.price_max
            or price % spec.price_tick
        ):
            raise ValueError('Aster price or quantity outside limits')
    rules = [i for i in rows(item['filters']) if i.get('filterType') == 'PERCENT_PRICE']
    if not rules:
        return {}
    rule = one(rules)
    index = market.match(await market.public('premiumIndex', cash=False, symbol=symbol), symbol)
    mark = positive(index.get('markPrice'))
    return {
        'buyMax': format(mark * positive(rule.get('multiplierUp')), 'f'),
        'sellMin': format(mark * positive(rule.get('multiplierDown')), 'f'),
    }


def check_price(band: Row, change: Row, side: object) -> None:
    px = positive(change['price'])
    if band and (
        (side == 'BUY' and px > positive(band['buyMax']))
        or (side == 'SELL' and px < positive(band['sellMin']))
    ):
        raise ValueError('Aster amendment exceeds the mark-price band')


async def prepare(req: Request) -> Row:
    if not market.token(req.symbol).endswith('USDT'):
        raise ValueError('Expected an Aster USDT contract')
    changes = req.changes()
    lookups = []
    for item in changes:
        positive(item['price'])
        positive(item['quantity'])
        ref = (
            '--order-id ' + text(item['orderId'])
            if 'orderId' in item
            else '--client-id=' + text(item['origClientOrderId'])
        )
        lookups.append(batch.lookup(req, req.symbol, ref))
    checked = req.check or req.submit
    band = await bounds(req.symbol, changes) if checked else {}
    for item in changes:
        check_price(band, item, item.get('side'))
    return {
        'instId': req.symbol,
        'address': req.address,
        'signer': req.signer,
        'quantityUnit': 'base',
        'changes': changes,
        'instrumentChecked': checked,
        'priceBand': band,
        **({'lookup': lookups[0]} if isinstance(req, AmendOrder) else {'lookups': lookups}),
        'warning': 'New total includes fills. Even a size-only edit loses time priority. Check each order after submission.',
    }


def snapshot(change: Row, opened: list[Row], band: Row) -> Row:
    key = 'orderId' if 'orderId' in change else 'clientOrderId'
    ref = change.get('orderId') or change.get('origClientOrderId')
    old = one([i for i in opened if i[key] == ref])
    filled = number(old['executedQty'])
    if (
        old.get('type') != 'LIMIT'
        or old.get('origType', 'LIMIT') != 'LIMIT'
        or old.get('timeInForce') not in ('GTC', 'GTX', 'HIDDEN')
        or old.get('pegPriceType') not in ('', None)
        or number(old.get('stopPrice', '0'))
        or old.get('closePosition') not in (False, None)
        or old.get('nativeStatus') != ('PARTIALLY_FILLED' if filled else 'NEW')
        or change.get('side', old['side']) != old['side']
        or type(old.get('reduceOnly')) is not bool
        or filled >= min(positive(old['origQty']), positive(change['quantity']))
    ):
        raise ValueError('Expected an active ordinary limit and a total above fills')
    positive(old.get('price'))
    check_price(band, change, old['side'])
    return old


def outcome(req: Request, old: Row, change: Row, raw: Row) -> Row:
    req.check_scope(raw)
    if 'code' in raw:
        if (
            type(raw['code']) is int
            and raw['code'] in (-2011, -2013, -2022, -4014, -4023, -4164)
            and not raw.keys() & {'orderId', 'clientOrderId', 'status'}
        ):
            return {'status': 'rejected', 'exchangeCode': raw['code']}
        return {}
    item = read.order(raw, req.symbol, cash=False)
    if (
        any(
            item.get(key) != old[key]
            for key in (
                'orderId',
                'clientOrderId',
                'side',
                'positionSide',
                'reduceOnly',
                'timeInForce',
                'type',
            )
        )
        or item.get('origType', 'LIMIT') != 'LIMIT'
        or item.get('pegPriceType') not in ('', None)
        or type(item.get('reduceOnly')) is not bool
        or positive(item.get('origQty')) != positive(change['quantity'])
        or positive(item.get('price')) != positive(change['price'])
        or number(item['executedQty']) < number(old['executedQty'])
    ):
        return {}
    report = trade.placement_status(item)
    if report.get('status') == 'rejected':
        return {}
    return report


async def authorize(req: Request, plan: Row) -> Send:
    scope = auth.Signatures(req)
    changes = rows(plan['changes'])
    opened = await read.pending(scope.fresh(), req.symbol, cash=False)
    current = [snapshot(i, opened, row(plan['priceBand'])) for i in changes]
    grouped: dict[tuple[str, str], Decimal] = {}
    for old, change in zip(current, changes, strict=True):
        pair = text(old['positionSide']), text(old['side'])
        if old['reduceOnly'] or pair in {('SHORT', 'BUY'), ('LONG', 'SELL')}:
            reserve = max(positive(old['origQty']), positive(change['quantity'])) - number(
                old['executedQty']
            )
            grouped[pair] = grouped.get(pair, Decimal(0)) + reserve
    for (position, side), size in grouped.items():
        await batch.check_position(
            scope, req.symbol, position, side, size, [v for v in opened if v not in current]
        )
    emit(current=current, change=changes)
    many = isinstance(req, AmendBatchOrders)
    payload = {'batchOrders': json_body(changes)} if many else changes[0]
    signed = auth.authorize(
        scope.write(), 'PUT', 'batchOrders' if many else 'order', payload, cash=False
    )

    async def send() -> Row:
        status, raw = await signed.send()
        if (not many and status >= 500) or (many and status != 200):
            return {}
        answers = rows(raw) if many else [row(raw)]
        if len(answers) != len(changes):
            return {}
        result = []
        for old, change, answer in zip(current, changes, answers, strict=True):
            value: Row = {'orderId': old['orderId'], 'status': 'unknown'}
            try:
                if status == 200 or 'code' in answer:
                    value.update(outcome(req, old, change, answer))
            except ValueError:
                pass
            result.append(value)
        return batch_result(result) if many else result[0]

    return send
