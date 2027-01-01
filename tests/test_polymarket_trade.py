"""Single-dispatch protocol tests with ephemeral test signers and no blockchain calls."""

import asyncio
import base64
import hmac
import json
import time
from typing import TYPE_CHECKING

import pytest
from eth_account import Account
from eth_account.messages import encode_typed_data

from votli import create_exchange
from votli.core import transport
from votli.exchanges.polymarket import order

from tests.fixtures.polymarket import (
    ASSET,
    BOOK,
    KEY,
    LEGACY,
    LIVE,
    OID,
    OTHER,
    OUTCOME,
    PREFIX,
    RECORD,
    SCOPE,
    SIGNER,
    connect,
    login,
)
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row

    from tests.rest_helpers import Wire


LIMIT = (
    PREFIX
    + 'trade place-order'
    + OUTCOME
    + ' --order-type limit --side buy --price 0.52 --quantity 10 --unit share --time-in-force gtc'
)
NOW = LIMIT.replace('limit', 'market').replace('share', 'quote').replace('gtc', 'fak')
EOA = SCOPE + ' --signature-type 0'
CANCEL = PREFIX + 'trade cancel-order' + SCOPE + ' --order-id ' + OID
ALLOW = {'balance': '10000000', 'allowances': {order.V2: '10000000'}}
GEO = {'blocked': False}
PERM = {'closed_only': False}
OK = {'success': True, 'status': 'matched', 'tradeIDs': ['tx1'], 'errorMsg': ''}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


@pytest.mark.parametrize(
    ('cmd', 'maker', 'taker'),
    [
        (LIMIT, '5200000', '10000000'),
        (NOW, '10000000', '19230700'),
        (
            NOW.replace('buy', 'sell').replace('quote', 'share').replace('fak', 'fok'),
            '10000000',
            '5200000',
        ),
    ],
)
def test_preview(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], cmd: str, maker: str, taker: str
) -> None:
    assert run(cmd + EOA, '') == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'preview'
    assert not api.calls
    api.reply(RECORD, BOOK)
    assert run(cmd + EOA, '--check') == 0
    plan = json.loads(capsys.readouterr().out)
    typed = plan['typedData']
    assert typed['message']['makerAmount'] == maker
    assert typed['message']['takerAmount'] == taker
    assert typed['message']['tokenId'] == ASSET
    assert typed['domain'] == {
        'name': 'Polymarket CTF Exchange',
        'version': '3',
        'chainId': 137,
        'verifyingContract': order.V2,
    }
    assert plan['orderId'] == order.digest(typed)
    assert plan['orderId'] in plan['lookup']
    wire.credentials.assert_not_called()
    assert len(api.calls) == 2


@pytest.mark.parametrize('negative', [True, False])
def test_ctf(api: Wire, capsys: pytest.CaptureFixture[str], *, negative: bool) -> None:
    expiry = int(time.time()) + 300
    book = BOOK | {'asset_id': LEGACY, 'neg_risk': negative}
    book.pop('version')
    api.reply(RECORD | {'version': 'v1', 'negRisk': negative}, book)
    cmd = (
        LIMIT.replace(ASSET, LEGACY).replace('gtc', 'gtd')
        + f' --expiration {expiry} --post-only'
        + EOA
    )
    assert run(cmd, '--check') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['effectiveExpiry'] == expiry - 60
    domain = plan['typedData']['domain']
    assert domain['version'] == '2'
    assert domain['verifyingContract'] == (order.NEG if negative else order.CTF)


@pytest.mark.parametrize(
    'cmd',
    [
        NOW.replace('quote', 'share'),
        NOW + ' --post-only',
        LIMIT.replace('gtc', 'fak'),
        LIMIT.replace('10', '10.001'),
        LIMIT.replace('gtc', 'gtd'),
        LIMIT + ' --expiration 123',
        LIMIT.replace('0.52', '1'),
        LIMIT.replace('--unit share', '--unit quote'),
    ],
)
def test_invalid(api: Wire, cmd: str) -> None:
    assert run(cmd + EOA) != 0
    assert not api.calls


@pytest.mark.parametrize(
    ('cmd', 'record', 'book'),
    [
        (LIMIT, RECORD | {'closed': True}, BOOK),
        (LIMIT, RECORD, BOOK | {'version': 'v1'}),
        (LIMIT, RECORD, BOOK | {'tick_size': '0.1'}),
        (LIMIT, RECORD, BOOK | {'min_order_size': '11'}),
        (NOW.replace('0.52', '0.7').replace('10', '3.60'), RECORD, BOOK | {'tick_size': '0.1'}),
    ],
)
def test_inconsistent(api: Wire, cmd: str, record: Row, book: Row) -> None:
    api.reply(record, book)
    assert run(cmd + EOA, '--check') != 0


