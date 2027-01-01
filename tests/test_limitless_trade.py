"""Limitless EOA trading, approvals, delay and expiry. Only ephemeral keys and fake calls."""

import json
from typing import TYPE_CHECKING

import pytest
from eth_account import Account
from eth_account.messages import encode_typed_data

from votli.core import transport

from tests.helpers import run
from tests.test_limitless import (
    AMM,
    DATA,
    EXCHANGE,
    EXPIRY,
    KEY,
    NO,
    PREFIX,
    SLOT,
    SYMBOL,
    TIMELINE,
    YES,
)
from tests.test_limitless_approval import connect, funds
from tests.test_limitless_read import (
    ADDR,
    OID,
    ORDER,
    PROFILE,
    TOKENS,
    TOTALS,
    found,
    login,
    verify,
)


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row

    from tests.rest_helpers import Wire

BUY = (
    PREFIX
    + 'trade place-order'
    + KEY
    + ' --quantity 10 --unit share --order-type limit --side buy --time-in-force gtc --price 0.5 --client-id c1 --self-trade-prevention cancel_taker --outcome '
    + YES
)
FOK = (
    BUY.replace('limit --side', 'market --side')
    .replace('--price 0.5 ', '')
    .replace('gtc', 'fok')
    .replace('share', 'quote')
)
CANCEL = PREFIX + 'trade cancel-order' + KEY + ' --order-id ' + OID
USER = ' --address ' + ADDR
ACK: Row = {
    'clientOrderId': 'c1',
    'matched': True,
    'settlementStatus': 'MATCHED',
    'totalsRaw': TOTALS,
}
EMPTY = dict.fromkeys(TOTALS, '0')
DELAYED = ACK | {
    'matched': False,
    'settlementStatus': 'DELAYED',
    'totalsRaw': EMPTY,
    'eligibleAt': '2032-01-01T00:03:00Z',
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def setup(
    api: Wire,
    wire: Mock,
    *,
    reply: object = None,
    execution: Row | None = None,
    wrong: bool = False,
    order_type: str = 'GTC',
    refresh: Row | None = None,
) -> str:
    login(api)
    signer = Account.create()
    api.reply(
        DATA,
        TIMELINE,
        PROFILE | {'account': signer.address},
        TOKENS,
        DATA,
        TIMELINE,
        *funds(),
        DATA if refresh is None else refresh,
        TIMELINE,
    )

    def sign(prompt: str) -> str:
        data = json.loads(
            prompt.rsplit('\n', maxsplit=1)[-1].split(' External EIP-712 signature', maxsplit=1)[0]
        )
        assert data['domain']['chainId'] == 8453
        assert data['domain']['verifyingContract'].lower() == EXCHANGE.lower()
        assert data['message']['feeRateBps'] == 0
        assert data['message']['nonce'] == 0
        assert data['message']['expiration'] == '0'
        if wrong:
            data['message']['tokenId'] = NO
        result = signer.sign_message(encode_typed_data(full_message=data))
        raw = ORDER | data['message'] | {'orderType': order_type}
        receipt = {'order': raw, 'execution': execution or ACK}
        api.reply(
            reply if reply is not None else transport.Response(201, json.dumps(receipt).encode())
        )
        return '0x' + result.signature.hex()

    wire.credentials.side_effect = sign
    return ' --address ' + signer.address


def test_preview(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BUY + USER, '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['makerAmount'] == '5000000'
    assert preview['takerAmount'] == '10000000'
    assert not api.calls
    api.reply(DATA, TIMELINE)
    assert run(FOK + USER, '--check') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['makerAmount'] == '10000000'
    assert plan['takerAmount'] == '1'
    assert plan['warning']
    assert plan['market']['expires_at'] == EXPIRY
    assert all(c[0] == 'GET' and 'lmts-api-key' not in c[2] for c in api.calls)


@pytest.mark.parametrize(
    'cmd',
    [
        BUY.replace('0.5', '0.0005'),
        BUY.replace('10 ', '0.000001 '),
        BUY.replace('gtc', 'fak') + ' --post-only',
        FOK + ' --price 0.4',
        FOK.replace('quote', 'share'),
    ],
)
def test_input(api: Wire, cmd: str) -> None:
    assert run(cmd + USER) != 0
    assert not api.calls


@pytest.mark.parametrize(
    'change',
    [
        {'state': 'PRE_OPEN', 'tradable': False},
        {'state': 'SETTLING'},
        {'slug': 'next'},
        {'endAt': '2032-01-01T00:10:00Z'},
    ],
)
def test_window(api: Wire, change: Row) -> None:
    api.reply(DATA, TIMELINE | {'batch': [SLOT | change]})
    assert run(BUY + USER, '--check') != 0
    assert len(api.calls) == 2


def test_market(api: Wire) -> None:
    api.reply(
        AMM,
        DATA | {'expired': True},
        DATA | {'status': 'LOCKED'},
        DATA | {'venue': {'exchange': EXCHANGE}},
        TIMELINE,
    )
    assert run(BUY + USER, '--check') == 3
    for _ in range(3):
        assert run(BUY + USER, '--check') != 0


@pytest.mark.parametrize(
    ('execution', 'exit_code'),
    [
        (ACK, 5),
        (DELAYED, 0),
        (ACK | {'settlementStatus': 'FAILED'}, 6),
        (ACK | {'clientOrderId': 'other'}, 6),
        (DELAYED | {'settlementStatus': 'CANCELED'}, 4),
    ],
)
def test_submit(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], execution: Row, exit_code: int
) -> None:
    user = setup(api, wire, execution=execution)
    assert run(BUY + user) == exit_code
    streams = capsys.readouterr()
    record = json.loads(streams.out)
    payload = json.loads(api.calls[-1][-1])
    assert payload['order']['signature'] not in streams.out + streams.err
    assert payload['order']['price'] == 0.5
    assert payload['marketSlug'] == SYMBOL
    assert payload['order']['makerAmount'] == 5000000
    assert payload['order']['takerAmount'] == 10000000
    assert payload['stpPolicy'] == 'cancel_taker'
    assert 0 < payload['recvWindow'] <= 10000
    assert payload['ownerId'] == 77
    assert payload['order']['tokenId'] == YES
    assert 'onBehalfOf' not in payload
    assert 'orderId' not in payload
    assert sum(c[1].endswith('/orders') for c in api.calls) == 1
    assert 'get-order' in record['lookup']
    verify(api)


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (TimeoutError(), 6),
        (transport.Response(409, b'{"message":"duplicate"}'), 6),
        (transport.Response(400, b'{"message":"invalid"}'), 4),
        (transport.Response(201, b'{}'), 6),
    ],
)
def test_uncertain(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], reply: object, code: int
) -> None:
    assert run(BUY + setup(api, wire, reply=reply)) == code
    lookup = json.loads(capsys.readouterr().out)['lookup']
    assert '--client-id=c1' in lookup
    assert sum(c[1].endswith('/orders') for c in api.calls) == 1
    api.reply(DATA, PROFILE, found(ORDER))
    assert run(lookup.removeprefix('vt '), '') == 0


