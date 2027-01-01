"""dYdX Chain REST gateway. A CheckTx response is distinct from block inclusion."""

import time
from typing import TYPE_CHECKING, NamedTuple

from pydantic import Field

from votli.core import models as m
from votli.core.rest import Call, row, text
from votli.exchanges.dydx.indexer import epoch, uint


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'dydx-rest.publicnode.com'
ORIGIN = 'https://' + HOST
CHAIN = 'dydx-mainnet-1'
TXS = '/cosmos/tx/v1beta1/txs'
GAS_LIMIT = 1_000_000


class GetChainHead(m.Request):
    """Latest dYdX mainnet block height and UTC timestamp."""


class GetTransaction(m.Request):
    """Check inclusion and native execution code by transaction hash."""

    tx_hash: str = Field(pattern=r'^[a-fA-F0-9]{64}$')


class Head(NamedTuple):
    height: int
    timestamp: int


async def head() -> Head:
    code, reply = await Call('/cosmos/base/tendermint/v1beta1/blocks/latest').send(ORIGIN)
    if code != 200:
        raise ValueError('Could not verify the chain tip')
    header = row(row(row(reply).get('block')).get('header'))
    if header.get('chain_id') != CHAIN:
        raise ValueError('Unexpected chain')
    block = Head(uint(header.get('height'), 64), epoch(header.get('time')))
    if not block.height or block.timestamp <= 0:
        raise ValueError('Invalid block reference')
    return block


async def latest() -> Row:
    tip = await head()
    return {
        'network': CHAIN,
        'height': tip.height,
        'timestamp': tip.timestamp,
        'receivedAt': time.time_ns() // 1_000_000,
    }


async def transaction(req: GetTransaction) -> Row:
    key = req.tx_hash.upper()
    code, reply = await Call(TXS + '/' + key).send(ORIGIN)
    if code == 404:
        return {
            'network': CHAIN,
            'txHash': key,
            'status': 'unknown',
            'warning': 'Inclusion is unconfirmed. Reconcile the order separately.',
        }
    if code != 200:
        raise ValueError('Could not verify transaction inclusion')
    data = row(row(reply).get('tx_response'))
    height = uint(data.get('height'), 64)
    if text(data.get('txhash')).upper() != key or not height:
        raise ValueError('Inconsistent transaction receipt')
    native_code = uint(data.get('code'))
    return {
        'network': CHAIN,
        'txHash': key,
        'height': height,
        'timestamp': epoch(data.get('timestamp')),
        'included': True,
        'exchangeCode': native_code,
        'executionSucceeded': native_code == 0,
        'fillVerified': False,
    }
