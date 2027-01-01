"""Account reads use the configured Opinion key and the native CLOB account routes."""

import re
from typing import TYPE_CHECKING

from pydantic import Field

from votli.core import models as m
from votli.core.rest import decimal_string, fields, row, rows, text
from votli.core.values import number
from votli.prediction.opinion.client import Session, address, digest, identifier, page_info, token


if TYPE_CHECKING:
    from votli.core.values import Row


CHAIN = '56'


class GetBalance(m.Request):
    """Read available and frozen balances and the associated wallets."""


class Page(m.Request):
    symbol: str | None = None
    limit: int = Field(default=10, ge=1, le=20)
    page: int = Field(default=1, ge=1)


class GetPositions(Page):
    """Read shares and claim state for the current account."""


class GetFills(Page):
    """Inspect trades, including unsettled and failed records. Verify each status."""


class GetOpenOrders(Page):
    """Pending orders for the account or one binary market."""


class GetOrderHistory(Page):
    """One page across all native order states including pending orders."""


class GetOrder(m.Symbol):
    """Look up the exact order ID on a binary market."""

    order_id: str


def reference(raw: object) -> str:
    value = decimal_string(raw)
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}', value):
        raise ValueError('Invalid Opinion order ID')
    return value


def code(data: Row, key: str, labels: tuple[str, ...]) -> int:
    value = data.get(key)
    if type(value) is not int or not 1 <= value <= len(labels):
        raise ValueError('Unrecognized Opinion code')
    label = data.get(key + 'Enum')
    if label is not None and text(label).casefold() not in labels[value - 1].split('|'):
        raise ValueError('Conflicting Opinion codes')
    return value


def amounts(data: Row, names: str) -> Row:
    result: Row = {}
    for name in names.split():
        amount = text(data.get(name))
        number(amount)
        result[name] = amount
    return result


async def balance(session: Session) -> Row:
    data = await session.get('/user/balance', chain_id=CHAIN)
    if data.get('chainId') != CHAIN:
        raise ValueError('Unexpected account chain')
    coins = []
    seen = set()
    for coin in rows(data.get('balances')):
        asset = address(coin.get('quoteToken'))
        scale = coin.get('tokenDecimals')
        if asset.lower() in seen or type(scale) is not int or not 0 <= scale <= 255:
            raise ValueError('Ambiguous quote balance')
        seen.add(asset.lower())
        coins.append(
            {'quoteToken': asset, 'tokenDecimals': scale}
            | amounts(coin, 'availableBalance frozenBalance totalBalance')
        )
    return {
        'chainId': CHAIN,
        'walletAddress': address(data.get('walletAddress')),
        'multiSignAddress': address(data.get('multiSignAddress'))
        if data.get('multiSignAddress')
        else None,
        'balances': coins,
        'quantityUnit': 'quote',
    }


def scoped(data: Row, symbol: str | None) -> Row:
    key = identifier(data.get('marketId'))
    if (symbol is not None and key != symbol) or data.get('chainId', CHAIN) != CHAIN:
        raise ValueError('Unrelated market or chain')
    code(data, 'outcomeSide', ('yes', 'no'))
    return fields(
        data,
        'marketTitle rootMarketId rootMarketTitle outcome outcomeSide outcomeSideEnum quoteToken',
    ) | {'marketId': key}


def position(data: Row, symbol: str | None) -> Row:
    return (
        scoped(data, symbol)
        | amounts(data, 'sharesOwned sharesFrozen')
        | {
            'conditionId': digest(data.get('conditionId')),
            'tokenId': token(data.get('tokenId')),
            'quantityUnit': 'share',
        }
        | fields(
            data,
            'marketStatus marketStatusEnum marketCutoffAt avgEntryPrice currentValueInQuoteToken unrealizedPnl unrealizedPnlPercent claimStatus claimStatusEnum',
        )
    )


STATUSES = ('pending', 'finished|filled', 'canceled|cancelled', 'expired', 'failed')


def trade(data: Row, symbol: str | None) -> Row:
    result = scoped(data, symbol)
    code(data, 'status', STATUSES)
    if text(data.get('side')).lower() not in ('buy', 'sell'):
        raise ValueError('Unexpected trade side')
    return (
        result
        | fields(
            data,
            'tradeNo orderNo txHash status statusEnum side feeFormatted fee createdAt profit chainId',
        )
        | amounts(data, 'price shares amount')
    )


def order(data: Row, symbol: str | None, *, pending: bool = False) -> Row:
    result = scoped(data, symbol)
    status = code(data, 'status', STATUSES)
    if pending and status != 1:
        raise ValueError('Unexpected non-pending order')
    code(data, 'side', ('buy', 'sell'))
    code(data, 'tradingMethod', ('market', 'limit'))
    if 'tradingUnit' in data:
        code(data, 'tradingUnit', ('quote', 'shares'))
    if 'postOnly' in data and type(data['postOnly']) is not bool:
        raise ValueError('Expected a post-only flag')
    result.update(
        {
            'orderId': reference(data.get('orderId')),
            **fields(
                data,
                'transNo status statusEnum side sideEnum tradingMethod tradingMethodEnum tradingUnit tradingUnitEnum postOnly orderAmount orderShares price createdAt expiresAt profit',
            ),
            **amounts(data, 'filledShares filledAmount'),
        }
    )
    if data.get('trades') is not None:
        executions = [trade(t, text(result['marketId'])) for t in rows(data['trades'])]
        for fill in executions:
            if fill['outcomeSide'] != result['outcomeSide'] or text(fill['side']).lower() != (
                'buy' if result['side'] == 1 else 'sell'
            ):
                raise ValueError('Unrelated execution')
        ids = [t['tradeNo'] for t in executions if t.get('tradeNo')]
        if len(set(ids)) != len(ids):
            raise ValueError('Duplicate execution')
        result['trades'] = executions
    return result


async def detail(session: Session, symbol: str, order_id: str) -> Row:
    identifier(symbol)
    data = await session.get('/order/' + reference(order_id))
    result = order(row(data.get('orderData')), symbol)
    if result['orderId'] != order_id:
        raise ValueError('Unexpected order ID')
    return result


async def page(session: Session, req: Page) -> Row:
    query: Row = {'chainId': CHAIN, 'page': req.page, 'limit': req.limit}
    if req.symbol is not None:
        query['marketId'] = identifier(req.symbol)
    pending = isinstance(req, GetOpenOrders)
    if pending:
        query['status'] = '1'
    path = (
        '/positions'
        if isinstance(req, GetPositions)
        else '/trade'
        if isinstance(req, GetFills)
        else '/order'
    )
    data = await session.get(path, **query)
    items = rows(data.get('list'))
    info = page_info(data, items, req.page, req.limit)
    if isinstance(req, GetPositions):
        formatted = [position(t, req.symbol) for t in items]
        keys = [p['tokenId'] for p in formatted]
    elif isinstance(req, GetFills):
        formatted = [trade(t, req.symbol) for t in items]
        keys = [t['tradeNo'] for t in formatted if t.get('tradeNo')]
    else:
        formatted = [order(t, req.symbol, pending=pending) for t in items]
        keys = [o['orderId'] for o in formatted]
    if len(keys) != len(set(keys)):
        raise ValueError('Duplicate account rows')
    return info | {'data': formatted, 'chainId': CHAIN}


async def read(req: GetBalance | Page | GetOrder) -> Row:
    session = Session.load()
    if isinstance(req, GetBalance):
        return await balance(session)
    if isinstance(req, GetOrder):
        return {'data': await detail(session, req.symbol, req.order_id)}
    return await page(session, req)
