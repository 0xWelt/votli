"""One dYdX Indexer page by ticker, with signed payments and isolated subaccounts."""

import json
from typing import TYPE_CHECKING

import pytest

from tests.fixtures.dydx import ADDRESS, ASSET, DATE, META, PREFIX, SYMBOL, connect
from tests.helpers import run


if TYPE_CHECKING:
    from pathlib import Path

    from votli.core.values import Row

    from tests.rest_helpers import Wire


CMD = PREFIX + 'account get-funding-payments' + ASSET + ' --subaccount 3 --address ' + ADDRESS
ITEM = {
    'createdAt': DATE,
    'createdAtHeight': '71',
    'ticker': SYMBOL,
    'perpetualId': '8',
    'subaccountNumber': '3',
    'payment': '-0.42',
    'side': 'LONG',
    'size': '1',
    'fundingIndex': '-1.205',
    'rate': '0.00001',
    'oraclePrice': '42000',
}
PAGE = {'pageSize': 100, 'totalResults': 1, 'offset': 0, 'fundingPayments': [ITEM]}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_payment_page(api: Wire, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    api.reply(META, PAGE | {'pageSize': 1, 'totalResults': 3, 'offset': 1})
    assert (
        run(CMD + f' --limit 1 --page 2 --created-on-or-after {DATE} --export-dir {tmp_path}', '')
        == 0
    )
    assert api.calls[-1][1].split('?')[0] == 'https://indexer.dydx.trade/v4/fundingPayments'
    assert api.params() == {
        'address': [ADDRESS],
        'subaccountNumber': ['3'],
        'ticker': [SYMBOL],
        'page': ['2'],
        'limit': ['1'],
        'createdOnOrAfter': [DATE],
    }
    event = json.loads(capsys.readouterr().out)
    assert event['hasMore']
    assert event['offsetMayShift']
    assert event['indexerLagPossible']
    assert event['positivePayment'] == 'credit'
    assert event['settle'] == 'USDC'
    assert event['clobPairId'] == 0
    assert not event['includesZeroPayments']
    assert 'data' not in event
    saved = json.loads(next(tmp_path.glob('vt-*.json')).read_text())
    (row,) = saved['data']
    assert row['payment'] == '-0.42'
    assert row['rate'] == '0.00001'
    assert row['createdAtHeight'] == 71
    assert row['perpetualId'] == 8


def test_short_and_zero(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    entries = [
        ITEM | {'side': 'SHORT', 'size': '-1', 'payment': '0.42'},
        ITEM | {'payment': '0', 'createdAtHeight': '70'},
    ]
    api.reply(META, PAGE | {'fundingPayments': entries, 'totalResults': 2})
    assert run(CMD + ' --show-zero-payments', '') == 0
    assert api.params()['showZeroPayments'] == ['true']
    event = json.loads(capsys.readouterr().out)
    assert [v['payment'] for v in event['data']] == ['0.42', '0']
    assert not event['hasMore']


@pytest.mark.parametrize(
    'change',
    [
        {'subaccountNumber': '4'},
        {'subaccountId': 'other'},
        {'ticker': 'ETH-USD'},
        {'createdAtHeight': '-1'},
        {'createdAt': DATE.replace('123Z', '122999Z')},
        {'size': '-1'},
        {'size': '0'},
        {'payment': '0'},
        {'payment': 'NaN'},
        {'side': 'SHORT'},
        {'rate': False},
        {'oraclePrice': '0'},
        {'fundingIndex': None},
    ],
)
def test_invalid_payment(api: Wire, change: Row) -> None:
    api.reply(META, PAGE | {'fundingPayments': [ITEM | change]})
    assert run(CMD + ' --created-on-or-after ' + DATE, '') == 1


@pytest.mark.parametrize(
    'change',
    [
        {'offset': None},
        {'totalResults': 3},
        {'totalResults': 2, 'fundingPayments': [ITEM, ITEM]},
        {
            'totalResults': 2,
            'fundingPayments': [ITEM, ITEM | {'createdAtHeight': 70, 'perpetualId': 1}],
        },
    ],
)
def test_mismatched_page(api: Wire, change: Row) -> None:
    api.reply(META, PAGE | change)
    assert run(CMD, '') == 1


@pytest.mark.parametrize(
    'args', [' --created-on-or-after 2026-01-01', ' --page 27 --limit 1000', ' --page 0']
)
def test_invalid_filters(api: Wire, args: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(CMD + args, '')
    assert exc.value.code == 2
    assert not api.calls
