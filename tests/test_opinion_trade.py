"""Verify externally signed Opinion orders with disposable keys and intercepted HTTP."""

import json
from typing import TYPE_CHECKING

import pytest
from eth_account import Account
from eth_account.messages import encode_typed_data

from votli.core import transport
from votli.prediction.opinion.order import EXCHANGE, USDT

from tests.helpers import run
from tests.test_opinion import KEY, OUTCOME, RECORD, TOKEN, connect, detail, ok
from tests.test_opinion_read import (
    BALANCE,
    COIN,
    MAKER,
    ORDER,
    POSITION,
    REF,
    SIGNER,
    TRADE,
    listing,
)


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row

    from tests.rest_helpers import Wire


BUY = (
    TRADE
    + 'place-order'
    + KEY
    + OUTCOME
    + ' --side buy --order-type limit --quantity 10 --unit share --price 0.5 --maker '
    + MAKER
)
SELL = BUY.replace('side buy', 'side sell')
MARKET = (
    BUY.replace('limit', 'market').replace('--price 0.5 ', '').replace('unit share', 'unit quote')
)
USER = ' --signer ' + SIGNER
CANCEL = TRADE + 'cancel-order' + KEY + ' --order-id ' + REF
Q: Row = {'chainId': '56', 'decimal': 18, 'quoteTokenAddress': USDT, 'ctfExchangeAddress': EXCHANGE}
QUOTES = listing(Q)
SPEC = RECORD | {'quoteToken': USDT}
INFO = detail(SPEC)
ACK = ORDER | {
    'price': '0.50',
    'orderAmount': '5',
    'quoteToken': USDT,
    'filledShares': '0',
    'filledAmount': '0',
    'trades': None,
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def setup(
    api: Wire,
    wire: Mock,
    reply: object,
    *,
    sell: bool = False,
    wrong: bool = False,
    refresh: Row = INFO,
    account: Row | None = None,
) -> str:
    api.login()
    signer = Account.create()
    balance = BALANCE | {
        'walletAddress': signer.address,
        'balances': [COIN | {'quoteToken': USDT, 'availableBalance': '100', 'totalBalance': '101'}],
    }
    api.reply(INFO, QUOTES, INFO, QUOTES, ok(account or balance))
    if sell:
        api.reply(listing(POSITION | {'quoteToken': USDT}))
    api.reply(refresh, QUOTES, reply)

    def sign(prompt: str) -> str:
        data = json.loads(
            prompt.rsplit('\n', maxsplit=1)[-1].split(' External EIP-712 signature', maxsplit=1)[0]
        )
        assert data['domain']['name'] == 'OPINION CTF Exchange'
        assert data['domain']['chainId'] == 56
        assert data['domain']['verifyingContract'].lower() == EXCHANGE
        assert data['message']['maker'].lower() == MAKER
        assert data['message']['signatureType'] == '2'
        assert data['message']['side'] == ('1' if sell else '0')
        assert data['message']['tokenId'] == TOKEN
        if wrong:
            data['message']['maker'] = signer.address
        return '0x' + signer.sign_message(encode_typed_data(full_message=data)).signature.hex()

    wire.credentials.side_effect = sign
    return ' --signer ' + signer.address


@pytest.mark.parametrize(
    ('cmd', 'maker', 'taker'),
    [
        (BUY, '5', '10'),
        (SELL, '10', '5'),
        (BUY.replace('10 --unit share', '5 --unit quote'), '5', '10'),
        (SELL.replace('10 --unit share', '5 --unit quote'), '10', '5'),
        (MARKET, '10', '0'),
        (MARKET.replace('side buy', 'side sell').replace('unit quote', 'unit share'), '10', '0'),
    ],
)
def test_amounts(
    api: Wire, capsys: pytest.CaptureFixture[str], cmd: str, maker: str, taker: str
) -> None:
    assert run(cmd + USER, '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['makerAmount'] == str(int(maker) * 10**18)
    assert preview['takerAmount'] == str(int(taker) * 10**18)
    assert 'typedData' not in preview
    assert preview['approvalChecked'] is False
    assert not api.calls
    if taker == '0':
        assert preview['priceBound'] is None
        assert 'warning' in preview
    api.reply(INFO, QUOTES)
    assert run(cmd + USER, '--check') == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked['typedData']['message']['makerAmount'] == preview['makerAmount']
    assert all('apikey' not in headers for _, _, headers, _ in api.calls)


@pytest.mark.parametrize(
    'cmd',
    [
        BUY.replace('0.5 ', '0.50001 '),
        BUY.replace('0.5 ', '0.999 '),
        BUY.replace('0.5 ', '0.2 '),
        BUY.replace('10 ', '10.000000000000000001 '),
        BUY.replace('0.5 ', '0.3 ').replace('share', 'quote'),
        MARKET + ' --price 0.4',
        MARKET + ' --post-only',
        MARKET.replace('quote', 'share'),
        MARKET.replace('side buy', 'side sell'),
    ],
)
def test_invalid(api: Wire, cmd: str) -> None:
    assert run(cmd + USER) != 0
    assert not api.calls


@pytest.mark.parametrize(
    'change',
    [
        {'status': 4, 'statusEnum': 'Resolved'},
        {'cutoffAt': 1000},
        {'chainId': '10'},
        {'resolution': {'phase': 'disputed'}},
        {'yesTokenId': '29'},
    ],
)
def test_market(api: Wire, change: Row) -> None:
    api.reply(detail(SPEC | change))
    assert run(BUY + USER, '--check') != 0
    assert len(api.calls) == 1


def test_domain(api: Wire) -> None:
    api.reply(INFO, listing(Q | {'ctfExchangeAddress': SIGNER}), INFO, listing(Q | {'decimal': 6}))
    assert run(BUY + USER, '--check') != 0
    assert run(BUY + USER, '--check') != 0
    assert run(BUY + ' --signer ' + MAKER, '--check') == 3
    assert len(api.calls) == 4


@pytest.mark.parametrize(
    ('cmd', 'diff', 'expected'),
    [
        (BUY, {}, 0),
        (SELL, {'side': 2, 'sideEnum': 'Sell'}, 0),
        (BUY + ' --post-only', {'postOnly': True}, 0),
        (
            MARKET,
            {'tradingMethod': 1, 'tradingMethodEnum': 'Market', 'price': '0', 'orderAmount': '10'},
            0,
        ),
        (BUY, {'filledShares': '4', 'filledAmount': '2'}, 5),
        (BUY, {'status': 3, 'statusEnum': 'Canceled'}, 4),
        (BUY, {'filledShares': '11', 'filledAmount': '5.50'}, 6),
        (BUY, {'filledShares': '5', 'filledAmount': '4'}, 6),
        (BUY, {'marketId': 24}, 6),
        (BUY, {'tokenId': '42'}, 6),
        (BUY, {'outcomeSide': 2, 'outcomeSideEnum': 'No'}, 6),
        (BUY, {'orderShares': '1'}, 6),
        (BUY, {'orderAmount': '6'}, 6),
        (BUY, {'side': 2, 'sideEnum': 'Sell'}, 6),
        (BUY + ' --post-only', {}, 6),
    ],
)
def test_dispatch(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], cmd: str, diff: Row, expected: int
) -> None:
    user = setup(api, wire, ok({'orderData': ACK | diff}), sell=cmd == SELL)
    assert run(cmd + user) == expected
    method, url, headers, _ = api.calls[-1]
    assert method == 'POST'
    assert url == 'https://openapi.opinion.trade/openapi/order'
    assert headers['apikey'] == 'fake-key'
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    body = api.body()
    assert body['sign'] == body['signature']
    assert body['makerAmount'] == str((10 if cmd in (SELL, MARKET) else 5) * 10**18)
    assert body['tokenId'] == TOKEN
    assert body['topicId'] == 23
    assert body['postOnly'] == (' --post-only' in cmd)
    assert body['tradingMethod'] == (1 if cmd == MARKET else 2)
    result = capsys.readouterr()
    assert 'fake-key' not in result.out + result.err
    assert str(body['sign']) not in result.out + result.err
    data = json.loads(result.out)
    if expected == 0:
        assert REF in data['lookup']
        assert data['orderId'] == REF


@pytest.mark.parametrize('bad', ['wallet', 'signature', 'market'])
def test_stop(api: Wire, wire: Mock, bad: str) -> None:
    user = setup(
        api,
        wire,
        {},
        wrong=bad == 'signature',
        account=BALANCE if bad == 'wallet' else None,
        refresh=detail(SPEC | {'conditionId': '38' * 32}) if bad == 'market' else INFO,
    )
    assert run(BUY + user) == 1
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(
    ('response', 'expected'),
    [
        (OSError(), 6),
        (transport.Response(503, b'{}'), 6),
        (ok({}), 6),
        ({'errno': 10610}, 4),
    ],
)
def test_indeterminate(
    api: Wire, wire: Mock, response: object, expected: int, capsys: pytest.CaptureFixture[str]
) -> None:
    user = setup(api, wire, response)
    assert run(BUY + user) == expected
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    assert 'get-order-history --symbol 23' in json.loads(capsys.readouterr().out)['lookup']


@pytest.mark.parametrize(
    ('response', 'expected'),
    [
        (ok({'result': True}), 0),
        (ok({'result': 'true'}), 6),
        (ok({'result': True, 'orderId': '44'}), 6),
        (OSError(), 6),
    ],
)
def test_cancel(api: Wire, response: object, expected: int) -> None:
    api.login()
    api.reply(INFO, ok({'orderData': ORDER}), response)
    assert run(CANCEL) == expected
    assert api.calls[-1][1].endswith('/order/cancel')
    assert api.body() == {'orderId': REF}
    assert len(api.calls) == 3


def test_no_cancel(api: Wire) -> None:
    api.login()
    api.reply(INFO, ok({'orderData': ORDER | {'status': 2, 'statusEnum': 'Finished'}}))
    assert run(CANCEL) == 1
    assert len(api.calls) == 2


@pytest.mark.parametrize('cmd', [BUY, SELL])
def test_no_sign_when_frozen(api: Wire, wire: Mock, cmd: str) -> None:
    api.login()
    coin = COIN | {'quoteToken': USDT, 'availableBalance': '4.99'}
    api.reply(INFO, QUOTES, INFO, QUOTES, ok(BALANCE | {'balances': [coin]}))
    if cmd == SELL:
        api.reply(listing(POSITION | {'sharesFrozen': '41', 'quoteToken': USDT}))
    assert run(cmd + USER) == 1
    assert all(c[0] == 'GET' for c in api.calls)
    wire.credentials.assert_not_called()
    assert not api.queue
