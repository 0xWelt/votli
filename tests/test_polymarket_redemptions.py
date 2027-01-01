"""Use scoped Data API events without exporting linked wallet rows or profiles."""

import json
from typing import TYPE_CHECKING

import pytest

from tests.fixtures.polymarket import ASSET, CONDITION, OID, OTHER, PREFIX, SIGNER, connect
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire

CMD = PREFIX + 'account get-redemptions --address ' + SIGNER
SEC = 1798200000
FILTER = f' --condition {CONDITION} --start {SEC} --end {SEC}'
ITEM = {
    'type': 'REDEEM',
    'proxy_wallet': SIGNER,
    'condition_id': CONDITION,
    'size': 9,
    'usdc_size': 4.5,
    'timestamp': SEC,
    'transaction_hash': OID,
    'token_id': ASSET,
    'bio': 'private',
}
PAGING = {'offset': 0, 'limit': 100, 'has_more': False}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_activity(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {
            'data': [ITEM, ITEM | {'proxy_wallet': OTHER}, ITEM | {'token_id': '', 'usdc_size': 0}],
            'pagination': PAGING,
        }
    )
    assert run(CMD + FILTER, '') == 0
    assert len(api.calls) == 1
    assert api.calls[0][1].split('?')[0] == 'https://data-api.polymarket.com/v2/activity'
    assert api.params() == {
        'user': [SIGNER],
        'limit': ['100'],
        'type': ['REDEEM'],
        'condition': [CONDITION],
        'start': [str(SEC)],
        'end': [str(SEC)],
        'sort_direction': ['DESC'],
    }
    raw = capsys.readouterr().out
    assert OTHER not in raw
    assert 'private' not in raw
    out = json.loads(raw)
    assert out['count'] == 2
    assert out['accountCount'] == 3
    first, second = out['data']
    assert first['transactionHash'] == second['transactionHash'] == OID
    assert first['asset'] == ASSET
    assert first['usdcSize'] == '4.5'
    assert second['asset'] is None
    assert second['usdcSize'] == '0'


def test_only_other_wallet(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {
            'data': [ITEM | {'proxy_wallet': OTHER}],
            'pagination': PAGING | {'has_more': True, 'next_cursor': 'ab+/='},
        },
        {'data': [ITEM], 'pagination': PAGING | {'offset': 1}},
    )
    assert run(CMD + ' --start 1', '') == 0
    first = json.loads(capsys.readouterr().out)
    assert first['nextCursor'] == 'ab+/='
    assert first['count'] == 0
    assert run(CMD + ' --start 1 --cursor ab+/=', '') == 0
    assert api.params()['cursor'] == ['ab+/=']
    assert api.params()['start'] == ['1']
    assert 'limit' not in api.params()


@pytest.mark.parametrize(
    'changes',
    [
        {'type': 'TRADE'},
        {'timestamp': SEC - 1},
        {'timestamp': SEC + 1},
        {'timestamp': True},
        {'condition_id': OID},
        {'proxy_wallet': ''},
        {'transaction_hash': 'bad'},
        {'usdc_size': None},
        {'size': -1},
        {'token_id': 'xyz'},
    ],
)
def test_bad_row(api: Wire, changes: Row) -> None:
    api.reply({'data': [ITEM | changes], 'pagination': PAGING})
    assert run(CMD + FILTER, '') == 1


@pytest.mark.parametrize('args', [' --start 1 --end 0', ' --start 21 --end 20', ' --condition bad'])
def test_bad_filters(api: Wire, args: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(CMD + args, '')
    assert exc.value.code == 2
    assert not api.calls


def test_increasing_timestamps(api: Wire) -> None:
    records = [ITEM, ITEM | {'timestamp': SEC + 1}]
    result = {'data': records, 'pagination': PAGING | {'offset': 10, 'limit': 4}}
    api.reply(result, result)
    assert run(CMD + ' --cursor n --sort-direction ASC --limit 4', '') == 0
    assert api.params()['limit'] == ['4']
    assert api.params()['sort_direction'] == ['ASC']
    assert run(CMD + ' --cursor n --limit 4', '') == 1
