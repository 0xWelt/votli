"""Hyperliquid ledger pages cover the trading address before filtering by coin."""

import re
from typing import Literal

from votli.core import models as m
from votli.core.rest import row, rows, text
from votli.core.values import Row, epoch_ms
from votli.exchanges.hyperliquid.client import info
from votli.exchanges.hyperliquid.history import RANGE_LIMIT, AccountWindow
from votli.exchanges.hyperliquid.market import instruments, resolve, uint
from votli.exchanges.hyperliquid.read import amount


class GetFundingPayments(m.Archive, AccountWindow):
    """Read one account page of funding payments for a native perpetual coin."""

    kind = 'funding_payments'


class GetNonFundingLedgerUpdates(m.Exportable, AccountWindow):
    """Read one address-wide page of non-funding ledger events across products."""


async def page(
    req: AccountWindow, source: Literal['userFunding', 'userNonFundingLedgerUpdates']
) -> tuple[list[Row], Row]:
    items = rows(
        await info(source, user=req.address, startTime=req.start_time, endTime=req.end_time - 1)
    )
    times = []
    for item in items:
        stamp = epoch_ms(item.get('time'))
        if (
            not req.start_time <= stamp < req.end_time
            or text(item.get('user', req.address)).lower() != req.address.lower()
            or not re.fullmatch('0x[0-9a-fA-F]{64}', text(item.get('hash')))
        ):
            raise ValueError('Unexpected account ledger entry')
        times.append(stamp)
    full = len(items) >= RANGE_LIMIT
    boundary = times[-1] if full else None
    stalled = full and (boundary == req.start_time or times != sorted(times))
    return items, {
        'source': source,
        'address': req.address,
        'startMs': req.start_time,
        'endMs': req.end_time,
        'accountCount': len(items),
        'possiblyTruncated': full,
        'nextStartTime': None if stalled else boundary,
        'narrowWindow': stalled,
    }


async def funding(req: GetFundingPayments) -> Row:
    market = resolve(await instruments(cash=False), req.symbol)
    items, metadata = await page(req, 'userFunding')
    data: list[Row] = []
    seen = set()
    for item in items:
        delta = row(item.get('delta'))
        if delta.get('type') != 'funding':
            raise ValueError('Expected a funding payment')
        if text(delta.get('coin')) != market.symbol:
            continue
        stamp = epoch_ms(item['time'])
        digest = text(item['hash'])
        key = (stamp, digest.lower())
        if key in seen or uint(delta.get('asset', market.asset_id)) != market.asset_id:
            raise ValueError('Repeated or mismatched funding entry')
        seen.add(key)
        samples = delta.get('nSamples')
        data.append(
            {
                'time': stamp,
                'hash': digest,
                'size': amount(delta.get('szi')),
                'payment': amount(text(delta.get('usdc')).strip()),
                'rate': amount(delta.get('fundingRate')),
                'nSamples': None if samples is None else uint(samples),
            }
        )
    return metadata | {
        'kind': req.kind,
        'scope': 'address_coin',
        'instId': market.symbol,
        'assetId': market.asset_id,
        'quantityUnit': 'base',
        'settle': market.settle,
        'positivePayment': 'credit',
        'count': len(data),
        'data': data,
    }


EVENTS = frozenset(
    [
        'deposit',
        'withdraw',
        'internalTransfer',
        'subAccountTransfer',
        'liquidation',
        'vaultCreate',
        'vaultDeposit',
        'vaultDistribution',
        'vaultWithdraw',
        'vaultLeaderCommission',
        'spotTransfer',
        'accountClassTransfer',
        'spotGenesis',
        'rewardsClaim',
        'send',
        'cStakingTransfer',
        'borrowLend',
        'hip3LiquidatorDeposit',
        'hip3LiquidatorWithdraw',
        'accountActivationGas',
        'deployGasAuction',
        'gossipPriorityGasAuction',
        'reserveRequestWeight',
    ]
)
AMOUNTS = frozenset(
    [
        'usdc',
        'amount',
        'fee',
        'nativeTokenFee',
        'usdcValue',
        'interestAmount',
        'liquidatedNtlPos',
        'accountValue',
        'requestedUsd',
        'commission',
        'closingCost',
        'basis',
        'netWithdrawnUsd',
    ]
)
LABELS = frozenset(
    ['token', 'feeToken', 'operation', 'dex', 'sourceDex', 'destinationDex', 'leverageType']
)


def parties(delta: Row, address: str) -> Row:
    fields: Row = {}
    for key in ('user', 'destination', 'vault'):
        if key in delta:
            party = text(delta[key])
            if not re.fullmatch('0x[0-9a-fA-F]{40}', party):
                raise ValueError('Invalid ledger address')
            fields[key] = party
    if (
        'user' in fields
        and 'destination' in fields
        and address.lower()
        not in (
            text(fields['user']).lower(),
            text(fields['destination']).lower(),
        )
    ):
        raise ValueError('Transfer does not involve the trading address')
    return fields


def change(delta: Row, address: str) -> Row:
    """Allowlist event fields. Transfers can identify the receiver instead of the sender."""
    kind = text(delta.get('type'))
    if not re.fullmatch('[a-zA-Z][a-zA-Z0-9_]{0,63}', kind) or kind == 'funding':
        raise ValueError('Unexpected ledger type')
    fields: Row = {'type': kind}
    for key in sorted(AMOUNTS.intersection(delta)):
        fields[key] = amount(delta[key])
    for key in sorted(LABELS.intersection(delta)):
        value = delta[key]
        if not isinstance(value, str) or not value.isprintable() or len(value) > 160:
            raise ValueError('Invalid ledger label')
        fields[key] = value
    for key in ('nonce', 'weight'):
        if key in delta:
            fields[key] = None if key == 'nonce' and delta[key] is None else uint(delta[key])
    for key in ('isDeposit', 'toPerp'):
        if key in delta:
            if type(delta[key]) is not bool:
                raise ValueError('Invalid transfer direction')
            fields[key] = delta[key]
    fields.update(parties(delta, address))
    if 'liquidatedPositions' in delta:
        fields['liquidatedPositions'] = [
            {'coin': text(pos.get('coin')), 'szi': amount(pos.get('szi'))}
            for pos in rows(delta['liquidatedPositions'])
        ]
    return fields | {
        'partialDetails': kind not in EVENTS
        or fields.keys() != delta.keys()
        or not AMOUNTS.intersection(fields)
    }


async def updates(req: GetNonFundingLedgerUpdates) -> Row:
    items, metadata = await page(req, 'userNonFundingLedgerUpdates')
    data = [
        {
            'time': epoch_ms(item['time']),
            'hash': item['hash'],
            'delta': change(row(item.get('delta')), req.address),
        }
        for item in items
    ]
    return metadata | {
        'scope': 'address',
        'sharedAcrossProducts': True,
        'kind': 'non_funding_ledger_updates',
        'count': len(data),
        'data': data,
    }
