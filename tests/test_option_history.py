"""Exact option archives preserve the right, maturity and price basis."""

import json
from pathlib import Path

import pytest

from tests import test_options as o
from tests import test_order_history as orders
from tests.helpers import run
from tests.rest_helpers import Wire


@pytest.fixture
def okx(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'okx', o.HOSTS['okx'])
    api.login()
    monkeypatch.setattr('votli.cex.order_history.recent', lambda: (orders.START, orders.END))
    return api


@pytest.mark.parametrize('symbol', [o.OK, o.LINEAR, o.OK[:-1] + 'P'])
@pytest.mark.parametrize(
    ('cmd', 'entry'),
    [
        ('account get-bills', {'billId': '99', 'ccy': 'BTC'}),
        ('trade get-fill-history', {'billId': '712', 'feeCcy': 'OKB'}),
        ('account get-position-history', {'uTime': str(orders.END)}),
        (
            'trade get-order-history',
            orders.ORDER
            | {
                'posSide': 'net',
                'tdMode': 'cash',
                'pxType': 'pxVol',
                'pxVol': '0.5',
                'ordType': 'mmp',
            },
        ),
    ],
)
def test_okx_option_archive(
    okx: Wire, cmd: str, symbol: str, entry: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    okx.reply(o.ok(entry | {'instId': symbol, 'instType': 'OPTION', 'secret_field': 'omit'}))
    assert run(o.prefix('okx') + cmd + ' --symbol ' + symbol + ' --export-dir .', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert okx.params()['instId'] == [symbol]
    assert okx.params()['instType'] == ['OPTION']
    report = json.loads(Path(result['file']).read_text())
    assert report['count'] == 1
    assert report['settle'] == ('USD' if symbol == o.LINEAR else 'BTC')
    assert report['optionType'] == ('call' if symbol.endswith('C') else 'put')
    assert report['strikePrice'] == '50000'
    assert 'omit' not in str(report)
    if cmd == 'trade get-order-history':
        item = report['data'][0]
        assert item['pxType'] == 'pxVol'
        assert item['pxVol'] == '0.5'
        assert item['ordType'] == 'mmp'
    elif cmd == 'account get-position-history':
        assert report['historyKind'] == 'updates'


@pytest.mark.parametrize(
    'bad',
    [
        {'instId': o.LINEAR},
        {'instType': 'FUTURES'},
        {'instFamily': 'BTC-USD_UM'},
        {'optType': 'P'},
        {'stk': '51000'},
        {'settleCcy': 'USDT'},
    ],
)
def test_okx_scope(okx: Wire, bad: dict[str, object]) -> None:
    okx.reply(o.ok({'instId': o.OK, 'instType': 'OPTION', 'billId': '135'} | bad))
    assert (
        run(o.prefix('okx') + 'trade get-fill-history --symbol ' + o.OK + ' --export-dir .', '')
        == 1
    )
    assert not list(Path.cwd().glob('vt-*.json'))
