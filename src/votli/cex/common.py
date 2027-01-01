"""Validation, order references and private exports shared by venue adapters."""

import json
import re
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from votli.core.values import Row, number, positive


if TYPE_CHECKING:
    from decimal import Decimal


def order_id(value: str) -> str:
    if not re.fullmatch('[1-9][0-9]{0,31}', value):
        raise ValueError('无效的 ordId')
    return value


def client_id(value: str) -> str:
    if not re.fullmatch('[a-zA-Z0-9]{1,32}', value):
        raise ValueError('无效的 clOrdId')
    return value


def side(direction: str, *, opening: bool) -> str:
    if direction not in ('long', 'short'):
        raise ValueError('方向不支持')
    return 'buy' if (direction == 'long') == opening else 'sell'


def identify(items: list[Row], seed: str) -> list[Row]:
    legs = items[0].get('attachAlgoOrds')
    if (
        len(items) == 1
        and isinstance(legs, list)
        and legs
        and ('tpTriggerRatio' in legs[0] or 'slTriggerRatio' in legs[0])
    ):
        attached = [
            leg | {'attachAlgoClOrdId': f'{seed[:29]}S{i:02d}'} for i, leg in enumerate(legs)
        ]
        return [items[0] | {'clOrdId': seed, 'attachAlgoOrds': attached}]
    if 'algoId' in items[0]:
        return items
    if items[0].get('ordType') in ('conditional', 'oco'):
        return [items[0] | {'algoClOrdId': seed}]
    if 'ordId' in items[0]:
        return items
    return [
        item | {'clOrdId': seed if len(items) == 1 else f'{seed[:30]}{i:02d}'}
        for i, item in enumerate(items, 1)
    ]


def references(items: list[Row], status: str) -> list[Row]:
    return [
        {key: item[key] for key in ('clOrdId', 'ordId', 'algoId', 'algoClOrdId') if key in item}
        | {'status': status}
        for item in items
    ]


def remaining(row: Row) -> Decimal:
    filled = number(row.get('accFillSz'))
    total = positive(row.get('sz'))
    if filled >= total or row.get('state') != ('partially_filled' if filled else 'live'):
        raise ValueError('订单不在有效挂单状态或累计成交量异常')
    return total - filled


def export_history(report: Row, directory: str | None) -> Row:
    if directory is None:
        return report
    with NamedTemporaryFile(
        mode='w', encoding='utf-8', dir=directory, prefix='vt-', suffix='.json', delete=False
    ) as file:
        json.dump(report, file)
    return {key: value for key, value in report.items() if key != 'data'} | {'file': file.name}


def net_size(raw: object, direction: str) -> Decimal:
    """The caller retains the intended long/short side even with one net position."""
    if not isinstance(raw, str) or direction not in ('long', 'short'):
        raise ValueError('Expected a signed position and direction')
    negative = raw.startswith('-')
    size = number(raw.removeprefix('-'))
    if size and negative != (direction == 'short'):
        raise ValueError('Net position conflicts with the requested direction')
    return size


def history_records(data: list[Row], identity: str, source: str, start: int, end: int) -> Row:
    """Check native identifiers where supplied. Time bounds are half-open in the report."""
    ids = [str(r[identity]) for r in data if r.get(identity) not in ('', None)]
    if len(set(ids)) != len(ids):
        raise ValueError('Duplicate native history record')
    return {
        'source': source,
        'data': data,
        'count': len(data),
        'startTime': start,
        'endTime': end + 1,
        'possiblyTruncated': False,
    }