def signer(api: Wire, wire: Mock, kind: int, *, wrong: bool = False) -> str:
    account = Account.create()
    maker = account.address if not kind else OTHER

    def sign(prompt: str) -> str:
        data = json.loads(
            prompt.rsplit('\n', maxsplit=1)[-1].split(' External EIP-712 signature', maxsplit=1)[0]
        )
        assert data['domain']['chainId'] == 137
        msg = data['message']
        if kind == 3:
            assert data['primaryType'] == 'TypedDataSign'
            assert msg['verifyingContract'] == maker
            assert msg['contents']['signer'] == maker
            inner = data | {
                'primaryType': 'Order',
                'message': msg['contents'],
                'types': {k: v for k, v in data['types'].items() if k != 'TypedDataSign'},
            }
        else:
            assert data['primaryType'] == 'Order'
            assert msg['signer'] == account.address
            inner = data
        if not api.queue:
            api.reply(OK | {'orderID': order.digest(inner)})
        if wrong:
            data['domain']['chainId'] = 1
        return account.sign_message(encode_typed_data(full_message=data)).signature.hex()

    wire.credentials.side_effect = sign
    return KEY + f' --maker {maker} --signer {account.address} --signature-type {kind}'


@pytest.mark.parametrize('kind', [0, 1, 2, 3])
def test_signature(api: Wire, wire: Mock, kind: int, capsys: pytest.CaptureFixture[str]) -> None:
    login(api)
    api.reply(RECORD, BOOK, GEO, PERM, ALLOW)
    assert run(LIMIT + signer(api, wire, kind)) == 0
    streams = capsys.readouterr()
    data = json.loads(streams.out)
    assert data['status'] == 'accepted'
    assert data['state'] == 'matched'
    assert data['tradeIds'] == ['tx1']
    assert data['orderId'] == data['events'][0]['orderId']
    assert data['lookup'].endswith(data['orderId'])
    method, url, headers, body = api.calls[-1]
    assert method == 'POST'
    assert url == 'https://clob.polymarket.com/order'
    assert all('POLY_API_KEY' not in c[2] for c in api.calls[:3])
    raw = json.loads(body)
    signed = (headers['POLY_TIMESTAMP'] + 'POST/order').encode() + body
    assert (
        headers['POLY_SIGNATURE']
        == base64.urlsafe_b64encode(hmac.digest(b'fake-secret', signed, 'sha256')).decode()
    )
    assert raw['orderType'] == 'GTC'
    assert raw['owner'] == 'fake-key'
    payload = raw['order']
    assert payload['side'] == 'BUY'
    assert payload['signatureType'] == kind
    assert payload['signature'] not in streams.out + streams.err
    assert 'fake-key' not in streams.out + streams.err
    assert (len(payload['signature']) > 132) == (kind == 3)
    assert sum(v[0] == 'POST' for v in api.calls) == 1
    api.reply(RECORD, LIVE | {'id': data['orderId'], 'maker_address': payload['maker']})
    assert run(data['lookup'].removeprefix('vt '), '') == 0


def test_sell(api: Wire, wire: Mock) -> None:
    login(api)
    api.reply(
        RECORD, BOOK, GEO, {'closed_only': True}, RECORD, ALLOW | {'allowances': {order.V2: '1'}}
    )
    assert run(LIMIT.replace('buy', 'sell') + signer(api, wire, 0)) == 0
    assert api.params(-2)['asset_type'] == ['CONDITIONAL-V2']
    assert json.loads(api.calls[-1][3])['order']['makerAmount'] == '10000000'


@pytest.mark.parametrize(
    'preflight',
    [
        [{'blocked': True}],
        [{}],
        [GEO, {'closed_only': True}],
        [GEO, PERM, ALLOW | {'allowances': {}}],
        [GEO, PERM, ALLOW | {'balance': '5199999'}],
        [GEO, PERM, ALLOW | {'allowances': {order.V2: '5199999'}}],
    ],
)
def test_block(api: Wire, wire: Mock, preflight: list[Row]) -> None:
    login(api)
    api.reply(RECORD, BOOK, *preflight)
    assert run(LIMIT + EOA) == 1
    wire.credentials.assert_not_called()
    assert all(v[0] == 'GET' for v in api.calls)


