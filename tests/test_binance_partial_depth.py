import json
import time

import pytest

from votli.core.events import Exit

from tests.fixtures.binance import product
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


INFO = {'symbols': [product()]}
CMD = 'market watch-order-book --symbol BTCUSDT'
ACK = {'id': 1, 'result': None}


def book(depth: int, update: int = 20, prior: int = 10) -> dict[str, object]:
    return {
        'stream': f'btcusdt@depth{depth}@100ms',
        'data': {
            'e': 'depthUpdate',
            'E': time.time_ns() // 1_000_000,
            's': 'BTCUSDT',
            'st': 1,
            'ps': 'BTCUSDT',
            'u': update,
            'U': prior + 1,
            'pu': prior,
            'b': [['10', '2']],
            'a': [['11', '2']],
        },
    }


@pytest.mark.parametrize('depth', [5, 10, 20])
def test_exact_depth(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], depth: int
) -> None:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    api.reply(INFO)
    ws = Script()
    ws.install(monkeypatch)
    ws.push(ACK, book(50), book(depth), book(depth), book(depth, 50, 30))
    assert (
        run('--venue binance ' + CMD, f'--limit {depth} --duration 2 --max-events 2')
        == Exit.UNKNOWN
    )
    first, gap, last, end = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert first['sequence'] == '20'
    assert gap['reason'] == 'sequence'
    assert last['sequence'] == '50'
    assert end['gaps'] == 1
    assert len(api.calls) == 1
    assert ws.opened == ['wss://fstream.binance.com/public/stream']
    assert ws.sent.get_nowait()['params'] == [f'btcusdt@depth{depth}@100ms']


def test_do_not_approximate_depth(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    ws = Script()
    ws.install(monkeypatch)
    assert run('--venue binance ' + CMD, '--limit 50') == Exit.UNSUPPORTED
    assert (
        run('--venue binance --transport ws market get-order-book --symbol BTCUSDT', '--limit 50')
        == Exit.UNSUPPORTED
    )
    assert not api.calls
    assert not ws.opened
    capsys.readouterr()
    api.reply(INFO)
    ws.push(ACK, book(10))
    assert (
        run('--venue binance --transport ws market get-order-book --symbol BTCUSDT', '--limit 10')
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result['transport'] == 'ws'
    assert result['limit'] == 10
    assert result['baseUnit'] == 'BTC'
