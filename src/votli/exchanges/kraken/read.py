"""Kraken txids, exact pair keys and cash-only records."""

import re
from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import decimal_string, one, row, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.kraken import market
from votli.exchanges.kraken.client import Client, public
from votli.products.fees import rate, rates, schedule
from votli.products.spot import records


if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from votli.products.spot import models as s

STATES = {
    'pending': 'pending',
    'open': 'live',
    'closed': 'filled',
    'canceled': 'canceled',
    'expired': 'expired',
}


def client_id(value: str) -> str:
    if value and value.isascii() and value.isprintable() and len(value) <= 18:
        return value
    if re.fullmatch(r'[A-Fa-f0-9]{32}|[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}){3}-[A-Fa-f0-9]{12}', value):
        return value
    raise ValueError('Expected a Kraken UUID or up to 18 printable ASCII characters')


def txid(value: str) -> str:
    # CancelOrder also accepts a numeric group reference. Never pass one here.
    if not re.fullmatch(r'[A-Z0-9]{6}-[A-Z0-9]{5}-[A-Z0-9]{6}', value):
        raise ValueError('Expected one Kraken spot order txid')
    return value


def fraction(value: object, key: str) -> str:
    raw = row(row(value).get(key)).get('fee')
    return format(Decimal(rate(raw)) / 100, 'f')


async def fees(symbol: str, *, spot: bool) -> Row:
    if not spot:
        raise ValueError('Expected Kraken spot')
    spec = one(await market.catalog(symbol))
    if spec.get('altname') != symbol:
        raise ValueError('Unexpected Kraken pair')
    key = text(spec.get('nativeKey'))
    data = await Client().get('TradeVolume', pair=symbol)
    taker = fraction(data.get('fees'), key)
    maker = fraction(data['fees_maker'], key) if data.get('fees_maker') else taker
    return schedule(symbol, [rates(maker, taker)])


async def balances(api: Client, asset: str | None) -> list[Row]:
    data = await api.get('Balance', assetVersion=1)
    return [
        {'asset': key, 'balance': format(number(value), 'f')}
        for key, value in data.items()
        if '.' not in key and (not asset or key.upper() == asset.upper())
    ]


def parse(item: Row, symbol: str, key: str, oid: str) -> Row:
    description = row(item.get('descr'))
    if description.get('pair') not in (symbol, key) or description.get('leverage') != 'none':
        raise ValueError('Order outside requested Kraken cash pair')
    states = STATES.copy()
    if number(item.get('vol_exec')):
        states['open'] = 'partially_filled'
    if item.get('group_role') == 'template':
        states.update(open='template', pending='template')
    kind = description.get('ordertype')
    conditional = kind in ('stop-loss', 'take-profit', 'stop-loss-limit', 'take-profit-limit')
    limit = (
        description.get('price2' if conditional else 'price')
        if kind in ('limit', 'iceberg', 'stop-loss-limit', 'take-profit-limit')
        else None
    )
    flags = str(item.get('oflags', '')).split(',')
    return records.order(
        item | {'side': description.get('type'), 'txid': oid},
        symbol,
        key='txid',
        client='cl_ord_id',
        status='status',
        quantity='vol',
        filled='vol_exec',
        states=states,
        unit='quote' if 'viqc' in flags else 'base',
        validate=txid,
        extra='price cost fee oflags displayvol opentm closetm group_id group_type group_role',
    ) | {
        'orderType': text(description['ordertype']) if 'ordertype' in description else None,
        'limitPrice': text(limit) if limit else None,
        **({'triggerPrice': text(description['price'])} if conditional else {}),
    }


async def detail(api: Client, req: m.GetOrder, key: str) -> Row:
    if req.order_id:
        items = await api.get('QueryOrders', txid=req.order_id)
        if set(items) != {req.order_id}:
            raise ValueError('Kraken order ID mismatch')
        return parse(row(items[req.order_id]), req.symbol, key, req.order_id)
    client = text(req.client_id)
    for path, field in (('OpenOrders', 'open'), ('ClosedOrders', 'closed')):
        items = row((await api.get(path, cl_ord_id=client)).get(field))
        if items:
            target = one([parse(row(value), req.symbol, key, oid) for oid, value in items.items()])
            if target.get('clOrdId') != client:
                raise ValueError('Kraken client ID mismatch')
            return target
    raise ValueError('Kraken client ID not found. Outcome remains unknown')


async def orders(
    api: Client, req: m.GetOrder | s.GetOpenOrders | m.GetFills, key: str
) -> list[Row]:
    if isinstance(req, m.GetOrder):
        return [await detail(api, req, key)]
    if isinstance(req, m.GetFills):
        data = row(
            (
                await api.get('TradesHistory', type='no position', pair=req.symbol, limit=req.limit)
            ).get('trades')
        )
        return [fill(row(i) | {'id': tid}, req.symbol, key) for tid, i in data.items()]
    active = row((await api.get('OpenOrders')).get('open'))
    data = []
    for oid, value in active.items():
        item = row(value)
        desc = row(item.get('descr'))
        if desc.get('pair') in (req.symbol, key) and desc.get('leverage') == 'none':
            data.append(parse(item, req.symbol, key, oid))
    return data[: req.limit]


def fill(item: Row, symbol: str, key: str) -> Row:
    if item.get('pair') not in (key, symbol) or number(item.get('margin')):
        raise ValueError('Unexpected spot fill')
    return records.fill(
        item,
        symbol,
        trade='id',
        order_key='ordertxid',
        price='price',
        qty='vol',
        side=text(item.get('type')),
        validate=txid,
        extra='time cost fee maker trade_id',
    )