def test_wrong_signature(api: Wire, wire: Mock) -> None:
    login(api)
    api.reply(RECORD, BOOK, GEO, PERM, ALLOW)
    assert run(LIMIT + signer(api, wire, 0, wrong=True)) == 1
    assert all(v[0] == 'GET' for v in api.calls)


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (OSError(), 6),
        (OK | {'orderID': OID}, 6),
        (transport.Response(400, b'{"error":"duplicate"}'), 6),
        (transport.Response(400, b'{"error":"invalid price"}'), 4),
        ({'success': False, 'errorMsg': 'invalid'}, 4),
    ],
)
def test_write_once(
    api: Wire, wire: Mock, reply: object, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    login(api)
    api.reply(RECORD, BOOK, GEO, PERM, ALLOW, reply)
    assert run(LIMIT + signer(api, wire, 0)) == code
    assert json.loads(capsys.readouterr().out)['lookup'].startswith('vt --venue polymarket ')
    assert sum(v[0] == 'POST' for v in api.calls) == 1


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        ({'canceled': [OID], 'not_canceled': {}}, 0),
        ({'canceled': [], 'not_canceled': {OID: 'not open'}}, 4),
        ({'canceled': [OID], 'not_canceled': {OID: 'error'}}, 6),
        (OSError(), 6),
    ],
)
def test_cancel(api: Wire, reply: object, code: int) -> None:
    login(api)
    assert run(CANCEL, '') == 0
    assert not api.calls
    api.reply(RECORD, LIVE, reply)
    assert run(CANCEL) == code
    assert [v[0] for v in api.calls] == ['GET', 'GET', 'DELETE']
    assert api.body() == {'orderID': OID}


def test_cancel_scope(api: Wire) -> None:
    login(api)
    api.reply(RECORD, LIVE | {'maker_address': OTHER}, RECORD, LIVE | {'status': 'MATCHED'})
    assert run(CANCEL) == 1
    assert run(CANCEL) == 1
    assert all(v[0] == 'GET' for v in api.calls)


SECOND = '0x' + 'ab' * 32
MANY = PREFIX + 'trade cancel-order' + SCOPE + f' --order-ids {OID} {SECOND}'
LIVE2 = LIVE | {'id': SECOND}


@pytest.mark.parametrize(
    ('result', 'code'),
    [
        ({'canceled': [SECOND, OID], 'not_canceled': {}}, 0),
        ({'canceled': [SECOND], 'not_canceled': {OID: 'private'}}, 5),
        ({'canceled': [], 'not_canceled': {OID: 'already canceled', SECOND: 'filled'}}, 4),
        ({'canceled': [OID], 'not_canceled': {}}, 6),
        ({'canceled': [OID], 'not_canceled': {SECOND: 'timeout'}}, 6),
        ({'canceled': [OID, SECOND], 'not_canceled': {SECOND: 'error'}}, 6),
        ({'canceled': [OID, OID], 'not_canceled': {}}, 6),
        ({'canceled': [OID, '0x' + '5' * 64], 'not_canceled': {}}, 6),
        (TimeoutError(), 6),
    ],
)
def test_batch_cancel(
    api: Wire, capsys: pytest.CaptureFixture[str], result: object, code: int
) -> None:
    login(api)
    assert run(MANY, '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert not api.calls
    api.reply(RECORD, LIVE, LIVE2, result)
    assert run(MANY) == code
    output = json.loads(capsys.readouterr().out)
    assert output['lookups'] == plan['lookups']
    assert [v.split()[-1] for v in output['lookups']] == [OID, SECOND]
    assert 'private' not in str(output)
    assert [v[0] for v in api.calls] == ['GET', 'GET', 'GET', 'DELETE']
    _, url, headers, body = api.calls[-1]
    assert url == 'https://clob.polymarket.com/orders'
    assert json.loads(body) == [OID, SECOND]
    signed = (headers['POLY_TIMESTAMP'] + 'DELETE/orders').encode() + body
    assert (
        headers['POLY_SIGNATURE']
        == base64.urlsafe_b64encode(hmac.digest(b'fake-secret', signed, 'sha256')).decode()
    )
    if code == 5:
        assert [i['status'] for i in output['results']] == ['rejected', 'accepted']


def test_closed_batch_cancel(api: Wire) -> None:
    login(api)
    for cmd in (
        MANY.replace(SECOND, OID.upper().replace('0X', '0x')),
        MANY + ' --order-id ' + OID,
        MANY.replace(SECOND, 'wrong'),
        MANY + ''.join(f' 0x{i:064x}' for i in range(999)),
    ):
        with pytest.raises(SystemExit) as err:
            run(cmd)
        assert err.value.code == 2
    assert not api.calls
    for record in (
        LIVE2 | {'maker_address': OTHER},
        LIVE2 | {'status': 'MATCHED'},
        LIVE2 | {'size_matched': '10'},
        LIVE,
    ):
        api.reply(RECORD, LIVE, record)
        assert run(MANY) == 1
        assert not api.queue
    assert all(c[0] == 'GET' for c in api.calls)


def test_python_batch_cancel(api: Wire) -> None:
    async def check() -> None:
        async with create_exchange('polymarket', product='prediction') as ex:
            result = await ex.trade.cancel_order(
                symbol='27', maker=SIGNER, signer=SIGNER, order_ids=(OID, SECOND), check=True
            )
            assert result.final['instrumentChecked'] is True

    api.reply(RECORD)
    asyncio.run(check())
    assert len(api.calls) == 1
