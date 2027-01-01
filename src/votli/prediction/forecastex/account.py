"""IBKR account scope and portfolio access, without changing the selected account."""

from typing import TYPE_CHECKING, Annotated

from pydantic import Field

from votli.core import models as m
from votli.core.rest import decimal_string, fields, one, row, rows
from votli.core.values import number
from votli.prediction.forecastex.client import Session, identifier
from votli.prediction.forecastex.market import Instrument, resolve


if TYPE_CHECKING:
    from votli.core.values import Row

AccountId = Annotated[
    str,
    Field(
        pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$', description='Already selected IBKR account ID'
    ),
]


class GetPermissions(m.Request):
    """Inspect the selected brokerage account and event flags. No session takeover."""

    account: AccountId


class GetBalance(m.Request):
    """Read account-wide USD cash only. It does not measure contract buying power."""

    account: AccountId


class GetPositions(m.Symbol):
    """Read one selected outcome by its conid. Netting may settle separately."""

    account: AccountId


async def portfolio(session: Session, account: str) -> None:
    await session.brokerage(account)
    available = rows(await session.get('/portfolio/accounts'))
    item = one([r for r in available if r.get('accountId') == account])
    if item.get('id', account) != account:
        raise ValueError('Mismatched portfolio account')


def cash(data: Row, account: str) -> Row:
    usd = row(data.get('USD'))
    if usd.get('acctcode') != account or usd.get('currency') != 'USD':
        raise ValueError('Expected a USD ledger for the selected account')
    ledger: Row = {'scope': 'brokerage_account', 'account': account, 'currency': 'USD'}
    for field in ('cashbalance', 'settledcash'):
        amount = decimal_string(usd.get(field))
        number(amount.removeprefix('-'))
        ledger[field] = amount
    return ledger | fields(usd, 'timestamp')


def contracts(value: object) -> str:
    qty = number(decimal_string(value))
    if qty != int(qty):
        raise ValueError('Expected a whole number of contracts')
    return str(int(qty))


def position(data: Row, account: str, spec: Instrument) -> Row:
    if (
        data.get('acctId') != account
        or identifier(data.get('conid')) != spec.symbol
        or data.get('currency') != 'USD'
        or data.get('isEventContract', True) is not True
        or data.get('assetClass', 'OPT') not in ('OPT', 'FOP')
        or data.get('listingExchange', 'FORECASTX') not in ('FORECASTX', 'FORECASTEX')
        or ('undConid' in data and identifier(data.get('undConid')) != spec.event_id)
    ):
        raise ValueError('Unrelated position')
    return fields(
        data, 'currency mktPrice mktValue avgCost avgPrice realizedPnl unrealizedPnl model'
    ) | {
        'instId': spec.symbol,
        'side': spec.side,
        'quantityUnit': 'contract',
        'position': contracts(data.get('position')),
    }


async def read(req: GetPermissions | GetBalance | GetPositions) -> Row:
    session = Session.load()
    if isinstance(req, GetPermissions):
        return await session.brokerage(req.account)
    if isinstance(req, GetPositions):
        identifier(req.symbol)
    await portfolio(session, req.account)
    path = '/portfolio/' + req.account
    if isinstance(req, GetBalance):
        return cash(row(await session.get(path + '/ledger')), req.account)
    spec = await resolve(session, req.symbol)
    items = rows(await session.get(path + '/position/' + spec.symbol))
    data = [position(item, req.account, spec) for item in items]
    if len({r.get('model') for r in data}) != len(data):
        raise ValueError('Duplicate position')
    return {'account': req.account, 'instId': spec.symbol, 'data': data}
