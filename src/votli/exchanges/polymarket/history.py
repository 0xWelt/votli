"""Authenticated CLOB match history. Wallet activity hashes cannot identify fills."""

import re
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import rows, text
from votli.exchanges.polymarket import market, read
from votli.exchanges.polymarket.auth import Session
from votli.products.order_history import selected


if TYPE_CHECKING:
    from votli.core.values import Row


class GetFillHistory(read.Scope, m.GetFillHistory):
    """Page through this wallet's CLOB matches over [start, end) in UTC ms, default seven days."""


def matched(item: Row, start: int, end: int) -> bool:
    seconds = text(item.get('match_time'))
    if not re.fullmatch('[0-9]{10}', seconds):
        raise ValueError('Invalid CLOB match time')
    stamp = int(seconds) * 1000
    # CLOB filters by whole seconds. Accept only the padded query range.
    if not (start // 1000 - 1 <= int(seconds) <= (end + 999) // 1000):
        raise ValueError('CLOB trade outside queried seconds')
    if (raw := item.get('match_time_micro')) is not None:
        micro = text(raw)
        if not re.fullmatch('[0-9]{16}', micro) or not micro.startswith(seconds):
            raise ValueError('Inconsistent CLOB match precision')
        stamp = int(micro) // 1000
    elif stamp < start < stamp + 1000 or stamp < end < stamp + 1000:
        raise ValueError('Use whole-second boundaries for older CLOB trades')
    return start <= stamp < end


async def fills(req: GetFillHistory) -> Row:
    window = selected(req)
    start, end = window
    session = Session.load(req.signer)
    info = await market.resolve(req.symbol)
    result: list[Row] = []
    seen: set[str] = set()
    cursors: set[str] = set()
    cursor = None
    while True:
        query = read.GetFills(symbol=req.symbol, signer=req.signer, maker=req.maker, cursor=cursor)
        page = await read.page(session, query, info, window=window)
        records = rows(page['data'])
        for item in records:
            key = text(item['tradeId'])
            if key in seen:
                raise ValueError('Duplicate CLOB trade across pages')
            seen.add(key)
            if matched(item, start, end):
                result.append(item)
        if page['nextCursor'] is None:
            break
        cursor = text(page['nextCursor'])
        if not records or cursor in cursors:
            raise ValueError('Stalled CLOB trade history')
        cursors.add(cursor)
    return {
        'kind': req.kind,
        'instId': info.symbol,
        'conditionId': info.condition_id,
        'maker': req.maker,
        'scope': 'clob_matches',
        'source': '/data/trades',
        'startMs': start,
        'endMs': end,
        'count': len(result),
        'confirmedCount': sum(v['state'] == 'TRADE_STATUS_CONFIRMED' for v in result),
        'data': result,
        'quantityUnit': 'share',
        'possiblyTruncated': False,
        'warning': 'Match states include failed and pending settlement. Verify each trade state.',
    }
