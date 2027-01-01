"""Side-token balances, reconciliation and HyperCore actions for HIP-4."""

from decimal import Decimal
from typing import TYPE_CHECKING

from pydantic import Field

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import row, rows, text
from votli.core.values import number, positive
from votli.exchanges.hyperliquid import history, outcomes, read, trade
from votli.exchanges.hyperliquid.client import info


if TYPE_CHECKING:
    from votli.core.values import Row


class GetBalance(read.GetBalance, m.Symbol):
    """The quote balance of an active outcome at the supplied account address."""


class GetPositions(read.GetBalance, m.Symbol):
    """Both outcome token balances held by this account."""


class GetOrder(outcomes.Side, read.GetOrder):
    """Look up one order by reference, outcome number and binary side."""


class GetOpenOrders(outcomes.Side, read.GetOpenOrders):
    """Resting orders on the selected side token."""


class GetFills(outcomes.Side, read.GetFills):
    """This side's fills among the address's 2,000 most recent fills."""


class GetOrderHistory(outcomes.Side, history.GetOrderHistory):
    """Orders for one exact outcome side in the address's recent order history."""


class GetFillHistory(outcomes.Side, history.GetFillHistory):
    """Unaggregated fills for one side in a bounded UTC window across retained fills."""


async def archive(req: GetOrderHistory | GetFillHistory) -> Row:
    spec, settlement = await outcomes.historical_instrument(req.symbol)
    side = spec.outcomes[int(req.outcome)]
    page = await history.archive(req, coin=side.coin, asset_id=side.asset_id)
    return page | {
        'coin': side.coin,
        'sideIndex': side.id,
        'label': side.label,
        'outcomeSettled': settlement is not None,
    }


class PlaceOrder(outcomes.Side, trade.PlaceOrder):
    """Limit order in whole outcome tokens. The buy/sell direction is independent of the binary side."""

    asset_id: int = Field(
        ge=outcomes.OFFSET, lt=2**32, description='Numeric order asset of the selected side'
    )


class CancelOrder(outcomes.Side, trade.CancelOrder):
    """Cancel a verified active order on one exact side token."""

    asset_id: int = Field(
        ge=outcomes.OFFSET, lt=2**32, description='Numeric order asset of the selected side'
    )


async def inventory(req: GetBalance | GetPositions) -> Row:
    spec = (await outcomes.catalog()).resolve(req.symbol)
    if not spec.quote:
        raise ValueError('Unknown outcome collateral')
    raw = row(await info('spotClearinghouseState', user=req.address))
    selected = {s.token: s for s in spec.outcomes}
    seen = set()
    data = []
    for item in rows(raw.get('balances')):
        coin = text(item.get('coin'))
        if coin not in selected and coin != spec.quote:
            continue
        if coin in seen:
            raise ValueError('Duplicate token balance')
        seen.add(coin)
        if (coin == spec.quote) != isinstance(req, GetBalance):
            continue
        total = number(item.get('total'))
        if number(item.get('hold')) > total:
            raise ValueError('Invalid reserved amount')
        balance: Row = {'coin': coin, 'total': item['total'], 'hold': item['hold']}
        if coin in selected:
            side = selected[coin]
            balance.update(sideIndex=side.id, label=side.label, assetId=side.asset_id)
        data.append(balance)
    return {
        'instId': spec.symbol,
        'quote': spec.quote,
        'data': data,
        'quantityUnit': 'quote' if isinstance(req, GetBalance) else 'base',
    }


async def reconcile(req: GetOrder | GetOpenOrders | GetFills) -> Row:
    # A settled outcome can disappear from the active catalog. Native coin IDs are stable.
    code = outcomes.encoding(req.symbol, req.outcome)
    coin = f'#{code}'
    if isinstance(req, GetOrder):
        data = await read.order(req.model_copy(update={'symbol': coin}))
    elif isinstance(req, GetOpenOrders):
        data = await read.orders(req.model_copy(update={'symbol': coin}))
    else:
        data = await read.fills(req.model_copy(update={'symbol': coin}))
    return data | {
        'instId': req.symbol,
        'sideIndex': req.outcome,
        'coin': coin,
        'assetId': outcomes.OFFSET + code,
    }


async def prepare(req: PlaceOrder | CancelOrder) -> Row:
    code = outcomes.encoding(req.symbol, req.outcome)
    if req.asset_id != outcomes.OFFSET + code:
        raise ValueError('Outcome and order asset mismatch')
    if isinstance(req, PlaceOrder):
        if req.reduce_only or req.order_type != 'limit':
            raise UnsupportedError(
                'Outcome tokens require a native limit order',
                capability='reduce_only' if req.reduce_only else 'market_order',
            )
        price = positive(req.price)
        if price >= 1 or price % Decimal('0.00000001') or positive(req.quantity) % 1:
            raise ValueError('Invalid outcome price or fractional token size')
    checked = req.check or req.submit
    plan = trade.envelope(req, trade.action(req, None), 'prediction', checked)
    plan.update(
        coin=f'#{code}',
        assetId=req.asset_id,
        sideIndex=req.outcome,
        lookup=text(plan['lookup']) + ' --outcome ' + req.outcome,
    )
    if checked:
        spec = (await outcomes.catalog()).resolve(req.symbol)
        side = spec.outcomes[int(req.outcome)]
        if not spec.quote or side.asset_id != req.asset_id:
            raise ValueError('Incomplete outcome metadata')
        plan.update(
            label=side.label,
            quote=spec.quote,
            question=spec.question,
            description=spec.description,
            eventId=spec.event_id,
        )
    return plan
