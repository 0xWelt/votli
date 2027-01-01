"""Synthetic V3 typed signatures. All private responses stop at the request interceptor."""

import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from tests.fixtures.aster import (
    ASSET,
    CASH,
    FILL,
    ORDER,
    PERP,
    SYMBOL,
    USER,
    catalog,
    connect,
    endpoint,
    prefix,
    sign,
)
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock


POS = {
    'symbol': SYMBOL,
    'positionSide': 'SHORT',
    'positionAmt': '-1.2',
    'marginType': 'cross',
    'leverage': '8',
}


@pytest.mark.parametrize('cash', [True, False])
def test_private_order(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    api = connect(monkeypatch, cash=cash)
    api.reply(catalog(cash=cash), ORDER if cash else ORDER | {'positionSide': 'LONG'})
    selector = sign(wire)
    assert (
        run(
            prefix(cash)
            + 'trade get-order'
            + ASSET
            + selector
            + ' --client-id test:1 --nonce-window 60000',
            '',
        )
        == 0
    )
    streams = capsys.readouterr()
    assert json.loads(streams.out)['data'][0]['nativeStatus'] == 'PARTIALLY_FILLED'
    assert len(api.calls) == 2
    method, url, headers, body = api.calls[-1]
    assert method == 'GET'
    assert body == b''
    assert url.startswith(endpoint(cash) + 'order?')
    query, signature = urlsplit(url).query.split('&signature=')
    assert signature not in streams.out + streams.err
    assert signature.startswith('0x')
    assert len(signature) == 132
    assert (
        query
        == f'nonce={selector.split()[-1]}&nonceWindow=60000&origClientOrderId=test%3A1&signer={selector.split()[3]}&symbol={SYMBOL}&user={USER}'
    )
    assert set(headers) == {'Accept'}


@pytest.mark.parametrize('case', ['tampered', 'stale', 'future', 'deadline', 'invalid'])
def test_fail_closed(wire: Mock, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    api = connect(monkeypatch, cash=True)
    options = sign(
        wire,
        age={'stale': 61000000, 'future': -60000000, 'deadline': 3000000}.get(case, 0),
        wrong=case == 'tampered',
    )
    if case == 'invalid':
        wire.credentials.side_effect = ['0x' + '0' * 130]
    assert run(CASH + 'account get-balance' + options + ' --nonce-window 1000', '') == 1
    assert not api.calls


def test_private_balance_and_mode(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(
        [
            {
                'asset': 'USDT',
                'balance': '100',
                'availableBalance': '90',
                'accountAlias': 'private',
            },
            {'asset': 'BTC'},
        ],
        {'dualSidePosition': True},
        catalog(),
        [POS],
        catalog(),
        [FILL],
    )
    for cmd, route in [
        ('account get-balance', 'balance'),
        ('account get-position-mode', 'positionSide/dual'),
        ('account get-positions' + ASSET, 'positionRisk'),
        ('trade get-fills' + ASSET, 'userTrades'),
    ]:
        assert run(PERP + cmd + sign(wire), '') == 0
        streams = capsys.readouterr()
        assert 'private' not in streams.out
        assert api.calls[-1][1].startswith(endpoint(False) + route + '?')
    assert wire.credentials.call_count == 4


def test_spot_balance(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply(
        {'balances': [{'asset': 'BTC', 'free': '2', 'locked': '1'}]},
        {'code': -5050, 'msg': 'untrusted'},
    )
    assert run(CASH + 'account get-balance' + sign(wire), '') == 0
    assert api.calls[0][1].startswith(endpoint(True) + 'account?')
    assert run(CASH + 'account get-balance' + sign(wire), '') == 1
    assert 'untrusted' not in capsys.readouterr().out
    assert run(CASH + 'account get-positions' + ASSET + sign(wire), '') == 3
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    ('query', 'reply'),
    [
        ('account get-positions', [POS, POS]),
        ('trade get-fills', [FILL, FILL]),
        ('trade get-order --order-id 2', ORDER | {'positionSide': 'BOTH'}),
        ('trade get-order --client-id bad', ORDER | {'positionSide': 'BOTH'}),
        ('trade get-open-orders', [ORDER | {'positionSide': 'LONG', 'symbol': 'ETHUSDT'}]),
        ('trade get-open-orders', [ORDER | {'positionSide': 'LONG'}] * 2),
    ],
)
def test_mismatch(wire: Mock, monkeypatch: pytest.MonkeyPatch, query: str, reply: object) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), reply)
    assert run(PERP + query + ASSET + sign(wire), '') == 1
    assert len(api.calls) == 2


FEES = {
    'symbol': SYMBOL,
    'makerCommissionRate': '-0.00001',
    'takerCommissionRate': '0.000700',
    'user': USER,
}


@pytest.mark.parametrize('cash', [True, False])
def test_fee_rates(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    api = connect(monkeypatch, cash=cash)
    api.reply(catalog(cash=cash), FEES | {'referrer': 'unrelated'})
    selector = sign(wire)
    assert run(prefix(cash) + 'account get-fee-rates' + ASSET + selector, '') == 0
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert result['scope'] == 'instrument'
    assert result['positiveMeans'] == 'charge'
    assert result['instId'] == SYMBOL
    assert result['data'] == [{'maker': '-0.00001', 'taker': '0.000700'}]
    assert len(api.calls) == 2
    method, url, _, body = api.calls[-1]
    assert method == 'GET'
    assert not body
    assert url.startswith(endpoint(cash) + 'commissionRate?')
    assert api.params()['symbol'] == [SYMBOL]
    assert api.params()['user'] == [USER]
    assert api.params()['signer'] == [selector.split()[3]]
    assert all(s not in raw for s in ('unrelated', USER, api.params()['signature'][0]))
    wire.credentials.assert_called_once()


@pytest.mark.parametrize(
    'change',
    [
        {'symbol': 'ETHUSDT'},
        {'user': '0x' + '8' * 40},
        {'signer': USER},
        {'makerCommissionRate': '--1'},
        {'takerCommissionRate': None},
        {'takerCommissionRate': 1},
    ],
)
def test_invalid_schedule(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, change: dict[str, object]
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), FEES | change)
    assert run(PERP + 'account get-fee-rates' + ASSET + sign(wire), '') == 1


def test_market_before_signature(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply(catalog(cash=True))
    assert run(CASH + 'account get-fee-rates --symbol OTHERUSDT' + sign(wire), '') == 1
    wire.credentials.assert_not_called()
    assert len(api.calls) == 1


RISK = PERP + 'account get-positions' + ASSET


@pytest.mark.parametrize('automatic', ['false', 'true', True, False])
def test_position_side_risk(
    wire: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    automatic: object,
) -> None:
    api = connect(monkeypatch, cash=False)
    item = POS | {
        'user': USER,
        'notional': '-500.003',
        'maxNotionalValue': '20000000',
        'isolatedMargin': '22.900',
        'isolatedWallet': '12.3',
        'isAutoAddMargin': automatic,
        'marginType': 'isolated',
        'comment': 'private',
    }
    other = POS | {'positionAmt': '0.000', 'positionSide': 'LONG', 'leverage': '10'}
    api.reply(catalog(), [item, other])
    assert run(RISK + sign(wire), '') == 0
    assert api.calls[-1][1].startswith(endpoint(False) + 'positionRisk?')
    assert api.params()['symbol'] == [SYMBOL]
    raw = capsys.readouterr().out
    assert 'private' not in raw
    assert USER not in raw
    result = json.loads(raw)
    assert result['scope'] == 'position_side'
    assert result['notionalCurrency'] == result['marginCurrency'] == 'USDT'
    assert result['quantityUnit'] == 'base'
    short, flat = result['data']
    assert short['notional'] == '-500.003'
    assert short['maxNotionalValue'] == '20000000'
    assert short['isolatedMargin'] == '22.900'
    assert short['isolatedWallet'] == '12.3'
    assert short['isAutoAddMargin'] is (automatic is True or automatic == 'true')
    assert flat == other
    assert 'positionMode' not in result
    assert 'maxOrderSize' not in result


def test_empty_positions(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), [])
    assert run(RISK + sign(wire), '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['data'] == []
    assert {'positionMode', 'marginType', 'leverage', 'maxOrderSize'}.isdisjoint(result)


@pytest.mark.parametrize(
    'patch',
    [
        {'positionAmt': '1.2'},
        {'positionSide': 'LONG'},
        {'user': 'other'},
        {'signer': 'other'},
        {'notional': '1.2e5'},
        {'maxNotionalValue': '-1'},
        {'isAutoAddMargin': 1},
        {'isolatedMargin': []},
        {'isolatedWallet': 'invalid'},
    ],
)
def test_reject_invalid_position_risk(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, patch: dict[str, object]
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), [POS | patch])
    assert run(RISK + sign(wire), '') == 1
    assert len(api.calls) == 2