def test_signature_and_rollover(api: Wire, wire: Mock) -> None:
    assert run(BUY + setup(api, wire, wrong=True)) == 1
    api.queue.clear()
    assert run(BUY + setup(api, wire, refresh=DATA | {'tokens': {'yes': NO, 'no': YES}})) == 1
    assert not any(c[1].endswith('/orders') for c in api.calls)


@pytest.mark.parametrize(
    'preflight',
    [
        [PROFILE, [{'tokenId': 'sample', 'scopes': ['account_creation']}]],
        [PROFILE | {'tradeWalletOption': 'smartWallet'}, TOKENS],
        [PROFILE | {'account': EXCHANGE}, TOKENS],
        [PROFILE, TOKENS, DATA, TIMELINE, *funds(amount=0)],
        [PROFILE, TOKENS, DATA, TIMELINE, *funds(fee=0)],
        [PROFILE, TOKENS, DATA, TIMELINE, *funds(allowance=0)],
    ],
)
def test_preflight(api: Wire, wire: Mock, preflight: list[object]) -> None:
    login(api)
    api.reply(DATA, TIMELINE, *preflight)
    assert run(BUY + USER) in (1, 3)
    wire.credentials.assert_not_called()
    assert not any(c[1].endswith('/orders') for c in api.calls)


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        ({'message': 'Delayed order canceled successfully'}, 0),
        ({'message': 'ok'}, 6),
        (TimeoutError(), 6),
    ],
)
def test_cancel(api: Wire, reply: object, code: int) -> None:
    login(api)
    api.reply(DATA, PROFILE, TOKENS, DATA, found(ORDER), reply)
    assert run(CANCEL) == code
    assert api.calls[-1][:2] == ('DELETE', 'https://api.limitless.exchange/orders/' + OID)
    assert sum(c[0] == 'DELETE' for c in api.calls) == 1


def test_cancel_wrong_market(api: Wire) -> None:
    login(api)
    api.reply(DATA, PROFILE, TOKENS, DATA, found(ORDER | {'marketId': 'other'}))
    assert run(CANCEL) == 1
    assert all(c[0] != 'DELETE' for c in api.calls)


def test_fak_sell(api: Wire, wire: Mock) -> None:
    user = setup(api, wire, order_type='FAK')
    assert run(BUY.replace('buy', 'sell').replace('gtc', 'fak') + user) == 5
    data = json.loads(api.calls[-1][-1])
    assert data['order']['makerAmount'] == 10000000
    assert data['order']['takerAmount'] == 5000000
    assert data['order']['side'] == 1
    assert data['orderType'] == 'FAK'


def test_profile_rate(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    legacy = DATA | {'venue': {'exchange': EXCHANGE}}
    api.reply(legacy, TIMELINE, legacy, TIMELINE)
    assert run(BUY + USER, '--check') != 0
    capsys.readouterr()
    assert run(BUY + USER + ' --fee-rate-bps 175', '--check') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['typedData']['message']['feeRateBps'] == 175


def test_fee_venue_switch(api: Wire, wire: Mock) -> None:
    user = setup(api, wire, refresh=DATA | {'venue': {'exchange': EXCHANGE}})
    assert run(BUY + user) == 1
    assert not any(c[1].endswith('/orders') for c in api.calls)


def test_unavailable_listing(api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    user = setup(api, wire)
    api.queue[3] = transport.Response(403, b'{}')
    assert run(BUY + user) == 5
    result = json.loads(capsys.readouterr().out)
    assert result['scopeChecked'] is False
    assert result['warning']


def test_wrong_order_type(api: Wire, wire: Mock) -> None:
    assert run(BUY + setup(api, wire, order_type='FAK')) == 6
    assert sum(c[1].endswith('/orders') for c in api.calls) == 1


def test_fok_sell(api: Wire, wire: Mock) -> None:
    cmd = FOK.replace('buy', 'sell').replace('quote', 'share').replace('quantity 10', 'quantity 5')
    assert run(cmd + setup(api, wire, order_type='FOK')) == 0
    data = json.loads(api.calls[-1][-1])
    assert data['order']['takerAmount'] == 1
    assert 'price' not in data['order']
