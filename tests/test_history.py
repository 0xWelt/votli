import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from votli.exchanges.okx import client as okx

from tests.helpers import FAKES, ID, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


@pytest.mark.parametrize(
    ('kind', 'path', 'key'),
    [
        ('trade get-fill-history', okx.FILL_HISTORY, 'billId'),
        ('account get-bills', okx.BILLS, 'billId'),
        ('account get-position-history', okx.CYCLES, 'uTime'),
    ],
)
def test_archive(
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    path: str,
    key: str,
) -> None:
    rows = [
        {'instId': ID, key: str(i), 'uid': FAKES[0], 'debug': FAKES[1], 'ts': '1'}
        for i in range(101, 0, -1)
    ]
    wire.http.getresponse.side_effect = [reply(*rows[:100]), reply(rows[-1])]
    assert run(f'{kind} --symbol ANTUSDT --export-dir .', '') == 0
    result = json.loads(capsys.readouterr().out)
    output = Path(result['file'])
    assert output.stat().st_mode & 0o777 == 0o600
    content = output.read_text()
    assert all(secret not in content for secret in FAKES)
    assert result['count'] == len(json.loads(content)['data']) == 101
    assert [call.args for call in wire.http.request.call_args_list] == [
        ('GET', f'{path}?instId={ID}&instType=SWAP&limit=100{suffix}')
        for suffix in ('', '&after=2')
    ]


@pytest.mark.parametrize(
    'row', [{'instId': ID}, {'instId': ID, 'billId': '1'}, {'instId': 'OTHER', 'billId': '2'}]
)
def test_archive_rejects_bad_row(wire: Mock, row: dict[str, str]) -> None:
    wire.http.getresponse.return_value = reply({'instId': ID, 'billId': '1'}, row)
    assert run('trade get-fill-history --symbol ANTUSDT', '') == 1


def test_archive_rejects_submit(wire: Mock) -> None:
    with pytest.raises(SystemExit):
        run('trade get-fill-history --symbol ANTUSDT')
    wire.connect.assert_not_called()


def test_empty_archive(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    wire.http.getresponse.return_value = reply()
    assert run('trade get-fill-history --symbol ANTUSDT', '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == []
