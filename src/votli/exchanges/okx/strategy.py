"""Trace OKX TWAP and smart iceberg parents without treating triggers as fills."""

from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.rest import fields, signed_metric, text
from votli.core.values import Row, positive
from votli.exchanges.okx import client as api
from votli.exchanges.okx.order import instrument_type
from votli.products.receipts import client_id, order_id
from votli.products.strategies import Strategy, Support, progress


if TYPE_CHECKING:
    from votli.products.strategies import GetStrategy


def scope(item: Row, symbol: str, product: str) -> None:
    spot = product == 'spot'
    if (
        item.get('instId') != symbol
        or item.get('instType') != ('SPOT' if spot else instrument_type(symbol))
        or item.get('tdMode') not in (('cash',) if spot else ('isolated', 'cross'))
        or item.get('side') not in ('buy', 'sell')
    ):
        raise ValueError('Unexpected OKX strategy scope')


async def parent(auth: api.Auth, req: GetStrategy, product: str) -> Row:
    by = (
        {'algoId': order_id(req.strategy_id)}
        if req.strategy_id
        else {'algoClOrdId': client_id(text(req.strategy_client_id))}
    )
    item = api.one(await api.get(api.ALGO, auth, **by))
    scope(item, req.symbol, product)
    if (
        any(item.get(k) != v for k, v in by.items())
        or item.get('ordType') not in OKXStrategy.support.types
    ):
        raise ValueError('Unexpected OKX strategy reference or type')
    positive(item.get('sz'))
    ids = item.get('ordIdList')
    if ids is not None and not isinstance(ids, list):
        raise ValueError('Malformed OKX child list')
    children = [order_id(text(oid)) for oid in ids or []]
    if len(set(children)) != len(children):
        raise ValueError('Duplicate OKX child')
    result: Row = {
        'strategyId': order_id(text(item.get('algoId'))),
        'type': item['ordType'],
        'state': text(item.get('state')),
        'quantity': item['sz'],
        'filled': None,
        'remaining': None,
        'childOrderIds': children,
        'childrenComplete': None,
        **fields(
            item,
            'side tdMode posSide szLimit pxLimit timeInterval pxSpread pxVar lmtOrderNumber aggressiveness cTime uTime',
        ),
        'warning': 'Verify child fills separately. Triggered size and listed IDs do not establish total execution.',
    }
    if item.get('algoClOrdId'):
        result['strategyClientId'] = client_id(text(item['algoClOrdId']))
    return result


async def child(auth: api.Auth, req: GetStrategy, product: str, data: Row, oid: str) -> Row:
    item = api.one(await api.get(api.ORDER, auth, instId=req.symbol, ordId=oid))
    scope(item, req.symbol, product)
    if (
        item.get('ordId') != oid
        or item.get('algoId') != data['strategyId']
        or item.get('side') != data['side']
        or item.get('tdMode') != data['tdMode']
        or (product != 'spot' and item.get('posSide') != data.get('posSide'))
        or (
            product == 'spot'
            and item.get('ordType') == 'market'
            and item.get('tgtCcy') != 'base_ccy'
        )
    ):
        raise ValueError('OKX child does not match parent')
    fee = signed_metric(item.get('fee'))
    if fee is not None and not item.get('feeCcy') and Decimal(fee) == 0:
        fee = None
    return {
        'orderId': oid,
        'state': text(item.get('state')),
        **progress(item.get('sz'), item.get('accFillSz')),
        **fields(item, 'avgPx uTime'),
        **({'fee': fee, 'feeAsset': text(item.get('feeCcy'))} if fee is not None else {}),
    }


class OKXStrategy(Strategy):
    venue = 'okx'
    support = Support(types=('twap', 'smart_iceberg'), children='order_ids', client=True)

    async def inspect(self, req: GetStrategy) -> Row:
        oid = order_id(req.child_order_id) if req.child_order_id else None
        auth = api.credentials()
        result = await parent(auth, req, self.product)
        if oid:
            result['child'] = await child(auth, req, self.product, result, oid)
        return result
