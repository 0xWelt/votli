"""Exactly one CLOB write using the signed market instance, never a series alias."""

import shlex
import time
from typing import TYPE_CHECKING
from uuid import uuid4

from votli.auth.eip712 import signature
from votli.core.errors import UnsupportedError
from votli.core.rest import Call, row, text
from votli.core.values import positive
from votli.prediction.limitless import approval, market, order, read
from votli.prediction.limitless.auth import Session
from votli.prediction.limitless.client import address, slug, uint
from votli.prediction.limitless.order import CancelOrder, PlaceOrder


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.native import Send


def follow(symbol: str, flag: str, reference: str) -> str:
    return f'vt --venue limitless --product prediction trade get-order --symbol {slug(symbol)} --{flag}={shlex.quote(reference)}'


def snapshot(spec: market.Instrument) -> Row:
    data = spec.model_dump(mode='json', exclude={'outcomes'})
    data['tokens'] = [v.id for v in spec.outcomes]
    return data


async def prepare(req: PlaceOrder | CancelOrder) -> Row:
    if isinstance(req, CancelOrder):
        key = read.order_id(req.order_id)
        if req.check or req.submit:
            read.clob(market.instrument(await market.resolve(req.symbol)))
        return {
            'instId': slug(req.symbol),
            'orderId': key,
            'lookup': follow(req.symbol, 'order-id', key),
        }
    maker, taker = order.amounts(req)
    client = req.client_id or str(uuid4())
    plan = req.model_dump(mode='json', exclude={'check', 'submit', 'client_id'}) | {
        'clientId': client,
        'lookup': follow(req.symbol, 'client-id', client),
        'makerAmount': str(maker),
        'takerAmount': str(taker),
        'amountDecimals': 6,
        'approvalRpc': approval.HOST,
        'requiredScope': 'trading',
        'profileMode': 'eoa',
    }
    if req.time_in_force == 'fok':
        plan['warning'] = 'FOK has no price bound. The signed minimum output is one raw unit.'
    if req.check or req.submit:
        spec = await order.current(req)
        plan.update(
            typedData=order.typed(req, spec, maker, taker),
            instrumentChecked=True,
            market=snapshot(spec),
        )
    return plan


def verify_funds(spec: market.Instrument, req: PlaceOrder, plan: Row, funds: Row) -> None:
    amount = int(uint(plan['makerAmount']))
    approvals = row(funds['tokenApprovals'])
    allowances = row(funds['usdcAllowances'])
    if req.side == 'buy':
        if (
            int(uint(funds.get('balance'))) < amount
            or int(uint(allowances.get(text(spec.exchange)))) < amount
        ):
            raise ValueError('Insufficient USDC')
    elif (
        int(uint(funds['tokenBalance'])) < amount
        or not approvals
        or not all(v is True for v in approvals.values())
    ):
        raise ValueError('Insufficient shares or missing approval')
    if (
        spec.fee_module
        and not req.post_only
        and spec.fee_enabled is not False
        and not int(uint(allowances.get(spec.fee_module)))
    ):
        raise ValueError('Missing USDC fee allowance')


async def placement(req: PlaceOrder, plan: Row, profile: Row) -> tuple[Call, market.Instrument]:
    if profile['mode'] != 'eoa':
        raise UnsupportedError('External EOA mode required', capability='wallet_mode')
    if text(profile['account']).lower() != req.address.lower():
        raise ValueError('Wrong signer')
    data = row(plan['typedData'])
    spec = await order.current(req)
    if snapshot(spec) != plan['market']:
        raise ValueError('Trading venue or slot changed')
    if not spec.fee_module and spec.fee_enabled and profile['feeRateBps'] != req.fee_rate_bps:
        raise ValueError('Fee rate changed')
    if row(data['message'])['feeRateBps'] != order.fee(req, spec):
        raise ValueError('Inconsistent signed fee')
    verify_funds(spec, req, plan, await approval.verify(spec, req.address, req.outcome))
    order.expiry(spec)
    signed = signature('Limitless Base Order', req.address, data)
    native = row(data['message']) | {'signature': signed}
    if req.price:
        native['price'] = positive(req.price)
    refreshed = await order.current(req)
    if snapshot(refreshed) != snapshot(spec):
        raise ValueError('Market changed during signing')
    stamp = time.time_ns() // 1000000
    if stamp >= spec.expires_at:
        raise ValueError('Expired during signing')
    body = {
        'order': native,
        'ownerId': profile['profileId'],
        'orderType': req.time_in_force.upper(),
        'marketSlug': spec.symbol,
        'postOnly': req.post_only,
        'clientOrderId': plan['clientId'],
        'stpPolicy': req.self_trade_prevention,
        'timestamp': stamp,
        'recvWindow': min(10000, spec.expires_at - stamp),
    }
    return Call('/orders', method='POST', payload=body), spec


