import json
from pathlib import Path

import pytest

from tests import test_bitget, test_bybit
from tests.helpers import ID, run
from tests.public import HOSTS, SYMBOLS
from tests.rest_helpers import Wire


START = 1700000000123
END = 1700000001123
WINDOW = f' --start-time {START} --end-time {END}'
COMMAND = 'account get-position-history --symbol '


@pytest.mark.parametrize(
    ('venue', 'kind', 'reply'),
    [
        (
            'okx',
            'updates',
            {
                'code': '0',
                'data': [{'instId': ID, 'uTime': str(t)} for t in [START + 1, START, START - 1]],
            },
        ),
        (
            'bybit',
            'closed_pnl',
            test_bybit.page(
                {'symbol': 'BTCUSDT', 'updatedTime': str(START)},
                {'symbol': 'BTCUSDT', 'updatedTime': str(START + 1)},
            ),
        ),
        (
            'bitget',
            'position_history',
            test_bitget.reply(
                {'list': [{'symbol': 'BTCUSDT', 'utime': str(t)} for t in [START, START + 1]]}
            ),
        ),
        (
            'gate',
            'position_close',
            [{'contract': 'ETH_USDT', 'time': t / 1000} for t in [START - 1, START, END - 1, END]],
        ),
    ],
)
def test_window(
    venue: str,
    kind: str,
    reply: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    api.login()
    api.reply(reply)
    assert run(f'--venue {venue} ' + COMMAND + SYMBOLS[venue] + WINDOW + ' --export-dir .', '') == 0
    result = json.loads(capsys.readouterr().out)
    data = json.loads(Path(result['file']).read_text())
    assert result['count'] == len(data['data']) == 2
    assert result['historyKind'] == data['historyKind'] == kind
    assert 'windowDays' not in data
    assert (result['startTime'], result['endTime']) == (START, END)
    if venue == 'okx':
        assert api.params()['after'] == [str(END)]
    elif venue == 'gate':
        assert api.params()['from'] == ['1700000000']
        assert api.params()['to'] == ['1700000002']
    else:
        assert api.params()['startTime'] == [str(START)]
        assert api.params()['endTime'] == [str(END - 1)]


@pytest.mark.parametrize(
    'suffix',
    [
        '--start-time 123',
        '--end-time 1700000000000',
        '--start-time 1700000000000 --end-time 1700000000000',
        '--start-time 1700000000000 --end-time 1701000000000',
    ],
)
def test_reject_window(suffix: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'bybit', HOSTS['bybit'])
    with pytest.raises(SystemExit) as exc:
        run('--venue bybit ' + COMMAND + 'BTCUSDT ' + suffix, '')
    assert exc.value.code == 2
    assert not api.calls


def test_no_synthetic_cycles(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    assert run('--venue binance ' + COMMAND + 'BTCUSDT' + WINDOW, '') == 3
    assert json.loads(capsys.readouterr().out)['error']['capability'] == 'get_position_history'
    assert not api.calls
