"""Aster signed reads, scoped to V3 production accounts."""

import re
from typing import Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.rest import fields, row, rows, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.aster import market
from votli.exchanges.aster.auth import Auth, private
from votli.products.fees import rates, schedule


class GetBalance(Auth):
    """Spot balances or the native USDT futures balance."""

    asset: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9\u3400-\u9fff]{1,32}$')


class GetFeeRates(Auth, m.GetFeeRates):
    """Signed V3 commission rates for the selected product and symbol."""


class GetPositions(Auth, m.Symbol):
    """Read position-side risk, leverage and isolated margin on the selected contract."""


class GetPositionMode(Auth):
    pass


def order_id(raw: str) -> int:
    if not re.fullmatch('[1-9][0-9]{0,18}', raw) or int(raw) >= 1 << 63:
        raise ValueError('Invalid Aster order ID')
    return int(raw)


class GetOrder(Auth, m.Symbol):
    order_id: str | None = Field(default=None, pattern=r'^[1-9][0-9]{0,18}$')
    client_id: str | None = Field(default=None, pattern=r'^[.A-Za-z0-9_:/-]{1,36}$')

    @model_validator(mode='after')
    def reference(self) -> Self:
        self.check_reference()
        return self

    def check_reference(self) -> None:
        if (self.order_id is None) == (self.client_id is None):
            raise ValueError('Specify exactly one native or client ID')
        if self.order_id:
            order_id(self.order_id)

    def params(self) -> Row:
        if self.order_id:
            return {'symbol': self.symbol, 'orderId': self.order_id}
        return {'symbol': self.symbol, 'origClientOrderId': self.client_id}


class GetOpenOrders(Auth, m.Symbol):
    """Open orders for one exact native symbol."""


class GetFills(Auth, m.Symbol):
    """Most recent account fills for one native symbol."""

    limit: int = Field(default=20, ge=1, le=1000)


def amount(value: object) -> str:
    raw = text(value)
    number(raw.removeprefix('-'))
    return raw


def identifier(value: object) -> str:
    if type(value) is not int or not 0 < value < 1 << 63:
        raise ValueError('Invalid Aster identifier')
    return str(value)


def order(data: object, symbol: str, *, cash: bool) -> Row:
    item = market.match(data, symbol)
    side = item.get('positionSide')
    if (
        (cash and side is not None)
        or (not cash and side not in ('BOTH', 'LONG', 'SHORT'))
        or item.get('side') not in ('BUY', 'SELL')
    ):
        raise ValueError('Order product or side mismatch')
    if (
        number(item.get('executedQty')) > number(item.get('origQty'))
        and item.get('closePosition') is not True
    ):
        raise ValueError('Inconsistent filled quantity')
    return fields(
        item,
        'symbol side positionSide price avgPrice origQty executedQty reduceOnly closePosition type origType pegPriceType stopPrice activatePrice priceRate priceProtect workingType tif timeInForce time updateTime',
    ) | {
        'orderId': identifier(item.get('orderId')),
        'clientOrderId': text(item.get('clientOrderId')),
        'nativeStatus': text(item.get('status')),
    }


def fill(item: Row, symbol: str, *, cash: bool) -> Row:
    market.match(item, symbol)
    if item.get('side') not in ('BUY', 'SELL') or (
        not cash and item.get('positionSide') not in ('BOTH', 'LONG', 'SHORT')
    ):
        raise ValueError('Invalid trade side')
    positive(item.get('qty'))
    positive(item.get('price'))
    return fields(
        item, 'symbol qty price maker side quoteQty positionSide realizedPnl commissionAsset'
    ) | {
        'tradeId': identifier(item.get('id')),
        'orderId': identifier(item.get('orderId')),
        'time': epoch_ms(item.get('time')),
        'commission': amount(item.get('commission')),
    }


async def balance(req: GetBalance, *, cash: bool) -> Row:
    if not cash and req.asset not in (None, 'USDT'):
        raise ValueError('Expected USDT for this product')
    reply = await private(req, 'account' if cash else 'balance', cash=cash)
    data = rows(row(reply).get('balances') if cash else reply)
    observed = set()
    result = []
    for item in data:
        asset = market.token(item.get('asset'))
        if asset in observed:
            raise ValueError('Duplicate account balance')
        observed.add(asset)
        if (req.asset and asset != req.asset) or (not cash and asset != 'USDT'):
            continue
        keys = ('free', 'locked') if cash else ('balance', 'availableBalance')
        result.append({'asset': asset, **{key: amount(item.get(key)) for key in keys}})
    return {'data': result, 'scope': 'spot' if cash else 'futures'}


