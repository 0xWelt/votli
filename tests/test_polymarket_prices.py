"""Polymarket series preserve per-point resolution, including terminal settlements."""

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli import create_exchange

from tests.fixtures.polymarket import (
    ASSET,
    CONDITION,
    KEY,
    LEGACY,
    MARKET,
    OUTCOME,
    RECORD,
    connect,
)
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire

CMD = MARKET + 'get-price-history' + KEY + OUTCOME
POINT: Row = {'price': 0.1, 'timestamp': 1700000000, 'resolution_seconds': 300}
END: Row = {'price': 0, 'timestamp': 1700000015, 'resolution_seconds': 0}
RANGE = ' --start-at 1700000000 --end-at 1700000015'
PAGE: Row = {'offset': 0, 'has_more': False, 'limit': 10000, 'next_cursor': None}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_exact_range_and_cursor(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        RECORD,
        {
            'data': [POINT | {'note': 'omit'}],
            'pagination': PAGE | {'has_more': True, 'next_cursor': 'a+/=', 'limit': 1},
        },
        RECORD,
        {'data': [END | {'timestamp': 1700000014}], 'pagination': PAGE | {'offset': 1, 'limit': 1}},
    )
    cmd = CMD + RANGE + ' --bucket-seconds 300'
    assert run(cmd + ' --limit 1', '') == 0
    first = json.loads(capsys.readouterr().out)
    assert first['history'] == [{'t': 1700000000, 'p': '0.1', 'resolutionSeconds': 300}]
    assert (first['conditionId'], first['outcome'], first['label']) == (CONDITION, ASSET, 'Up')
    assert urlsplit(api.calls[1][1]).path == '/v2/prices-history'
    expected = {
        'token_id': [ASSET],
        'start': ['1700000000'],
        'end': ['1700000015'],
        'bucket_seconds': ['300'],
    }
    assert api.params(1) == expected | {'limit': ['1']}
    assert run(cmd + ' --cursor ' + first['nextCursor'], '') == 0
    second = json.loads(capsys.readouterr().out)
    assert second['nextCursor'] is None
    assert second['history'][0]['resolutionSeconds'] == 0
    assert api.params() == expected | {'cursor': ['a+/=']}


def test_resolved_endpoint(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        RECORD | {'resolutionStatus': 'resolved', 'closed': True},
        {'data': [POINT, END], 'pagination': PAGE},
    )
    assert run(CMD + RANGE, '') == 0
    assert json.loads(capsys.readouterr().out)['history'][-1] == {
        't': 1700000015,
        'p': '0',
        'resolutionSeconds': 0,
    }


def test_v1_as_of(api: Wire) -> None:
    api.reply(RECORD | {'version': 'v1'}, {'data': [POINT], 'pagination': PAGE})

    async def read() -> None:
        async with create_exchange('polymarket', product='prediction') as ex:
            report = await ex.market.get_price_history(
                symbol='27', outcome=LEGACY, as_of=1700000001
            )
            assert report.final['timestampUnit'] == 's'
            assert report.final['history'] == [
                {'t': 1700000000, 'p': '0.1', 'resolutionSeconds': 300}
            ]

    asyncio.run(read())
    assert api.params() == {'token_id': [LEGACY], 'as_of': ['1700000001']}


def test_interval(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(RECORD, {'data': [], 'pagination': PAGE})
    assert run(CMD + ' --interval 1m', '') == 0
    assert json.loads(capsys.readouterr().out)['history'] == []
    assert api.params() == {'interval': ['1m'], 'token_id': [ASSET]}


def test_wrong_protocol(api: Wire) -> None:
    api.reply(RECORD)
    assert run(CMD.replace(ASSET, LEGACY) + ' --interval max', '') == 1
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    'args',
    [
        '',
        ' --as-of 42 --interval 1d',
        ' --end-at 123',
        ' --as-of 12 --bucket-seconds 60',
        ' --as-of 20 --cursor test',
        ' --interval max --bucket-seconds 60',
        ' --interval 1w --bucket-seconds 100',
        ' --start-at 1700000000000',
        ' --start-at 1 --end-at 2000000',
        ' --interval 1d --limit 10001',
        ' --interval 1d --cursor test --limit 10',
    ],
)
def test_bad_query(api: Wire, args: str) -> None:
    with pytest.raises(SystemExit):
        run(CMD + args, '')
    assert not api.calls


@pytest.mark.parametrize(
    'entries',
    [
        [POINT, POINT],
        [END],
        [POINT | {'timestamp': 1699999999}],
        [POINT | {'price': True}],
        [POINT | {'price': 1.001}],
        [POINT | {'resolution_seconds': -1}],
        [POINT | {'price': '1.0'}],
    ],
)
def test_bad_result(api: Wire, entries: object) -> None:
    api.reply(RECORD, {'data': entries, 'pagination': PAGE})
    assert run(CMD + RANGE, '') == 1


def test_stale_cursor(api: Wire) -> None:
    api.reply(
        RECORD,
        {
            'data': [POINT],
            'pagination': PAGE | {'offset': 100, 'has_more': True, 'next_cursor': 'dup'},
        },
    )
    assert run(CMD + RANGE + ' --cursor dup', '') == 1
