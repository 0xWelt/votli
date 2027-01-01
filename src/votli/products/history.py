"""Export validated history and reject duplicate native records."""

import json
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from votli.core.values import epoch_ms


if TYPE_CHECKING:
    from votli.core.values import Row


def export_history(report: Row, directory: str | None) -> Row:
    if directory is None:
        return report
    with NamedTemporaryFile(
        mode='w', encoding='utf-8', dir=directory, prefix='vt-', suffix='.json', delete=False
    ) as file:
        json.dump(report, file)
    return {key: value for key, value in report.items() if key != 'data'} | {'file': file.name}


def unique_records(data: list[Row], identity: str, source: str) -> Row:
    ids = [str(r[identity]) for r in data if r.get(identity) not in ('', None)]
    if len(set(ids)) != len(ids):
        raise ValueError('Duplicate native history record')
    return {
        'source': source,
        'data': data,
        'count': len(data),
        'possiblyTruncated': False,
    }


def history_records(data: list[Row], identity: str, source: str, start: int, end: int) -> Row:
    """Map inclusive endpoint times to an exclusive report boundary."""
    return unique_records(data, identity, source) | {'startTime': start, 'endTime': end + 1}


def fill_window(
    data: list[Row], identity: str, source: str, window: tuple[int, int], stamp: str
) -> Row:
    start, end = window
    if any(
        i.get(identity) in ('', None) or not start <= epoch_ms(i.get(stamp)) < end for i in data
    ):
        raise ValueError('Expected identified fills in the requested window')
    return unique_records(data, identity, source) | {
        'kind': 'fills',
        'startMs': start,
        'endMs': end,
        'windowField': stamp,
    }
