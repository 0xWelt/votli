"""Read raw allowance and inventory on one Base block. No signing or approvals."""

import re
from typing import TYPE_CHECKING

from votli.auth.eip712 import Address
from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import Call, row, text
from votli.prediction.limitless import market, read
from votli.prediction.limitless.client import address, uint


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'mainnet.base.org'
CHAIN = 8453
USDC = '0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913'
CTF = '0xC9c98965297Bc527861c898329Ee280632B76e18'


class CheckApproval(m.Request):
    """Check an explicit address with Base public RPC, without granting any approvals."""

    symbol: str
    address: Address
    outcome: str


class GetBalance(m.Request):
    """Read the raw USDC balance at a public address via the Base RPC."""

    address: Address


def supported(spec: market.Instrument) -> None:
    read.clob(spec)
    if spec.collateral.lower() != USDC.lower() or spec.decimals != 6:
        raise UnsupportedError('Unsupported collateral', capability='usdc')
    if spec.fee_module_type not in ('COLLATERAL', None):
        raise UnsupportedError('Unsupported fee module', capability='fee_module')
    if not spec.exchange or (spec.fee_module_type == 'COLLATERAL') != bool(spec.fee_module):
        raise ValueError('Incomplete venue metadata')


async def rpc(method: str, params: list[object]) -> str:
    if method not in ('eth_chainId', 'eth_blockNumber', 'eth_call'):
        raise ValueError('Only public Base reads are available')
    payload = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}
    code, data = await Call('/', method='POST', payload=payload).send('https://' + HOST)
    reply = row(data)
    if (
        code != 200
        or reply.get('jsonrpc') != '2.0'
        or type(reply.get('id')) is not int
        or reply['id'] != 1
        or reply.get('error') is not None
    ):
        raise ValueError('Base public RPC read failed')
    return text(reply.get('result'))


async def block() -> str:
    if await rpc('eth_chainId', []) != hex(CHAIN):
        raise ValueError('Wrong network')
    height = await rpc('eth_blockNumber', [])
    if not re.fullmatch('0x[1-9a-fA-F][0-9a-fA-F]{0,15}', height):
        raise ValueError('Missing block number')
    return height


async def query(at: str, contract: str, signature: str, *args: str | int) -> int:
    from eth_abi import encode
    from eth_utils import keccak

    types = signature.partition('(')[2][:-1].split(',')
    calldata = keccak(text=signature)[:4] + encode(types, args)
    raw = await rpc('eth_call', [{'to': contract, 'data': '0x' + calldata.hex()}, at])
    if not re.fullmatch('0x[a-fA-F0-9]{64}', raw):
        raise ValueError('Invalid contract return value')
    return int(raw, 16)


async def balance(owner: str, at: str) -> Row:
    amount = await query(at, USDC, 'balanceOf(address)', address(owner))
    return {
        'address': owner,
        'block': int(at, 16),
        'chainId': CHAIN,
        'currency': 'USDC',
        'quantityUnit': 'raw',
        'decimals': 6,
        'balance': str(amount),
    }


async def verify(spec: market.Instrument, owner: str, outcome: str) -> Row:
    supported(spec)
    exchange = text(spec.exchange)
    key = int(uint(spec.select(outcome).id))
    at = await block()
    funds = await balance(owner, at)
    spenders = {}
    for target in (exchange, spec.adapter):
        if target:
            allowed = await query(at, CTF, 'isApprovedForAll(address,address)', owner, target)
            if allowed not in (0, 1):
                raise ValueError('Invalid operator flag')
            spenders[target] = bool(allowed)
    allowances = {}
    for target in (exchange, spec.fee_module):
        if target:
            allowances[target] = str(
                await query(at, USDC, 'allowance(address,address)', owner, target)
            )
    amount = await query(at, CTF, 'balanceOf(address,uint256)', owner, key)
    return funds | {
        'instId': spec.symbol,
        'outcome': outcome,
        'tokenBalance': str(amount),
        'tokenApprovals': spenders,
        'usdcAllowances': allowances,
    }


async def inspect(req: CheckApproval | GetBalance) -> Row:
    address(req.address)
    if isinstance(req, GetBalance):
        return await balance(req.address, await block())
    spec = market.instrument(await market.resolve(req.symbol))
    return await verify(spec, req.address, req.outcome)
