"""Native UniswapX state by order ID, without exposing the executable order."""

import re
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.auth.eip712 import Address
from votli.core.rest import one, row, rows, text
from votli.exchanges.uniswap.client import request
from votli.exchanges.uniswap.quote import OnChain, address, chain, units


if TYPE_CHECKING:
    from votli.core.values import Row


class GetOrder(OnChain):
    """Look up one gasless order. An order ID is independent of its settlement transaction."""

    order_id: str = Field(pattern=r'^0x[a-fA-F0-9]{64}$', description='Original UniswapX order ID')
    order_type: Literal['Dutch_V2', 'Dutch_V3', 'Limit', 'Priority'] | None = Field(
        default=None, description='Optional native order family'
    )
    swapper: Address | None = Field(default=None, description='Expected swapper when known')


def settlements(item: Row) -> list[Row]:
    data = rows(item.get('settledAmounts', []))
    if not data:
        return []
    source = address(row(item['input']).get('token')) if 'input' in item else None
    targets = {address(output.get('token')) for output in rows(item.get('outputs', []))}
    result: list[Row] = []
    for leg in data:
        token_in = address(leg.get('tokenIn'))
        token_out = address(leg.get('tokenOut'))
        if (
            token_in == token_out
            or (source is not None and token_in != source)
            or (targets and token_out not in targets)
        ):
            raise ValueError('Gasless settlement token mismatch')
        result.append(
            {
                'tokenIn': token_in,
                'tokenOut': token_out,
                'amountIn': str(units(leg.get('amountIn'))),
                'amountOut': str(units(leg.get('amountOut'))),
            }
        )
    return result


async def get_order(req: GetOrder) -> Row:
    network = chain(req.chain_id)
    query: Row = {'orderId': req.order_id}
    if req.order_type:
        query['orderType'] = req.order_type
    response = await request('orders', query=query)
    result: Row = {'requestId': response['requestId'], 'chainId': network, 'orderId': req.order_id}
    items = rows(response.get('orders'))
    if not items:
        return result | {'status': 'unknown', 'nativeStatus': None}
    item = one(items)
    kind = text(item.get('type'))
    expected = 'DutchLimit' if req.order_type == 'Limit' else req.order_type
    if (
        text(item.get('orderId')).lower() != req.order_id.lower()
        or chain(item.get('chainId')) != network
        or kind not in ('Dutch', 'DutchLimit', 'Dutch_V2', 'Dutch_V3', 'Priority')
        or (expected and expected != kind)
    ):
        raise ValueError('Wrong UniswapX order identity')
    wallet = address(item['swapper']) if 'swapper' in item else None
    if req.swapper and req.swapper.lower() != wallet:
        raise ValueError('Wrong UniswapX swapper')
    state = text(item.get('orderStatus'))
    if state not in (
        'open',
        'expired',
        'error',
        'cancelled',
        'filled',
        'unverified',
        'insufficient-funds',
    ):
        raise ValueError('Unexpected UniswapX order status')
    result.update(nativeStatus=state, orderType=kind, swapper=wallet)
    if state == 'unverified':
        result['status'] = 'unknown'
    if state == 'filled':
        result['settledAmounts'] = settlements(item)
        if 'txHash' in item:
            tx = text(item['txHash']).removeprefix('0x')
            if not re.fullmatch('[a-fA-F0-9]{64}', tx):
                raise ValueError('Invalid settlement transaction')
            result['txHash'] = '0x' + tx.lower()
    return result
