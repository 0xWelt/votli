"""Verify an event account's own order rules. Never select a different broker account."""

import time
from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.core.rest import Call, decimal_string, fields, row, rows, text
from votli.core.values import number, positive
from votli.prediction.forecastex import market, orders
from votli.prediction.forecastex.client import PREFIX, VENUE, Session, identifier


if TYPE_CHECKING:
    from decimal import Decimal

    from votli.core.values import Row


class GetTradingRules(orders.Target):
    """Inspect IBKR buy rules for the selected account and exact outcome conid."""


def names(value: object) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError('Missing contract rules')
    return [text(s) for s in value]


async def account_rules(session: Session, spec: market.Instrument, account: str) -> Row:
    call = Call(
        PREFIX + '/iserver/contract/rules',
        method='POST',
        payload={'conid': int(spec.symbol), 'exchange': VENUE, 'isBuy': True, 'modifyOrder': False},
    )
    data = row(await session.read(call))
    if identifier(data.get('conid', spec.symbol)) != spec.symbol or data.get(
        'exchange', VENUE
    ) not in (VENUE, 'FORECASTEX'):
        raise ValueError('Wrong contract')
    allowed = names(data.get('canTradeAcctIds'))
    result: Row = {
        'canTrade': account in allowed,
        'orderTypes': names(data.get('orderTypes')),
        'tifTypes': names(data.get('tifTypes')),
        'forceOrderPreview': data.get('forceOrderPreview'),
        'sizeIncrement': decimal_string(data.get('sizeIncrement')),
        'increments': [fields(r, 'lowerEdge increment') for r in rows(data.get('incrementRules'))],
    }
    if type(result['forceOrderPreview']) is not bool or (
        'priceMagnifier' in data
        and data['priceMagnifier'] is not None
        and type(data['priceMagnifier']) is not int
    ):
        raise ValueError('Missing preview policy')
    return result | fields(data, 'priceMagnifier cashCcy')


async def inspect(req: GetTradingRules) -> Row:
    identifier(req.symbol)
    session = Session.load()
    flags = await session.brokerage(req.account)
    spec = await market.resolve(session, req.symbol)
    return flags | {
        'instId': req.symbol,
        'side': spec.side,
        'rules': await account_rules(session, spec, req.account),
    }


def contract_static(spec: market.Instrument, rules: Row, outcome: str) -> None:
    if spec.select(spec.symbol).label.lower() != outcome or (
        spec.strike_label and spec.strike_label != rules.get('threshold')
    ):
        raise ValueError('Wrong outcome side')
    if (
        rules.get('asset_class') != 'OPT'
        or rules.get('payout') != '$1.00'
        or rules.get('price_increment') != '$0.01'
    ):
        raise UnsupportedError('Expected the native USD option contract', capability='contract')
    end = rules.get('last_trade_time')
    if type(end) is not int or end <= time.time_ns() // 10**9:
        raise ValueError('Unknown or elapsed trading deadline')


def permits(data: Row, quantity: int, price: Decimal, tif: str) -> None:
    if (
        data.get('canTrade') is not True
        or data.get('cashCcy', 'USD') != 'USD'
        or data.get('priceMagnifier', 1) != 1
    ):
        raise ValueError('USD trade permissions unverified')
    if data.get('forceOrderPreview') is not False:
        raise UnsupportedError('IBKR requires an external preview', capability='broker_preview')
    if not {'lmt', 'limit'}.intersection(s.lower() for s in names(data.get('orderTypes'))):
        raise ValueError('Limit orders not enabled')
    supported = False
    for item in names(data.get('tifTypes')):
        name, _, scope = item.upper().partition('/')
        modes = set(scope.split(','))
        if name == tif.upper() and (not scope or modes.intersection({'LMT', 'LIMIT', 'O'})):
            supported = True
    if not supported or quantity % positive(data.get('sizeIncrement')):
        raise ValueError('Unsupported time in force or size')
    bands = {}
    for item in rows(data.get('increments')):
        edge = number(decimal_string(item.get('lowerEdge')))
        if edge in bands:
            raise ValueError('Ambiguous tick schedule')
        bands[edge] = positive(decimal_string(item.get('increment')))
    lower = max(edge for edge in bands if edge <= price)
    if (price - lower) % bands[lower]:
        raise ValueError('Invalid contract tick')