async def history_rows(
    api: Client,
    archive: records.History,
    path: str,
    collection: str,
    maximum: int,
    timestamp: str,
    **params: object,
) -> AsyncIterator[tuple[Row, int]]:
    # The native start is exclusive, the end inclusive, both in whole seconds.
    start = archive.start // 1000 - 1
    end = (archive.end + 999) // 1000
    query: Row = {'start': start, 'end': end, 'with_cursor': True, **params}

    async def page(cursor: str | None) -> tuple[list[Row], str | None]:
        result = await api.get(path, **(query | ({'cursor': cursor} if cursor else {})))
        entries = row(result.get(collection))
        if len(entries) > maximum:
            raise ValueError('Oversized Kraken history page')
        meta = result.get('cursor')
        token = row(meta).get('next') if meta is not None else None
        return [row(item) | {'id': key} for key, item in entries.items()], text(
            token
        ) if token not in (None, '') else None

    async for items in records.pages(page, delay=2.1):
        for item in items:
            seconds = number(decimal_string(item.get(timestamp)))
            if not start < seconds <= end:
                raise ValueError('Out-of-window Kraken record')
            stamp = epoch_ms(int(seconds * 1000))
            if archive.start <= stamp < archive.end:
                yield item, stamp


async def fill_history(api: Client, symbol: str, key: str, window: tuple[int, int] | None) -> Row:
    archive = records.FillHistory(symbol, '/0/private/TradesHistory', 'tradeTimeMs', window)
    async for item, stamp in history_rows(
        api,
        archive,
        'TradesHistory',
        'trades',
        100,
        'time',
        pair=symbol,
        type='no position',
        limit=100,
        consolidate_taker=False,
    ):
        archive.add(fill(item, symbol, key) | {'tradeTimeMs': stamp})
    return archive.report()


async def order_history(api: Client, symbol: str, key: str, window: tuple[int, int] | None) -> Row:
    archive = records.OrderHistory(symbol, '/0/private/ClosedOrders', 'closedMs', window)
    excluded = 0
    async for item, stamp in history_rows(
        api,
        archive,
        'ClosedOrders',
        'closed',
        50,
        'closetm',
        closetime='close',
    ):
        desc = row(item.get('descr'))
        if text(desc.get('pair')) not in (key, symbol) or text(desc.get('leverage')) != 'none':
            excluded += 1
            continue
        if item.get('status') not in ('closed', 'canceled', 'expired'):
            raise ValueError('Expected a closed Kraken order')
        archive.add(parse(item, symbol, key, text(item['id'])) | {'closedMs': stamp})
    return archive.report() | {
        'scope': 'closed',
        'excluded': excluded,
        'warning': 'Filtered by closing time and cash pair. Check open orders separately.',
    }


async def bills(api: Client, asset: str) -> Row:
    if asset == 'ALL':
        raise ValueError('Specify one Kraken currency')
    currencies = await public('Assets', asset=asset)
    if len(currencies) != 1:
        raise ValueError('Unknown Kraken currency')
    native, raw = next(iter(currencies.items()))
    info = row(raw)
    names = (native, text(info.get('altname')))
    if info.get('aclass') != 'currency' or asset not in names:
        raise ValueError('Unexpected Kraken currency metadata')
    archive = records.Ledger(asset, '/0/private/Ledgers', 'eventMs')
    async for item, stamp in history_rows(
        api, archive, 'Ledgers', 'ledger', 50, 'time', asset=native
    ):
        if item.get('asset') not in names or item.get('aclass') != 'currency':
            raise ValueError('Unexpected Kraken ledger currency')
        archive.entry(
            item | {'asset': asset, 'nativeAsset': item['asset'], 'eventMs': stamp},
            asset='asset',
            key='id',
            value='amount',
            kind='type',
            extra='nativeAsset subtype fee balance refid',
        )
    return archive.summary(
        'default wallet',
        'Includes non-trade and margin changes in the default wallet. Review each entry type and fee.',
    )


def active_group(req: s.CancelAlgoOrder, key: str, items: Row) -> Row:
    members = []
    for oid, raw in items.items():
        order = row(raw)
        if order.get('group_id') != req.algo_id:
            continue
        if oid == req.algo_id or order.get('group_type') != req.algo_type:
            raise ValueError('Mismatched Kraken group')
        member = parse(order, req.symbol, key, oid)
        size = positive(member.get('sz'))
        done = number(member.get('accFillSz'))
        if (
            member['state'] not in ('live', 'pending', 'partially_filled', 'template')
            or member.get('side') not in ('buy', 'sell')
            or (member['quantityUnit'] == 'base' and done >= size)
            or (member['state'] == 'template' and done)
        ):
            raise ValueError('Inactive or inconsistent Kraken group member')
        members.append(member)
    verify_roles(req.algo_type, members)
    return {
        'state': 'live',
        'algoId': req.algo_id,
        'algoType': req.algo_type,
        'instId': req.symbol,
        'orders': members,
    }


def verify_roles(kind: str, members: list[Row]) -> None:
    roles = [text(item.get('group_role')) for item in members]
    if not roles:
        raise ValueError('No open Kraken group members')
    if kind == 'oco':
        if roles != ['child', 'child'] or len({m['side'] for m in members}) != 1:
            raise ValueError('Expected two same-side OCO children')
        return
    primary = roles.count('primary')
    if (
        primary > 1
        or not set(roles) <= {'primary', 'template', 'secondary'}
        or roles.count('template') != primary * (2 if kind == 'bracket' else 1)
    ):
        raise ValueError('Inconsistent Kraken group roles')
    exits = {m['side'] for m in members if m['group_role'] != 'primary'}
    if len(exits) != 1 or any(m['side'] in exits for m in members if m['group_role'] == 'primary'):
        raise ValueError('Mismatched Kraken group sides')
