"""Export validated history and reject duplicate native records."""

import json
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING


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