async def cancel(
    session: Session, req: CancelOrder, profile: Row
) -> tuple[Call, market.Instrument]:
    spec = market.instrument(await market.resolve(req.symbol))
    read.clob(spec)
    key = read.order_id(req.order_id)
    existing = await read.lookup(
        session, read.GetOrder(symbol=req.symbol, order_id=key), spec, profile
    )
    if existing.get('orderId') != key or existing.get('status') == 'unknown':
        raise ValueError('Unverified target order')
    return Call('/orders/' + key, method='DELETE'), spec


async def authorize(req: PlaceOrder | CancelOrder, plan: Row) -> Send:
    session = Session.load()
    profile = await session.profile()
    scopes = await session.scopes()
    if scopes is not None and 'trading' not in scopes:
        raise ValueError('Missing trading scope')
    call, spec = (
        await placement(req, plan, profile)
        if isinstance(req, PlaceOrder)
        else await cancel(session, req, profile)
    )

    async def send() -> Row:
        code, body = await session.send(call)
        result = receipt(req, code, row(body), plan, spec, profile)
        if scopes is None:
            result['warning'] = 'Token management unavailable. Trading scope enforced by Limitless.'
        return result | {'scopeChecked': scopes is not None}

    return send


def match(req: PlaceOrder, raw: Row, plan: Row) -> None:
    expected = row(row(plan['typedData'])['message'])
    if (
        row(raw.get('market')).get('slug') != req.symbol
        or raw.get('orderType') != req.time_in_force.upper()
        or raw.get('taker') not in (None, expected['taker'])
        or not isinstance(raw.get('tokenId'), str)
        or (
            raw.get('price') is not None
            and (not req.price or positive(str(raw['price'])) != positive(req.price))
        )
        or any(address(raw.get(k)).lower() != req.address.lower() for k in ('maker', 'signer'))
        or any(
            uint(raw.get(k)) != uint(expected[k])
            for k in (
                'salt',
                'tokenId',
                'makerAmount',
                'takerAmount',
                'side',
                'signatureType',
                'nonce',
                'feeRateBps',
            )
        )
    ):
        raise ValueError('Order receipt mismatch')


def receipt(
    req: PlaceOrder | CancelOrder,
    code: int,
    data: Row,
    plan: Row,
    spec: market.Instrument,
    profile: Row,
) -> Row:
    if code in (400, 401, 403, 404, 425) and data.get('message') and not data.get('order'):
        return {'status': 'rejected'}
    if isinstance(req, CancelOrder):
        if (
            code == 200
            and data.get('message')
            in ('Order canceled successfully', 'Delayed order canceled successfully')
            and not data.get('error')
        ):
            return {'status': 'accepted', 'orderId': req.order_id}
        return {}
    if code != 201 or data.get('error'):
        return {}
    raw = row(data.get('order'))
    match(req, raw, plan)
    detail = row(data.get('execution'))
    result = read.terms(raw, spec, profile) | read.execution(detail)
    if result.get('clientOrderId') != plan['clientId']:
        return {}
    changes = detail.get('stpMakerCancels', [])
    if not isinstance(changes, list) or any(not isinstance(v, str) for v in changes):
        raise ValueError('Invalid self-trade receipt')
    result['stpMakerCancels'] = [read.order_id(v) for v in changes]
    if len(set(changes)) != len(changes):
        raise ValueError('Duplicate self-trade receipt')
    result['lookup'] = follow(req.symbol, 'order-id', text(result['orderId']))
    result['status'] = outcome(req, result)
    return result


def outcome(req: PlaceOrder, result: Row) -> str:
    state = result['settlementStatus']
    totals = row(result['totalsRaw'])
    shares = int(uint(totals.get('contractsGross')))
    usd = int(uint(totals.get('usdGross')))
    if (
        state in ('FAILED', 'RETRYING')
        or (not shares) != (not usd)
        or bool(shares) != result['matched']
    ):
        return 'unknown'
    if state == 'CANCELED':
        return 'unknown' if shares else 'rejected'
    if state in ('UNMATCHED', 'DELAYED'):
        return 'unknown' if shares else 'accepted'
    if not shares:
        return 'unknown'
    return checked_fill(req, usd, shares)


def checked_fill(req: PlaceOrder, usd: int, shares: int) -> str:
    maker, taker = order.amounts(req)
    spent = usd if req.side == 'buy' else shares
    if req.price:
        bound = positive(req.price) * shares
        if (req.side == 'buy' and usd > bound) or (req.side == 'sell' and usd < bound):
            return 'unknown'
    if spent > maker:
        return 'unknown'
    if req.time_in_force == 'gtc':
        expected = taker if req.side == 'buy' else maker
        if shares > expected:
            return 'unknown'
        return 'partial' if shares < expected else 'accepted'
    if req.time_in_force == 'fok' and spent != maker:
        return 'unknown'
    return 'partial' if spent < maker else 'accepted'
