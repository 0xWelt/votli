import json

import pytest

from tests.fixtures.public import SYMBOLS, public
from tests.helpers import run


def test_okx_cap(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = public(monkeypatch, 'okx')
    api.login()
    sym = SYMBOLS['okx']
    api.reply(
        {
            'code': '0',
            'data': [{'instId': sym, 'maxBuy': '0', 'maxSell': '5.7', 'secret': 'PRIVATE'}],
        }
    )
    assert (
        run(
            f'account get-max-order-size --symbol {sym} --price 120 --leverage 4 --margin-mode cross',
            '',
        )
        == 0
    )
    assert api.params() == {'px': ['120'], 'leverage': ['4'], 'tdMode': ['cross'], 'instId': [sym]}
    data = capsys.readouterr().out
    assert 'PRIVATE' not in data
    res = json.loads(data)
    assert res['quantityUnit'] == 'contract'
    assert res['estimate']
    assert res['data'][0]['maxBuy'] == '0'
    assert res['data'][0]['maxSell'] == '5.7'
    assert api.calls[-1][0] == 'GET'
    assert '/account/max-size?' in api.calls[-1][1]


@pytest.mark.parametrize('limit', [False, True])
def test_bitget_cap(
    limit: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = public(monkeypatch, 'bitget')
    api.login()
    api.reply({'code': '00000', 'data': {'maxOpen': '12.34'}})
    assert (
        run(
            '--venue bitget account get-max-order-size --symbol BTCUSDT --position-side short'
            + (' --price 120' if limit else ''),
            '',
        )
        == 0
    )
    assert api.params() == {
        'symbol': ['BTCUSDT'],
        'productType': ['USDT-FUTURES'],
        'marginCoin': ['USDT'],
        'posSide': ['short'],
        'orderType': ['limit' if limit else 'market'],
    } | ({'openPrice': ['120']} if limit else {})
    res = json.loads(capsys.readouterr().out)
    assert res['quantityUnit'] == 'base'
    assert res['data'][0]['maxOpen'] == '12.34'
    assert api.calls[-1][0] == 'GET'
    assert '/account/max-open?' in api.calls[-1][1]


@pytest.mark.parametrize(
    ('venue', 'flags'),
    [
        ('gate', ''),
        ('binance', ''),
        ('bybit', ''),
        ('okx', '--position-side long'),
        ('bitget', '--margin-mode isolated'),
        ('bitget', '--position-side short --leverage 3'),
    ],
)
def test_unsupported(venue: str, flags: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, venue)
    assert (
        run(f'--venue {venue} account get-max-order-size --symbol {SYMBOLS[venue]} {flags}', '')
        == 3
    )
    assert not api.calls


@pytest.mark.parametrize(
    ('venue', 'flags'), [('okx', ''), ('bitget', ''), ('bitget', '--position-side long --price 0')]
)
def test_incomplete(venue: str, flags: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, venue)
    with pytest.raises(SystemExit) as error:
        run(f'--venue {venue} account get-max-order-size --symbol {SYMBOLS[venue]} {flags}', '')
    assert error.value.code == 2
    assert not api.calls


def test_wrong_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'okx')
    api.login()
    api.reply({'code': '0', 'data': [{'instId': 'WRONG', 'maxBuy': '0', 'maxSell': '12'}]})
    assert (
        run(f'account get-max-order-size --symbol {SYMBOLS["okx"]} --margin-mode isolated', '') == 1
    )
    assert len(api.calls) == 2
