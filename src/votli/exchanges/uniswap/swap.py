"""Keep allowance checks, unsigned calldata and observed transaction state distinct."""

import re
import time
from typing import TYPE_CHECKING

from pydantic import Field

from votli.auth.eip712 import Address
from votli.core.errors import UnsupportedError
from votli.core.rest import decode, fields, one, row, rows, text
from votli.exchanges.uniswap.client import request
from votli.exchanges.uniswap.quote import (
    NATIVE,
    GetQuote,
    OnChain,
    Units,
    address,
    chain,
    units,
    verify,
)


if TYPE_CHECKING:
    from votli.core.values import Row


class CheckApproval(OnChain):
    """Inspect whether the input token needs allowance or a reset. Never grant it."""

    wallet: Address
    token: Address
    amount: Units


class CreateSwap(GetQuote):
    """Create unsigned router calldata for an exact quote. No signing or broadcast."""

    quote_id: str = Field(min_length=1, max_length=200)
    quote_json: str = Field(min_length=2, description='Exact quoteJson returned by get-quote')
    router: Address = Field(description='Expected Universal Router address verified for this chain')
    deadline: int = Field(gt=0, description='Unix seconds')


class GetSwap(OnChain):
    """Check the Trading API status for one EVM transaction hash."""

    tx_hash: str = Field(pattern=r'^0x[a-fA-F0-9]{64}$')


def value(raw: object) -> int:
    amount = text(raw)
    if (
        not re.fullmatch(r'0|[1-9][0-9]{0,77}|0x[0-9a-fA-F]{1,64}', amount)
        or int(amount, 0) >= 1 << 256
    ):
        raise ValueError('Invalid transaction value')
    return int(amount, 0)


def transaction(item: Row, network: int, wallet: str, to: str) -> bytes:
    if (
        chain(item.get('chainId')) != network
        or address(item.get('to')) != to.lower()
        or address(item.get('from')) != wallet.lower()
        or to.lower() == NATIVE
    ):
        raise ValueError('Transaction identity mismatch')
    data = text(item.get('data'))
    if not re.fullmatch('0x(?:[0-9a-fA-F]{2}){4,}', data):
        raise ValueError('Invalid calldata')
    return bytes.fromhex(data[2:])


def allowance(req: CheckApproval, raw: object, *, reset: bool) -> Row:
    tx = row(raw)
    data = transaction(tx, req.chain_id, req.wallet, req.token)
    # approve(address,uint256), zero-padded spender and one uint256 value.
    if value(tx.get('value')) or len(data) != 68 or data[:4].hex() != '095ea7b3' or any(data[4:16]):
        raise ValueError('Unexpected approval transaction')
    spender = '0x' + data[16:36].hex()
    size = int.from_bytes(data[36:], 'big')
    if spender == NATIVE or (size != 0 if reset else size < units(req.amount)):
        raise ValueError('Invalid approval terms')
    return {'spender': spender, 'allowance': str(size), 'unlimited': size == (1 << 256) - 1}


async def approval(req: CheckApproval) -> Row:
    network = chain(req.chain_id)
    units(req.amount)
    if req.wallet.lower() == NATIVE:
        raise ValueError('Expected a wallet address')
    if req.token.lower() == NATIVE:
        raise UnsupportedError(
            'Native currency has no ERC-20 allowance', capability='token_approval'
        )
    raw = await request(
        'check_approval',
        body={
            'walletAddress': req.wallet,
            'token': req.token,
            'amount': req.amount,
            'chainId': network,
        },
    )
    if 'approval' not in raw:
        raise ValueError('No explicit approval result')
    grant = allowance(req, raw['approval'], reset=False) if raw['approval'] is not None else None
    reset = allowance(req, raw['cancel'], reset=True) if raw.get('cancel') is not None else None
    if reset and (not grant or grant['spender'] != reset['spender']):
        raise ValueError('Approval reset mismatch')
    return {
        'requestId': raw['requestId'],
        'chainId': network,
        'token': req.token,
        'amount': req.amount,
        'wallet': req.wallet,
        'approvalRequired': grant is not None,
        'resetRequired': reset is not None,
        'approval': grant,
        'submitted': False,
    }


def verify_execution(data: bytes, deadline: int) -> None:
    from eth_abi import decode as unpack
    from eth_abi import encode as pack
    from eth_abi.exceptions import DecodingError

    if data[:4].hex() != '3593564c':
        raise UnsupportedError(
            'Expected a deadline-bound Universal Router execution', capability='router_method'
        )
    types = ('bytes', 'bytes[]', 'uint256')
    try:
        commands, inputs, expires = unpack(types, data[4:])
    except DecodingError, OverflowError, ValueError:
        raise ValueError('Malformed router transaction') from None
    if (
        not commands
        or len(commands) != len(inputs)
        or expires != deadline
        or pack(types, (commands, inputs, expires)) != data[4:]
    ):
        raise ValueError('Router execution envelope mismatch')


async def build(req: CreateSwap) -> Row:
    quote = row(decode(req.quote_json.encode()))
    meta = verify(req, quote)
    if meta['quoteId'] != req.quote_id or req.deadline <= int(time.time()):
        raise ValueError('Mismatched quote or expired deadline')
    if {'signature', 'permitData', 'permitTransaction', 'swapTransaction'} & quote.keys():
        raise UnsupportedError('Unexpected signing data', capability='signature')
    raw = await request(
        'swap',
        body={
            'quote': quote,
            'simulateTransaction': True,
            'deadline': req.deadline,
            'safetyMode': 'SAFE',
        },
    )
    tx = row(raw.get('swap'))
    data = transaction(tx, req.chain_id, req.swapper, req.router)
    expected = 0
    if req.token_in == NATIVE:
        expected = units(
            req.amount if req.trade_type == 'exact-input' else meta.get('maximumAmount')
        )
    if value(tx.get('value')) != expected or req.deadline <= int(time.time()):
        raise ValueError('Unexpected native amount or expired transaction')
    verify_execution(data, req.deadline)
    return meta | {
        'requestId': raw['requestId'],
        'status': 'unsigned',
        'submitted': False,
        'calldataVerified': False,
        'transaction': fields(
            tx, 'chainId from to data value gasLimit maxFeePerGas maxPriorityFeePerGas gasPrice'
        ),
        'warning': 'Review and simulate the router commands independently before any signature.',
    }


async def status(req: GetSwap) -> Row:
    network = chain(req.chain_id)
    raw = await request('swaps', query={'chainId': network, 'txHashes': req.tx_hash})
    item = one(rows(raw.get('swaps')))
    if (
        text(item.get('txHash')).lower() != req.tx_hash.lower()
        or item.get('hashType', 'TX') != 'TX'
        or item.get('swapType', 'CLASSIC') != 'CLASSIC'
        or chain(item.get('fillChainId', network)) != network
    ):
        raise ValueError('Unexpected swap identity')
    state = text(item.get('status'))
    if state not in ('PENDING', 'SUCCESS', 'NOT_FOUND', 'FAILED', 'EXPIRED'):
        raise ValueError('Unexpected transaction state')
    result: Row = {
        'requestId': raw['requestId'],
        'chainId': network,
        'txHash': req.tx_hash,
        'nativeStatus': state,
        'executionSucceeded': True
        if state == 'SUCCESS'
        else False
        if state in ('FAILED', 'EXPIRED')
        else None,
    }
    if state == 'NOT_FOUND':
        result['status'] = 'unknown'
    return result
