"""HyperCore account ledger windows use synthetic addresses only."""

import json
from typing import TYPE_CHECKING

import pytest

from tests.fixtures.hyperliquid import ARG, CASH, META, PERP, USER
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row

START = 1777777777777
END = START + 1000
WINDOW = ARG + f' --start-time {START} --end-time {END}'
PAY = 'account get-funding-payments --symbol BTC'
CMD = PERP + PAY + WINDOW
DELTA = {
    'type': 'funding',
    'coin': 'BTC',
    'fundingRate': '0.0000417',
    'szi': '49.1477',
    'usdc': ' -3.625312',
    'nSamples': None,
}
ITEM = {'time': START, 'hash': '0x' + 'a' * 64, 'delta': DELTA}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def test_payments(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        META,
        [
            ITEM,
            ITEM | {'delta': DELTA | {'coin': 'xyz:BTC'}},
            ITEM | {'time': END - 1, 'delta': DELTA | {'szi': '-1', 'usdc': '0', 'nSamples': 3}},
        ],
    )
    assert run(CMD, '') == 0
    assert api.body() == {
        'type': 'userFunding',
        'user': USER,
        'startTime': START,
        'endTime': END - 1,
    }
    out = json.loads(capsys.readouterr().out)
    assert out['accountCount'] == 3
    assert out['count'] == 2
    assert out['settle'] == 'USDC'
    assert out['instId'] == 'BTC'
    assert not out['possiblyTruncated']
    assert out['nextStartTime'] is None
    first, last = out['data']
    assert first['payment'] == '-3.625312'
    assert first['rate'] == '0.0000417'
    assert first['nSamples'] is None
    assert last['size'] == '-1'
    assert last['payment'] == '0'
    assert last['nSamples'] == 3


@pytest.mark.parametrize('advance', [True, False])
def test_unmatched_page(api: Wire, capsys: pytest.CaptureFixture[str], *, advance: bool) -> None:
    api.reply(
        META,
        [
            ITEM
            | {
                'delta': DELTA | {'coin': 'ETH'},
                'time': START + (n if advance else 0),
                'hash': f'0x{n:064x}',
            }
            for n in range(500)
        ],
    )
    assert run(CMD, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 0
    assert result['possiblyTruncated']
    assert result['nextStartTime'] == (START + 499 if advance else None)
    assert result['narrowWindow'] is not advance


@pytest.mark.parametrize(
    'bad',
    [
        {},
        {'hash': '0x1'},
        {'user': 'other'},
        {'time': END},
        {'time': START - 1},
        *(
            {'delta': DELTA | v}
            for v in (
                {'type': 'deposit'},
                {'szi': '--1'},
                {'usdc': 'nan'},
                {'nSamples': False},
                {'fundingRate': ''},
                {'asset': 1},
            )
        ),
    ],
)
def test_invalid_payment(api: Wire, bad: Row) -> None:
    api.reply(META, [ITEM | bad] if bad else [ITEM, ITEM])
    assert run(CMD, '') == 1


def test_scope(api: Wire) -> None:
    assert run(CASH + PAY + WINDOW, '') == 3
    with pytest.raises(SystemExit):
        run(CMD.replace(str(END), str(START)), '')
    assert not api.calls
