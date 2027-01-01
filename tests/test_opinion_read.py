"""Synthetic Opinion account fixtures. Anonymous market paths never use an API key."""

import json
from typing import TYPE_CHECKING

import pytest

from votli.core import transport

from tests.helpers import run
from tests.test_opinion import CONDITION, KEY, MARKET, PREFIX, QUOTE, TOKEN, connect, detail, ok


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


ACCOUNT = PREFIX + 'account '
TRADE = PREFIX + 'trade '
SIGNER = '0x' + 'ab' * 20
MAKER = '0x' + '34' * 20
REF = 'l0123456-1234-0012'
CHECK = TRADE + 'get-order' + KEY + ' --order-id ' + REF
COIN: Row = {
    'quoteToken': QUOTE,
    'tokenDecimals': 18,
    'availableBalance': '8.000000000000000001',
    'totalBalance': '9.000000000000000001',
    'frozenBalance': '1',
    'personal': 'private',
}
BALANCE: Row = {
    'chainId': '56',
    'walletAddress': SIGNER,
    'multiSignAddress': MAKER,
    'balances': [COIN],
    'apiKey': 'fake-key',
}
COMMON: Row = {
    'marketId': 23,
    'outcomeSide': 1,
    'outcomeSideEnum': 'Yes',
    'outcome': 'Cold',
    'quoteToken': QUOTE,
    'signature': 'private',
}
POSITION: Row = COMMON | {
    'sharesOwned': '50',
    'sharesFrozen': '5',
    'conditionId': CONDITION,
    'tokenId': TOKEN,
    'claimStatus': 1,
}
FILL: Row = COMMON | {
    'tradeNo': 'f-27',
    'status': 2,
    'statusEnum': 'Filled',
    'price': '0.2',
    'shares': '5',
    'amount': '1',
    'feeFormatted': '0.001',
    'chainId': '56',
    'side': 'BUY',
}
ORDER: Row = COMMON | {
    'orderId': REF,
    'status': 1,
    'statusEnum': 'Pending',
    'side': 1,
    'sideEnum': 'Buy',
    'tradingMethod': 2,
    'tradingMethodEnum': 'Limit',
    'postOnly': False,
    'price': '0.2',
    'orderShares': '10',
    'filledShares': '5',
    'filledAmount': '1',
    'trades': [FILL],
}


def login(monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = connect(monkeypatch)
    conn.login()
    return conn


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return login(monkeypatch)


def listing(*records: Row) -> Row:
    return ok({'list': list(records), 'total': len(records)})


def test_wallet(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(ok(BALANCE), detail(), ok({'list': [POSITION], 'total': 21}))
    assert run(ACCOUNT + 'get-balance', '') == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data['multiSignAddress'] == MAKER
    assert data['walletAddress'] == SIGNER
    assert data['balances'][0]['availableBalance'] == COIN['availableBalance']
    assert 'private' not in out
    assert 'fake-key' not in out
    assert api.params() == {'chain_id': ['56']}
    assert run(MARKET + 'get-instrument' + KEY, '') == 0
    capsys.readouterr()
    assert run(ACCOUNT + 'get-positions' + KEY + ' --page 2 --limit 20', '') == 0
    out = capsys.readouterr().out
    assert 'private' not in out
    assert json.loads(out)['data'][0]['tokenId'] == TOKEN
    assert api.params() == {'chainId': ['56'], 'marketId': ['23'], 'page': ['2'], 'limit': ['20']}
    assert [h.get('apikey') for _, _, h, _ in api.calls] == ['fake-key', None, 'fake-key']
    assert all('fake-key' not in url and not body for _, url, _, body in api.calls)


def test_orders(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    canceled = ORDER | {'orderId': '55', 'status': 3, 'statusEnum': 'Canceled'}
    api.reply(listing(ORDER), listing(ORDER, canceled), ok({'orderData': ORDER}), listing(FILL))
    assert run(TRADE + 'get-open-orders' + KEY, '') == 0
    assert api.params()['status'] == ['1']
    assert json.loads(capsys.readouterr().out)['data'][0]['filledShares'] == '5'
    assert run(TRADE + 'get-order-history', '') == 0
    assert 'status' not in api.params()
    assert json.loads(capsys.readouterr().out)['data'][1]['orderId'] == '55'
    assert run(CHECK, '') == 0
    out = capsys.readouterr().out
    assert 'private' not in out
    assert json.loads(out)['data']['trades'][0]['feeFormatted'] == '0.001'
    assert api.calls[-1][1].endswith('/order/' + REF)
    assert run(TRADE + 'get-fills', '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['tradeNo'] == 'f-27'
    assert '/openapi/trade?' in api.calls[-1][1]


@pytest.mark.parametrize(
    'diff',
    [
        {'marketId': 24},
        {'orderId': '55'},
        {'side': 2},
        {'trades': [FILL, FILL]},
        {'trades': [FILL | {'side': 'sell'}]},
        {'trades': [FILL | {'outcomeSide': 2, 'outcomeSideEnum': 'No'}]},
        {'status': False},
        {'trades': [FILL | {'marketId': 24}]},
        {'tradingMethod': 3},
        {'filledShares': 'NaN'},
        {'postOnly': 'true'},
        {'outcomeSide': 2},
    ],
)
def test_bad_order(api: Wire, diff: Row) -> None:
    api.reply(ok({'orderData': ORDER | diff}))
    assert run(CHECK, '') != 0


def test_invalid_records(api: Wire) -> None:
    assert run(TRADE + 'get-order' + KEY + ' --order-id ../bad', '') != 0
    assert not api.calls
    api.reply(
        ok(BALANCE | {'chainId': '1'}),
        ok(BALANCE | {'balances': [COIN, COIN]}),
        listing(POSITION, POSITION),
        listing(FILL | {'chainId': '1'}),
        listing(ORDER | {'status': 3, 'statusEnum': 'Canceled'}),
    )
    for cmd in [
        ACCOUNT + 'get-balance',
        ACCOUNT + 'get-balance',
        ACCOUNT + 'get-positions',
        TRADE + 'get-fills',
        TRADE + 'get-open-orders',
    ]:
        assert run(cmd, '') != 0
    assert not api.queue


def test_key_required(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = connect(monkeypatch)
    assert run(ACCOUNT + 'get-balance', '') != 0
    assert not api.calls
    api.login()
    api.reply(
        transport.Response(401, b'{"errno":1,"errmsg":"fake-key"}'),
        {'errno': 1, 'errmsg': 'fake-key'},
    )
    assert run(CHECK, '') != 0
    assert run(CHECK, '') != 0
    out = capsys.readouterr()
    assert 'fake-key' not in out.out + out.err
    assert len(api.calls) == 2
