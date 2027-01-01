"""Native address reads. Do not substitute a signer address for the trading account."""

import re
from typing import Annotated, Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.rest import fields, row, rows, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.hyperliquid.client import info
from votli.exchanges.hyperliquid.market import instruments, resolve, uint
from votli.products.fees import rates, schedule


Address = Annotated[
    str,
    Field(
        pattern=r'^0x[a-fA-F0-9]{40}$',
        description='Mainnet trading account or subaccount address, never a signing key.',
    ),
]
ClientId = Annotated[str, Field(pattern=r'^0x[0-9a-fA-F]{32}$')]


class GetBalance(m.Request):
    """Spot token balances or the perpetual margin summary for an explicit address."""

    address: Address


class GetFeeRates(m.Request):
    """User rates for this product before any market-specific adjustments."""

    address: Address


class GetPositions(m.Symbol):
    """Perpetual position for the native coin."""

    address: Address


class GetOrder(m.Symbol):
    """Look up an order by its unsigned integer ID or 16-byte client ID."""

    address: Address
    order_id: str | None = Field(default=None, pattern=r'^(0|[1-9][0-9]{0,19})$')
    client_id: ClientId | None = None

    @model_validator(mode='after')
    def reference(self) -> Self:
        self.check_reference()
        return self

    def check_reference(self) -> None:
        if (self.order_id is None) == (self.client_id is None):
            raise ValueError('Specify exactly one native order reference')
        if self.order_id and int(self.order_id) >= 1 << 64:
            raise ValueError('Order ID exceeds uint64')

    @property
    def oid(self) -> int | str:
        return int(self.order_id) if self.order_id else text(self.client_id).lower()


class GetOpenOrders(m.Symbol):
    """All currently open orders for this coin at the trading address."""

    address: Address


class GetFills(m.Symbol):
    """Coin fills within the account's most recent 2,000 fills."""

    address: Address
    limit: int = Field(default=20, ge=1, le=2000)


def amount(value: object) -> str:
    raw = text(value)
    number(raw.removeprefix('-'))
    return raw


def balances(raw: Row, *, cash: bool) -> Row:
    if cash:
        result = []
        ids = set()
        for item in rows(raw.get('balances')):
            coin = text(item.get('coin'))
            if coin.startswith('+'):
                continue
            key = uint(item.get('token'))
            if key in ids:
                raise ValueError('Duplicate token balance')
            ids.add(key)
            result.append(
                {
                    'coin': coin,
                    'token': key,
                    'total': amount(item.get('total')),
                    'hold': amount(item.get('hold')),
                }
            )
        return {'scope': 'spot', 'data': result}
    summary = row(raw.get('marginSummary'))
    return {
        'scope': 'perpetual_margin',
        'data': {
            key: amount(summary.get(key))
            for key in ('accountValue', 'totalMarginUsed', 'totalNtlPos', 'totalRawUsd')
        },
        'warning': 'Check spot balances for unified and portfolio margin accounts.',
    }


def positions(raw: Row, symbol: str) -> Row:
    items = []
    for item in rows(raw.get('assetPositions')):
        pos = row(item.get('position'))
        if text(pos.get('coin')) != symbol:
            continue
        if items:
            raise ValueError('Duplicate perpetual position')
        data = fields(pos, 'coin entryPx liquidationPx marginUsed positionValue unrealizedPnl')
        data['szi'] = amount(pos.get('szi'))
        data['leverage'] = fields(row(pos.get('leverage')), 'type value rawUsd')
        items.append(data)
    return {'instId': symbol, 'data': items, 'quantityUnit': 'base'}


def order_record(item: Row) -> Row:
    key = uint(item.get('oid'))
    if key >= 1 << 64 or item.get('side') not in ('A', 'B'):
        raise ValueError('Invalid order ID or side')
    data = fields(
        item,
        'coin side limitPx sz origSz reduceOnly tif orderType triggerPx isTrigger triggerCondition isPositionTpsl',
    )
    data.update(orderId=str(key), timestamp=epoch_ms(item.get('timestamp')))
    for flag in ('reduceOnly', 'isTrigger', 'isPositionTpsl'):
        if flag in item and type(item[flag]) is not bool:
            raise ValueError('Invalid native order flag')
    if 'origSz' in item:
        if number(item.get('sz')) > positive(item.get('origSz')):
            raise ValueError('Order quantity exceeds original size')
    else:
        number(item.get('sz'))
    number(item.get('limitPx'))
    if 'children' in item:
        data['hasChildren'] = bool(rows(item['children']))
    if item.get('cloid') is not None:
        client = text(item['cloid']).lower()
        if not re.fullmatch('0x[0-9a-f]{32}', client):
            raise ValueError('Invalid order client ID')
        data['clientId'] = client
    return data