def risk(item: Row) -> Row:
    result: Row = {}
    for key in ('isolatedMargin', 'isolatedWallet', 'notional'):
        if key in item:
            result[key] = amount(item[key])
    if 'maxNotionalValue' in item:
        number(item['maxNotionalValue'])
        result['maxNotionalValue'] = item['maxNotionalValue']
    if 'isAutoAddMargin' in item:
        flag = item['isAutoAddMargin']
        if type(flag) is not bool and flag not in ('true', 'false'):
            raise ValueError('Unknown automatic margin flag')
        result['isAutoAddMargin'] = flag is True or flag == 'true'
    return result


async def exposures(req: Auth, symbol: str) -> list[Row]:
    data = rows(await private(req, 'positionRisk', cash=False, symbol=symbol))
    observed = set()
    result = []
    for item in data:
        market.match(item, symbol)
        req.check_scope(item)
        key = text(item.get('positionSide'))
        if key not in ('BOTH', 'LONG', 'SHORT') or key in observed:
            raise ValueError('Position identity mismatch')
        observed.add(key)
        size = amount(item.get('positionAmt'))
        if (
            key != 'BOTH'
            and number(size.removeprefix('-'))
            and size.startswith('-') != (key == 'SHORT')
        ):
            raise ValueError('Wrong position direction')
        result.append(
            fields(
                item,
                'symbol positionSide entryPrice leverage markPrice liquidationPrice marginType updateTime unRealizedProfit',
            )
            | {'positionAmt': size}
            | risk(item)
        )
    if 'BOTH' in observed and len(observed) > 1:
        raise ValueError('Mixed position modes')
    return result


async def positions(req: GetPositions, spec: market.Instrument) -> Row:
    result = await exposures(req, req.symbol)
    return {
        'instId': spec.symbol,
        'data': result,
        'source': 'positionRisk',
        'scope': 'position_side',
        'quantityUnit': 'base',
        'marginCurrency': spec.settle,
        'notionalCurrency': spec.quote,
    }


async def detail(req: GetOrder, *, cash: bool) -> Row:
    native = row(await private(req, 'order', cash=cash, **req.params()))
    req.check_scope(native)
    item = order(native, req.symbol, cash=cash)
    if (req.order_id and item['orderId'] != req.order_id) or (
        req.client_id and item['clientOrderId'] != req.client_id
    ):
        raise ValueError('Incorrect order reference')
    return item


async def pending(req: Auth, symbol: str, *, cash: bool) -> list[Row]:
    result = []
    for entry in rows(await private(req, 'openOrders', cash=cash, symbol=symbol)):
        req.check_scope(entry)
        result.append(order(entry, symbol, cash=cash))
    if len({item['orderId'] for item in result}) != len(result):
        raise ValueError('Duplicate open order')
    return result


async def read(req: Auth, *, cash: bool) -> Row:
    if isinstance(req, GetBalance):
        return await balance(req, cash=cash)
    if isinstance(req, GetPositionMode):
        dual = row(await private(req, 'positionSide/dual', cash=False)).get('dualSidePosition')
        if type(dual) is not bool:
            raise ValueError('Missing position mode')
        return {'positionMode': 'hedge' if dual else 'one-way', 'scope': 'account'}
    if not isinstance(req, (GetOrder, GetPositions, GetOpenOrders, GetFills, GetFeeRates)):
        raise TypeError('Unexpected private query')
    spec = await market.trading_instrument(req.symbol, cash=cash)
    if isinstance(req, GetFeeRates):
        fee = market.match(
            await private(req, 'commissionRate', cash=cash, symbol=req.symbol), req.symbol
        )
        req.check_scope(fee)
        entry = rates(text(fee.get('makerCommissionRate')), text(fee.get('takerCommissionRate')))
        return schedule(req.symbol, [entry], source='commissionRate')
    if isinstance(req, GetPositions):
        return await positions(req, spec)
    if isinstance(req, GetOrder):
        item = await detail(req, cash=cash)
        return {'instId': req.symbol, 'data': [item], 'quantityUnit': 'base'}
    if isinstance(req, GetOpenOrders):
        result = await pending(req, req.symbol, cash=cash)
        key = 'orderId'
    else:
        result = [
            fill(v, req.symbol, cash=cash)
            for v in rows(
                await private(req, 'userTrades', cash=cash, symbol=req.symbol, limit=req.limit)
            )
        ]
        if len(result) > req.limit:
            raise ValueError('Too many fills')
        key = 'tradeId'
    if len({v[key] for v in result}) != len(result):
        raise ValueError('Duplicate Aster record')
    return {'instId': req.symbol, 'data': result, 'quantityUnit': 'base'}
