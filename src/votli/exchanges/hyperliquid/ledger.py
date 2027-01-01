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


async def page(req: AccountWindow, source: Literal['userFunding']) -> tuple[list[Row], Row]:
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