async def order(req: GetOrder) -> Row:
    raw = row(await info('orderStatus', user=req.address, oid=req.oid))
    if raw.get('status') == 'unknownOid' and raw.get('order') is None:
        return {
            'status': 'unknown',
            'nativeStatus': 'unknownOid',
            'instId': req.symbol,
            'reference': str(req.oid),
        }
    if raw.get('status') != 'order':
        raise ValueError('Missing order response')
    state = row(raw.get('order'))
    data = order_record(row(state.get('order')))
    if (
        data.get('coin') != req.symbol
        or (req.order_id and data['orderId'] != req.order_id)
        or (req.client_id and data.get('clientId') != req.client_id.lower())
    ):
        raise ValueError('Order identity mismatch')
    return {
        'instId': req.symbol,
        'order': data,
        'nativeStatus': text(state.get('status')),
        'statusTimestamp': epoch_ms(state.get('statusTimestamp')),
        'quantityUnit': 'base',
    }


async def orders(req: GetOpenOrders) -> Row:
    raw = rows(await info('frontendOpenOrders', user=req.address))
    data = [order_record(item) for item in raw if text(item.get('coin')) == req.symbol]
    if len({item['orderId'] for item in data}) != len(data):
        raise ValueError('Duplicate open order')
    return {'instId': req.symbol, 'data': data, 'quantityUnit': 'base'}


def fill_records(raw: list[Row], symbol: str) -> list[Row]:
    data = []
    seen = set()
    for item in raw:
        if text(item.get('coin')) != symbol:
            continue
        key = uint(item.get('tid')), uint(item.get('oid')), epoch_ms(item.get('time'))
        if key in seen or item.get('side') not in ('A', 'B'):
            raise ValueError('Duplicate or invalid fill')
        seen.add(key)
        positive(item.get('px'))
        positive(item.get('sz'))
        data.append(
            fields(item, 'coin side px sz feeToken closedPnl dir')
            | {
                'time': key[2],
                'tradeId': str(key[0]),
                'orderId': str(key[1]),
                'fee': amount(item.get('fee')),
            }
        )
    return data


async def fills(req: GetFills) -> Row:
    raw = rows(await info('userFills', user=req.address, aggregateByTime=False))
    if len(raw) > 2000:
        raise ValueError('Unexpected fill count')
    data = fill_records(raw, req.symbol)
    data.sort(key=lambda v: uint(v['time']), reverse=True)
    return {
        'data': data[: req.limit],
        'instId': req.symbol,
        'quantityUnit': 'base',
        'accountWindow': 2000,
        'truncated': len(raw) == 2000 or len(data) > req.limit,
    }


async def read(
    req: GetBalance | GetFeeRates | GetPositions | GetOrder | GetOpenOrders | GetFills,
    *,
    cash: bool,
) -> Row:
    if isinstance(req, GetFeeRates):
        reply = row(await info('userFees', user=req.address))
        maker, taker = (
            ('userSpotAddRate', 'userSpotCrossRate') if cash else ('userAddRate', 'userCrossRate')
        )
        fees = rates(text(reply.get(maker)), text(reply.get(taker)))
        return schedule(None, [fees], scope='account_product', source='userFees')
    if isinstance(req, GetBalance):
        return balances(
            row(
                await info(
                    'spotClearinghouseState' if cash else 'clearinghouseState', user=req.address
                )
            ),
            cash=cash,
        )
    resolve(await instruments(cash=cash), req.symbol)
    if isinstance(req, GetPositions):
        return positions(row(await info('clearinghouseState', user=req.address)), req.symbol)
    if isinstance(req, GetOrder):
        return await order(req)
    if isinstance(req, GetOpenOrders):
        return await orders(req)
    return await fills(req)
