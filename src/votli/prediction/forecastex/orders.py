"""Read the selected broker account. Execution reports and netting have different meanings."""

from typing import TYPE_CHECKING, Annotated, Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.rest import fields, row, rows, text
from votli.prediction.forecastex.account import AccountId, contracts
from votli.prediction.forecastex.client import Session, identifier
from votli.prediction.forecastex.market import Instrument, resolve


if TYPE_CHECKING:
    from votli.core.values import Row

ClientId = Annotated[str, Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')]
ACTIVE = ('Submitted', 'PreSubmitted', 'PendingSubmit', 'PendingCancel', 'PreCancelled')
STATES = (*ACTIVE, 'Inactive', 'Filled', 'Cancelled', 'WarnState')


class Target(m.Symbol):
    account: AccountId


class GetOrder(Target):
    """Read by broker ID or match a client reference against today's snapshot."""

    order_id: str | None = None
    client_id: ClientId | None = None

    @model_validator(mode='after')
    def select_one(self) -> Self:
        if (self.order_id is None) == (self.client_id is None):
            raise ValueError('Supply one IBKR order reference')
        if self.order_id is not None:
            identifier(self.order_id)
        return self


class GetOpenOrders(Target):
    """Active orders including unconfirmed cancellations, scoped to one contract."""


class GetOrderHistory(Target):
    """Today's IBKR order snapshot for one outcome. Broker cap is 1,000 orders per account."""


class GetFills(Target):
    """Executions and separate broker netting reports for both sides of one question."""

    days: int = Field(default=1, ge=1, le=7)


def exchange(data: Row) -> None:
    for key in ('listingExchange', 'listing_exchange'):
        if key in data and data[key] not in ('FORECASTX', 'FORECASTEX'):
            raise ValueError('Not a ForecastEx listing')
    for key in ('secType', 'sec_type'):
        if key in data and data[key] not in ('OPT', 'FOP'):
            raise ValueError('Not an event option')


def owner(data: Row, account: str) -> None:
    keys = {text(data[k]) for k in ('acct', 'account', 'accountCode') if k in data}
    if keys != {account}:
        raise ValueError('Unrelated brokerage account')


def state(data: Row, *, detail: bool) -> Row:
    exchange(data)
    if data.get('side') not in ('BUY', 'B'):
        raise ValueError('Expected an event contract purchase')
    if detail:
        code = data.get('order_status')
        key = identifier(data.get('order_id'))
        filled = contracts(data.get('cum_fill'))
        total = contracts(data.get('total_size'))
    else:
        code = data.get('status')
        key = identifier(data.get('orderId'))
        filled = contracts(data.get('filledQuantity'))
        total = contracts(data.get('totalSize'))
    remaining = data.get('size') if detail else data.get('remainingQuantity')
    if remaining is not None:
        combined = int(contracts(remaining)) + int(filled)
        if combined > int(total) or (code in ACTIVE and combined != int(total)):
            raise ValueError('Inconsistent remaining quantity')
    if (
        code not in STATES
        or total == '0'
        or int(filled) > int(total)
        or (code == 'Filled' and filled != total)
        or (code in ACTIVE and filled == total)
    ):
        raise ValueError('Unverified execution state')
    return {
        'orderId': key,
        'orderStatus': code,
        'quantity': total,
        'filled': filled,
        'quantityUnit': 'contract',
        'instId': identifier(data.get('conid')),
    } | fields(
        data,
        'order_ref average_price avgPrice order_type orderType tif timeInForce remainingQuantity lastExecutionTime_r',
    )


async def detail(session: Session, req: Target, order_id: str) -> Row:
    data = row(await session.get('/iserver/account/order/status/' + identifier(order_id)))
    owner(data, req.account)
    result = state(data, detail=True)
    if result['orderId'] != order_id or result['instId'] != req.symbol:
        raise ValueError('Wrong target order')
    result['cancelEnabled'] = data.get('cannot_cancel_order') is False
    return result


async def daily(session: Session, req: Target) -> Row:
    data = row(await session.get('/iserver/account/orders'))
    if data.get('snapshot') is not True:
        return {'status': 'unknown', 'warning': 'IBKR has not returned a complete order snapshot.'}
    records = rows(data.get('orders'))
    output = []
    for record in records:
        if identifier(record.get('conid')) != req.symbol:
            continue
        owner(record, req.account)
        item = state(record, detail=False)
        if isinstance(req, GetOpenOrders) and item['orderStatus'] not in ACTIVE:
            continue
        if isinstance(req, GetOrder) and item.get('order_ref') != req.client_id:
            continue
        output.append(item)
    limited = len(records) >= 1000
    if len({item['orderId'] for item in output}) != len(output):
        raise ValueError('Duplicate IBKR order ID')
    if isinstance(req, GetOrder):
        if len(output) != 1 or limited:
            return {
                'status': 'unknown',
                'warning': 'No unique client reference in the available snapshot.',
            }
        return output[0]
    result: Row = {'data': output, 'scope': 'today', 'possiblyTruncated': limited}
    if limited:
        result['status'] = 'unknown'
        result['warning'] = 'Snapshot reached the broker cap. Check live orders independently.'
    return result


async def executions(session: Session, req: GetFills, spec: Instrument) -> Row:
    items = rows(await session.get('/iserver/account/trades', days=req.days))
    sides = {o.id: o.label for o in spec.outcomes}
    output = []
    seen = set()
    for report in items:
        symbol = identifier(report.get('conid'))
        if symbol not in sides:
            continue
        owner(report, req.account)
        exchange(report)
        key = text(report.get('execution_id'))
        kind = report.get('side')
        if kind not in ('B', 'N') or key in seen:
            raise ValueError('Unexpected or repeated execution')
        seen.add(key)
        output.append(
            fields(report, 'execution_id order_ref side trade_time_r price commission net_amount')
            | {
                'instId': symbol,
                'outcome': sides[symbol],
                'kind': 'purchase' if kind == 'B' else 'netting',
                'quantity': contracts(report.get('size')),
                'quantityUnit': 'contract',
            }
        )
    return {'scope': 'both_outcomes', 'days': req.days, 'data': output}


async def read(req: Target) -> Row:
    identifier(req.symbol)
    session = Session.load()
    await session.brokerage(req.account)
    spec = await resolve(session, req.symbol)
    context: Row = {
        'instId': req.symbol,
        'account': req.account,
        'outcome': spec.select(req.symbol).label,
    }
    if isinstance(req, GetFills):
        return context | await executions(session, req, spec)
    if isinstance(req, GetOrder) and req.order_id is not None:
        try:
            return context | await detail(session, req, req.order_id)
        except ValueError, OSError:
            return context | {
                'status': 'unknown',
                'warning': 'IBKR order status unavailable or inconsistent. Check the order snapshot and executions.',
            }
    return context | await daily(session, req)
