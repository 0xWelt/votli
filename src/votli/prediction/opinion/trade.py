"""Small single-dispatch boundary for the Opinion CLOB."""

import time
from typing import TYPE_CHECKING

from votli.auth.eip712 import signature
from votli.core.rest import Call, one, row, rows, text
from votli.core.values import number, positive
from votli.prediction.opinion import market, order, read
from votli.prediction.opinion.client import ORIGIN, PREFIX, Session, address, identifier, result
from votli.prediction.opinion.order import SCALE, USDT, CancelOrder, PlaceOrder


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.native import Send


def lookup(symbol: str, order_id: str | None = None) -> str:
    prefix = 'vt --venue opinion --product prediction trade '
    arg = ' --symbol ' + identifier(symbol)
    if order_id is None:
        return prefix + 'get-order-history' + arg
    return prefix + 'get-order' + arg + ' --order-id ' + read.reference(order_id)


async def prepare(req: PlaceOrder | CancelOrder) -> Row:
    if isinstance(req, CancelOrder):
        follow = lookup(req.symbol, req.order_id)
        if req.check or req.submit:
            await market.resolve(req.symbol)
        return {'instId': req.symbol, 'orderId': req.order_id, 'lookup': follow}
    maker, taker = order.amounts(req)
    plan = req.model_dump(mode='json', exclude={'check', 'submit'}) | {
        'makerAmount': str(maker),
        'takerAmount': str(taker),
        'amountDecimals': 18,
        'walletMode': 'safe',
        'chainId': read.CHAIN,
        'quoteToken': USDT,
        'lookup': lookup(req.symbol),
        'approvalChecked': False,
        'priceBound': req.price,
        'minimumQuote': str(order.MINIMUM_QUOTE),
        'venueFeesMayApply': True,
    }
    if req.order_type == 'market':
        plan['warning'] = 'No price bound. The exchange enforces the final notional and fees.'
    if req.check or req.submit:
        spec = await order.current(req)
        plan.update(market=spec.model_dump(mode='json'), typedData=order.typed(req, maker, taker))
    return plan


async def funds(session: Session, req: PlaceOrder, spec: market.Instrument, maker: int) -> None:
    account = await read.balance(session)
    if (
        address(account['walletAddress']).lower() != req.signer.lower()
        or address(account['multiSignAddress']).lower() != req.maker.lower()
    ):
        raise ValueError('Credential belongs to a different wallet')
    if req.side == 'buy':
        coin = one(
            [r for r in rows(account['balances']) if address(r.get('quoteToken')).lower() == USDT]
        )
        if coin.get('tokenDecimals') != 18 or number(coin.get('availableBalance')) * SCALE < maker:
            raise ValueError('Insufficient available collateral')
    else:
        data = await read.page(session, read.GetPositions(symbol=req.symbol, limit=20))
        holding = one([p for p in rows(data['data']) if p['tokenId'] == req.outcome])
        if (
            address(holding.get('quoteToken')).lower() != USDT
            or holding.get('conditionId') != spec.condition_id
            or holding.get('outcomeSide') != spec.outcomes.index(spec.select(req.outcome)) + 1
            or (number(holding['sharesOwned']) - number(holding['sharesFrozen'])) * SCALE < maker
        ):
            raise ValueError('Unverified share balance')


async def placement(session: Session, req: PlaceOrder, plan: Row) -> tuple[Call, market.Instrument]:
    from eth_utils import to_checksum_address

    spec = await order.current(req)
    if spec.model_dump(mode='json') != plan['market']:
        raise ValueError('Market changed before signing')
    data = row(plan['typedData'])
    await funds(session, req, spec, int(text(plan.get('makerAmount'))))
    order.active(spec)
    signed = signature('Opinion BNB Smart Chain Order', req.signer, data)
    if await order.current(req) != spec:
        raise ValueError('Market changed during signing')
    order.active(spec)
    body = row(data['message']) | {
        'signature': signed,
        'sign': signed,
        'topicId': int(req.symbol),
        'contractAddress': '',
        'currencyAddress': to_checksum_address(USDT),
        'price': format(positive(req.price).normalize(), 'f') if req.price is not None else '0',
        'tradingMethod': 1 if req.order_type == 'market' else 2,
        'timestamp': time.time_ns() // 10**9,
        'safeRate': '0',
        'orderExpTime': '0',
        'postOnly': req.post_only,
    }
    return Call(PREFIX + '/order', method='POST', payload=body), spec


def acknowledgement(req: PlaceOrder, spec: market.Instrument, raw: Row) -> Row:
    data = read.order(raw, req.symbol)
    buy = req.side == 'buy'
    limit = req.order_type == 'limit'
    if (
        data['outcomeSide'] != spec.outcomes.index(spec.select(req.outcome)) + 1
        or data['side'] != (1 if buy else 2)
        or data['tradingMethod'] != (2 if limit else 1)
        or data.get('postOnly', False) is not req.post_only
        or address(data.get('quoteToken')).lower() != USDT
        or (limit and positive(data.get('price')) != positive(req.price))
        or ('tokenId' in raw and raw['tokenId'] != req.outcome)
        or (data.get('outcome') and data['outcome'] != spec.select(req.outcome).label)
    ):
        raise ValueError('Unrelated order receipt')
    maker, taker = order.amounts(req)
    if (limit or not buy) and positive(data.get('orderShares')) * SCALE != (
        taker if buy else maker
    ):
        raise ValueError('Unexpected share size')
    if (limit or buy) and positive(data.get('orderAmount')) * SCALE != (maker if buy else taker):
        raise ValueError('Unexpected quote amount')
    paid = number(data.get('filledAmount'))
    shares = number(data.get('filledShares'))
    if shares and paid >= shares:
        raise ValueError('Out-of-range fill price')
    if bool(paid) != bool(shares) or (
        limit
        and (
            (paid > shares * positive(req.price)) if buy else (paid < shares * positive(req.price))
        )
    ):
        raise ValueError('Inconsistent fill')
    total = maker if not limit or not buy else taker
    filled = (paid if buy and not limit else shares) * SCALE
    if filled > total:
        raise ValueError('Overfilled receipt')
    status = data['status']
    if 0 < filled < total:
        outcome = 'partial'
    elif status in (3, 4, 5):
        outcome = 'unknown' if filled else 'rejected'
    elif status == 2 and not filled:
        outcome = 'unknown'
    else:
        outcome = 'accepted'
    key = text(data['orderId'])
    return {'status': outcome, 'orderId': key, 'lookup': lookup(req.symbol, key), 'data': data}


async def authorize(req: PlaceOrder | CancelOrder, plan: Row) -> Send:
    session = Session.load()
    if isinstance(req, PlaceOrder):
        call, spec = await placement(session, req, plan)
    else:
        spec = None
        original = await read.detail(session, req.symbol, req.order_id)
        if original['status'] != 1:
            raise ValueError('Not pending')
        call = Call(PREFIX + '/order/cancel', method='POST', payload={'orderId': req.order_id})

    async def send() -> Row:
        code, body = await call.send(ORIGIN, session.headers)
        raw = row(body)
        error = raw.get('errno')
        if (
            code in (401, 403) or (code in (200, 400) and type(error) is int and error == 10610)
        ) and not raw.get('result'):
            return {'status': 'rejected'}
        response = result(code, body)
        if isinstance(req, CancelOrder):
            if (
                response.get('result') is True
                and response.get('orderId', req.order_id) == req.order_id
            ):
                return {'status': 'accepted', 'orderId': req.order_id}
            return {}
        if spec is None:
            return {}
        return acknowledgement(req, spec, row(response.get('orderData')))

    return send
