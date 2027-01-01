"""Single-chain EVM swaps with explicit raw amounts and CLASSIC liquidity."""

import re
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import Field, model_validator

from votli.auth.eip712 import Address
from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import fields, row, rows, text
from votli.exchanges.uniswap.client import encode, request


if TYPE_CHECKING:
    from votli.core.values import Row


NATIVE = '0x' + '0' * 40
AMM = ('V2', 'V3', 'V4')
Units = Annotated[
    str,
    Field(
        pattern=r'^[1-9][0-9]{0,77}$',
        description='Positive integer in the smallest units of the specified token.',
    ),
]


def address(value: object) -> str:
    raw = text(value)
    if not re.fullmatch('0x[a-fA-F0-9]{40}', raw):
        raise ValueError('Invalid EVM address')
    return raw.lower()


def units(value: object) -> int:
    raw = text(value)
    if not re.fullmatch('[1-9][0-9]{0,77}', raw) or int(raw) >= 1 << 256:
        raise ValueError('Expected a positive uint256 amount')
    return int(raw)


def chain(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError('Invalid chain ID')
    if value == 501000101:
        raise UnsupportedError('Expected an EVM network', capability='chain_id')
    return value


class GetSupportedChains(m.Request):
    """List EVM chains and protocols reported by the Trading API."""


class OnChain(m.Request):
    chain_id: int = Field(gt=0)


class GetTokens(OnChain):
    """Discover token addresses and decimals on one chain."""

    limit: int = Field(default=100, ge=1, le=1000)
    sort: Literal['default', 'tvl', 'volume_24h', 'bridgeable'] = 'default'


class GetQuote(OnChain):
    """Obtain a same-chain CLASSIC swap quote in token base units."""

    swapper: Address
    token_in: Address
    token_out: Address
    amount: Units
    trade_type: Literal['exact-input', 'exact-output']
    slippage: str = Field(
        pattern=r'^(?:0|[1-9][0-9]?|100)(?:\.[0-9]{1,2})?$',
        description='Percentage, e.g. 0.5 for 0.5%.',
    )
    recipient: Address | None = None
    wrapped_native: Address | None = Field(
        default=None,
        description='Verified wrapped token if a native asset uses a wrapped pool endpoint.',
    )
    protocol: Literal['classic', 'v2', 'v3', 'v4'] = 'classic'
    routing: Literal['best-price', 'fastest'] = 'best-price'

    @model_validator(mode='after')
    def check(self) -> Self:
        units(self.amount)
        if (
            self.token_in.lower() == self.token_out.lower()
            or NATIVE in (self.swapper.lower(), (self.recipient or '').lower())
            or Decimal(self.slippage) > 100
        ):
            raise ValueError('Invalid pair, wallet or tolerance')
        return self

    @property
    def protocols(self) -> tuple[str, ...]:
        return AMM if self.protocol == 'classic' else (self.protocol.upper(),)

    def params(self) -> Row:
        return {
            'swapper': self.swapper,
            'tokenIn': self.token_in,
            'tokenOut': self.token_out,
            'tokenInChainId': chain(self.chain_id),
            'tokenOutChainId': self.chain_id,
            'amount': self.amount,
            'type': self.trade_type.replace('-', '_').upper(),
            'slippageTolerance': Decimal(self.slippage),
            'routingPreference': self.routing.replace('-', '_').upper(),
            'protocols': list(self.protocols),
            'recipient': self.recipient or self.swapper,
        }


async def chains() -> Row:
    raw = await request('supported_chains')
    data = []
    seen = set()
    for item in rows(raw.get('chains')):
        if item.get('chainId') == 501000101:
            continue
        key = chain(item.get('chainId'))
        if key in seen:
            raise ValueError('Duplicate chain')
        seen.add(key)
        protocols = item.get('protocols')
        actions = item.get('actions')
        if (
            not isinstance(protocols, list)
            or not isinstance(actions, list)
            or not all(isinstance(v, str) for v in protocols + actions)
        ):
            raise ValueError('Missing chain features')
        allowed = [p for p in AMM if p in protocols]
        if 'SWAP' in actions and allowed:
            data.append(
                {'chainId': key, 'chainName': text(item.get('chainName')), 'protocols': allowed}
            )
    return {'requestId': raw['requestId'], 'data': data}


async def tokens(req: GetTokens) -> Row:
    raw = await request(
        'tokens', query={'chainId': chain(req.chain_id), 'limit': req.limit, 'sort': req.sort}
    )
    result = []
    seen = set()
    for item in rows(raw.get('tokens')):
        key = address(item.get('address'))
        places = item.get('decimals')
        if (
            chain(item.get('chainId')) != req.chain_id
            or key in seen
            or type(places) is not int
            or not 0 <= places <= 255
        ):
            raise ValueError('Invalid token identity or precision')
        seen.add(key)
        result.append(fields(item, 'chainId address symbol name decimals'))
    if len(result) > req.limit:
        raise ValueError('Unexpected token count')
    return {'requestId': raw['requestId'], 'data': result}


def endpoint(value: str, req: GetQuote, target: str) -> bool:
    if value == target.lower():
        return True
    return (
        target == NATIVE and req.wrapped_native is not None and value == req.wrapped_native.lower()
    )


def paths(req: GetQuote, raw: object) -> list[list[str]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError('Empty routing graph')
    routes = []
    for path in raw:
        previous = None
        route = []
        for step in rows(path):
            kind = text(step.get('type'))
            if kind not in {p.lower() + '-pool' for p in req.protocols}:
                raise UnsupportedError('Unexpected pool protocol', capability='protocol')
            lhs, rhs = row(step.get('tokenIn')), row(step.get('tokenOut'))
            if any(chain(v.get('chainId')) != req.chain_id for v in (lhs, rhs)):
                raise ValueError('Wrong route network')
            start, end = address(lhs.get('address')), address(rhs.get('address'))
            if start == end or (previous is not None and previous != start):
                raise ValueError('Disconnected route')
            if not route and not endpoint(start, req, req.token_in):
                raise ValueError('Wrong route input')
            previous = end
            route.append(kind)
        if not route or previous is None or not endpoint(previous, req, req.token_out):
            raise ValueError('Wrong route output')
        routes.append(route)
    return routes


def verify(req: GetQuote, quote: Row) -> Row:
    source, target = row(quote.get('input')), row(quote.get('output'))
    incoming, outgoing = units(source.get('amount')), units(target.get('amount'))
    exact = req.trade_type == 'exact-input'
    wallet = address(quote.get('swapper'))
    recipient = address(target.get('recipient', wallet))
    if (
        chain(quote.get('chainId')) != req.chain_id
        or wallet != req.swapper.lower()
        or recipient != (req.recipient or req.swapper).lower()
        or address(source.get('token')) != req.token_in.lower()
        or address(target.get('token')) != req.token_out.lower()
        or (incoming if exact else outgoing) != units(req.amount)
        or quote.get('tradeType') != req.params()['type']
        or isinstance(quote.get('slippage'), bool)
        or quote.get('slippage') != Decimal(req.slippage)
    ):
        raise ValueError('Quote does not match the requested terms')
    outputs = rows(quote.get('aggregatedOutputs', []))
    for output in outputs:
        if address(output.get('token')) != req.token_out.lower() or (
            address(output.get('recipient')) != recipient and output.get('fee') != 'INTEGRATOR'
        ):
            raise ValueError('Unexpected quote distribution')
    if quote.get('txFailureReasons'):
        raise ValueError('Native quote simulation failed')
    return {
        'quoteId': text(quote.get('quoteId')),
        'chainId': req.chain_id,
        'swapper': wallet,
        'recipient': recipient,
        'amountIn': str(incoming),
        'amountOut': str(outgoing),
        'routes': paths(req, quote.get('route')),
        'outputs': [fields(o, 'recipient token amount minAmount bps fee') for o in outputs],
        **fields(quote, 'gasFee gasFeeUSD portionBips portionAmount blockNumber'),
        **fields(source, 'maximumAmount'),
        **fields(target, 'minimumAmount'),
    }


async def get_quote(req: GetQuote) -> Row:
    raw = await request('quote', body=req.params())
    if (
        raw.get('routing') != 'CLASSIC'
        or raw.get('permitData') is not None
        or raw.get('permitTransaction') is not None
    ):
        raise UnsupportedError('Unexpected routing or signing requirement', capability='routing')
    quote = row(raw.get('quote'))
    return verify(req, quote) | {
        'routing': 'CLASSIC',
        'quoteJson': encode(quote),
        'requestId': raw['requestId'],
        'submitted': False,
    }


async def read(req: m.Request) -> Row:
    if isinstance(req, GetSupportedChains):
        return await chains()
    if isinstance(req, GetTokens):
        return await tokens(req)
    if isinstance(req, GetQuote):
        return await get_quote(req)
    raise ValueError('Unexpected Uniswap market query')
