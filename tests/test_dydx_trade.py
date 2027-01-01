"""A single synthetic key signs locally built messages. The network is intercepted."""

import asyncio
import base64
import hashlib
import json
from typing import TYPE_CHECKING

import pytest
from bech32 import bech32_encode, convertbits
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from v4_proto.cosmos.tx.v1beta1.tx_pb2 import AuthInfo, SignDoc, TxBody, TxRaw
from v4_proto.dydxprotocol.clob.tx_pb2 import MsgCancelOrder, MsgPlaceOrder

from votli import create_exchange
from votli.core import transport
from votli.exchanges.dydx import node, read
from votli.exchanges.dydx.sign import encode

from tests.fixtures.dydx import ADDRESS, HEADER, META, PREFIX
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row

TERMS = f' --address {ADDRESS} --subaccount 3 --client-id 7 --clob-pair-id 0 --symbol BTC-USD'
SHORT = ' --order-flags 0 --good-til-block 120000020'
LONG = ' --order-flags 64 --good-til-block-time 1798779600'
BUY = (
    PREFIX + 'trade place-order' + TERMS + ' --side buy --quantity 0.005 --price 90000 --unit base'
)
CANCEL = PREFIX + 'trade cancel-order' + TERMS
TIP = {'block': {'header': HEADER}}


class Chain:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, wire: Mock):
        self.key = ec.generate_private_key(ec.SECP256K1())
        key = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint
        )
        digest = hashlib.new('ripemd160', hashlib.sha256(key).digest()).digest()
        words = convertbits(digest, 8, 5)
        assert words
        self.address = bech32_encode('dydx', words)
        self.calls: list[str] = []
        self.tx_hash = ''
        self.response = 'ok'
        self.current: Row | None = None
        self.position = '-0.01'
        self.last = '91234.0'
        self.tip = TIP
        self.account: Row = {
            '@type': '/cosmos.auth.v1beta1.BaseAccount',
            'address': self.address,
            'account_number': '40',
            'sequence': '2',
            'pub_key': {'@type': '/cosmos.crypto.secp256k1.PubKey', 'key': encode(key)},
        }
        self.sign_doc = SignDoc()
        self.sig = ''
        monkeypatch.setattr(transport, 'send', self.send)
        wire.credentials.side_effect = self.sign

    def sign(self, prompt: str) -> str:
        encoded = prompt.split('SIGN_MODE_DIRECT ')[1].split(maxsplit=1)[0]
        raw = base64.b64decode(encoded, validate=True)
        self.sign_doc = SignDoc.FromString(raw)
        assert self.sign_doc.chain_id == node.CHAIN
        assert self.sign_doc.account_number == 40
        info = AuthInfo.FromString(self.sign_doc.auth_info_bytes)
        assert len(info.signer_infos) == 1
        assert info.signer_infos[0].sequence == 2
        assert info.fee.gas_limit == 1000000
        assert not info.fee.amount
        der = self.key.sign(raw, ec.ECDSA(hashes.SHA256()))
        r, s = utils.decode_dss_signature(der)
        self.sig = encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))
        return self.sig

    async def send(
        self, method: str, url: str, headers: dict[str, str], body: bytes = b''
    ) -> transport.Response:
        assert headers['Accept'] == 'application/json'
        self.calls.append(url)
        data: object
        if method == 'POST':
            assert url == node.ORIGIN + node.TXS
            assert self.calls.count(url) == 1
            request = json.loads(body)
            assert request['mode'] == 'BROADCAST_MODE_SYNC'
            raw = base64.b64decode(request['tx_bytes'], validate=True)
            tx = TxRaw.FromString(raw)
            self.tx_hash = hashlib.sha256(raw).hexdigest().upper()
            assert tx.body_bytes == self.sign_doc.body_bytes
            assert tx.auth_info_bytes == self.sign_doc.auth_info_bytes
            assert [encode(sig) for sig in tx.signatures] == [self.sig]
            if self.response == 'timeout':
                raise TimeoutError
            data = {
                'tx_response': {
                    'code': 7 if self.response == 'reject' else 0,
                    'txhash': 'AA' * 32 if self.response == 'mismatch' else self.tx_hash,
                }
            }
        elif url == 'https://indexer.dydx.trade/v4/perpetualMarkets?ticker=BTC-USD':
            data = META
        elif url == 'https://indexer.dydx.trade/v4/trades/perpetualMarket/BTC-USD?limit=1':
            data = {
                'trades': [
                    {
                        'id': '01',
                        'price': self.last,
                        'side': 'SELL',
                        'size': '1',
                        'createdAt': '2026-12-30T12:00:00.123Z',
                    }
                ]
            }
        elif url.startswith('https://indexer.dydx.trade/v4/orders/'):
            if self.current is None:
                return transport.Response(404, b'{}')
            assert url.endswith(str(self.current['id']))
            data = self.current
        elif (
            url == 'https://indexer.dydx.trade/v4/addresses/' + self.address + '/subaccountNumber/3'
        ):
            data = {
                'subaccount': {
                    'address': self.address,
                    'subaccountNumber': 3,
                    'openPerpetualPositions': {
                        'BTC-USD': {
                            'market': 'BTC-USD',
                            'subaccountNumber': 3,
                            'status': 'OPEN',
                            'side': 'SHORT',
                            'size': self.position,
                        }
                    },
                }
            }
        elif url.startswith('https://indexer.dydx.trade/v4/orders?'):
            assert 'ticker=BTC-USD' in url
            data = []
        elif url == node.ORIGIN + '/cosmos/base/tendermint/v1beta1/blocks/latest':
            data = self.tip
        else:
            assert url == node.ORIGIN + '/cosmos/auth/v1beta1/accounts/' + self.address
            data = {'account': self.account}
        return transport.Response(200, json.dumps(data).encode())


@pytest.fixture
def chain(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> Chain:
    return Chain(monkeypatch, wire)


@pytest.mark.parametrize(
    'cmd',
    [
        BUY + SHORT,
        BUY + LONG + ' --time-in-force post-only',
        BUY + SHORT + ' --time-in-force ioc --reduce-only',
        CANCEL + SHORT,
        CANCEL + LONG,
    ],
)
def test_native_message(cmd: str, chain: Chain, capsys: pytest.CaptureFixture[str]) -> None:
    command = cmd.replace(ADDRESS, chain.address)
    assert run(command, '') == 0
    assert not chain.calls
    assert json.loads(capsys.readouterr().out)['status'] == 'preview'
    assert run(command, '--check') == 0
    assert len(chain.calls) == 2
    assert json.loads(capsys.readouterr().out)['instrumentChecked']
    assert run(command) == 0
    streams = capsys.readouterr()
    assert chain.sig
    assert chain.sig not in streams.out + streams.err
    data = json.loads(streams.out)
    assert data['status'] == 'accepted'
    assert data['stage'] == 'check_tx'
    assert not data['executionVerified']
    assert not data['fillVerified']
    assert data['txHash'] == chain.tx_hash
    body = TxBody.FromString(chain.sign_doc.body_bytes)
    assert len(body.messages) == 1
    assert body.messages[0].type_url.startswith('/dydxprotocol.clob.Msg')
    assert not body.extension_options
    assert not body.non_critical_extension_options
    msg = body.messages[0]
    if 'cancel-order' in command:
        cancel = MsgCancelOrder()
        assert msg.Unpack(cancel)
        key = cancel.order_id
    else:
        place = MsgPlaceOrder()
        assert msg.Unpack(place)
        assert place.order.quantums == 50000000
        assert place.order.subticks == 9000000000
        assert place.order.reduce_only == ('--reduce-only' in command)
        key = place.order.order_id
    assert key.subaccount_id.owner == chain.address
    assert key.subaccount_id.number == 3
    assert key.clob_pair_id == 0
    assert key.client_id == 7
    assert key.order_flags == (64 if LONG in cmd else 0)


@pytest.mark.parametrize(('failure', 'code'), [('reject', 4), ('timeout', 6), ('mismatch', 6)])
def test_uncertain_broadcast(
    chain: Chain, capsys: pytest.CaptureFixture[str], failure: str, code: int
) -> None:
    chain.response = failure
    assert run((BUY + SHORT).replace(ADDRESS, chain.address)) == code
    data = json.loads(capsys.readouterr().out)
    assert data['txHash'] == chain.tx_hash
    assert data['transactionLookup'].endswith(chain.tx_hash)
    assert chain.calls.count(node.ORIGIN + node.TXS) == 1


@pytest.mark.parametrize(
    'command',
    [
        (BUY + SHORT).replace('0.005', '0.00019'),
        (BUY + SHORT).replace('90000', '90000.1'),
        (BUY + SHORT).replace('120000020', '120000045'),
        (BUY + SHORT).replace('120000020', '119999999'),
        (BUY + SHORT).replace('clob-pair-id 0', 'clob-pair-id 3'),
    ],
)
def test_units_and_expiry(chain: Chain, wire: Mock, command: str) -> None:
    assert run(command) == 1
    wire.credentials.assert_not_called()
    assert all('/accounts/' not in url and not url.endswith(node.TXS) for url in chain.calls)


def test_wrong_key(chain: Chain, wire: Mock) -> None:
    chain.address = ADDRESS
    chain.account['address'] = ADDRESS
    assert run(BUY + SHORT) == 1
    wire.credentials.assert_not_called()
    assert not chain.tx_hash


def test_expired_during_sign(chain: Chain, wire: Mock) -> None:
    def expire(prompt: str) -> str:
        sig = chain.sign(prompt)
        chain.tip = {'block': {'header': HEADER | {'height': '120000022'}}}
        return sig

    wire.credentials.side_effect = expire
    assert run((BUY + SHORT).replace(ADDRESS, chain.address)) == 1
    assert not chain.tx_hash


def test_invalid_signature(chain: Chain, wire: Mock) -> None:
    wire.credentials.side_effect = [encode(bytes(64))]
    assert run((BUY + SHORT).replace(ADDRESS, chain.address)) == 1
    assert not chain.tx_hash


def test_unsupported_and_unbound_flags(chain: Chain) -> None:
    assert run(BUY + LONG + ' --time-in-force ioc') == 3
    assert run(BUY + LONG + ' --time-in-force post-only --reduce-only') == 3
    assert run(BUY + SHORT + ' --order-type market') == 3
    assert run(BUY + LONG.replace('flags 64', 'flags 32')) == 3
    with pytest.raises(SystemExit) as err:
        run(CANCEL + SHORT.replace('flags 0', 'flags 64'))
    assert err.value.code == 2
    assert not chain.calls


def test_unregistered_public_key(chain: Chain) -> None:
    key = chain.key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint
    )
    chain.account['pub_key'] = None
    command = (BUY + SHORT).replace(ADDRESS, chain.address)
    assert run(command) == 1
    assert not chain.tx_hash
    assert run(command + ' --public-key ' + key.hex()) == 0


COND = LONG.replace('flags 64', 'flags 32')
TRIGGER = (
    PREFIX
    + 'trade place-trigger-order'
    + TERMS
    + COND
    + ' --side buy --quantity 0.005 --unit base --trigger-type native --trigger-direction up --trigger-price 93000'
)
STOP = TRIGGER + ' --order-type limit --price 93100'


def current(chain: Chain, status: str) -> Row:
    owner = read.Subaccount(address=chain.address, subaccount=3)
    return {
        'id': owner.order_uuid(7, 0, 32),
        'subaccountId': owner.uid,
        'subaccountNumber': 3,
        'ticker': 'BTC-USD',
        'side': 'BUY',
        'clientId': '7',
        'clobPairId': '0',
        'orderFlags': '32',
        'size': '0.005',
        'totalFilled': '0' if status == 'UNTRIGGERED' else '0.002',
        'status': status,
        'type': 'STOP_LIMIT',
        'triggerPrice': '93000',
    }


@pytest.mark.parametrize('up', [True, False])
@pytest.mark.parametrize('buy', [True, False])
@pytest.mark.parametrize('market', [True, False])
def test_condition(
    chain: Chain, capsys: pytest.CaptureFixture[str], *, buy: bool, up: bool, market: bool
) -> None:
    cmd = TRIGGER.replace(ADDRESS, chain.address)
    if not up:
        cmd = cmd.replace('direction up', 'direction down').replace(
            'trigger-price 93000', 'trigger-price 90000'
        )
    if not buy:
        cmd = cmd.replace('side buy', 'side sell')
    cmd += (
        ' --order-type market --execution-price 93100 --time-in-force ioc'
        if market
        else ' --order-type limit --price 93100'
    )
    assert run(cmd, '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert not chain.calls
    assert plan['orderId'] == current(chain, 'UNTRIGGERED')['id']
    assert plan['conditionType'] == ('STOP_LOSS' if up == buy else 'TAKE_PROFIT')
    assert run(cmd) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['stage'] == 'check_tx'
    assert not result['executionVerified']
    assert result['lookup'].endswith(plan['orderId'])
    body = TxBody.FromString(chain.sign_doc.body_bytes)
    msg = MsgPlaceOrder()
    assert len(body.messages) == 1
    assert body.messages[0].Unpack(msg)
    o = msg.order
    assert o.order_id.order_flags == 32
    assert o.order_id.client_id == 7
    assert o.condition_type == (1 if buy == up else 2)
    assert o.good_til_block_time == 1798779600
    assert not o.good_til_block
    assert o.subticks == 9310000000
    assert o.conditional_order_trigger_subticks == (9300000000 if up else 9000000000)
    assert o.time_in_force == int(market)
    assert o.client_metadata == int(market)
    assert not o.reduce_only


@pytest.mark.parametrize('status', ['OPEN', 'UNTRIGGERED'])
def test_cancel_conditional(chain: Chain, capsys: pytest.CaptureFixture[str], status: str) -> None:
    chain.current = current(chain, status)
    assert run((CANCEL + COND).replace(ADDRESS, chain.address)) == 0
    body = TxBody.FromString(chain.sign_doc.body_bytes)
    msg = MsgCancelOrder()
    assert body.messages[0].Unpack(msg)
    assert msg.order_id.order_flags == 32
    assert msg.good_til_block_time == 1798779600
    lookup = json.loads(capsys.readouterr().out)['lookup']
    assert run(lookup.removeprefix('vt '), '') == 0
    result = json.loads(capsys.readouterr().out)['data'][0]
    assert result['nativeStatus'] == status
    assert result['triggerPrice'] == '93000'
    assert result['orderId'] == chain.current['id']
    assert result['totalFilled'] == chain.current['totalFilled']


def test_invalid_conditional(chain: Chain, wire: Mock) -> None:
    assert run(STOP.replace('flags 32', 'flags 64')) == 3
    assert run(STOP + ' --reduce-only') == 3
    assert run(TRIGGER + ' --order-type market --price 94000') == 1
    assert run(TRIGGER + ' --order-type market --execution-price 94000') == 1
    assert not chain.calls
    assert run(STOP.replace('price 93000', 'price 93000.1'), '--check') == 1
    chain.last = '94000'
    assert run(STOP, '--check') == 1
    chain.last = '91234'
    chain.current = current(chain, 'FILLED')
    assert run(STOP.replace(ADDRESS, chain.address)) == 1
    assert run((CANCEL + COND).replace(ADDRESS, chain.address)) == 1
    chain.current = None
    assert run((CANCEL + COND).replace(ADDRESS, chain.address)) == 1
    assert not chain.tx_hash
    wire.credentials.assert_not_called()


def test_reduce_conditional(chain: Chain) -> None:
    cmd = STOP.replace(ADDRESS, chain.address) + ' --reduce-only --time-in-force ioc'
    chain.position = '-0.001'
    assert run(cmd) == 1
    assert not chain.tx_hash
    chain.position = '-0.01'
    assert run(cmd) == 0
    body = TxBody.FromString(chain.sign_doc.body_bytes)
    msg = MsgPlaceOrder()
    assert body.messages[0].Unpack(msg)
    assert msg.order.reduce_only
    assert msg.order.time_in_force == 1
    assert sum('status=UNTRIGGERED' in url for url in chain.calls) == 2


def test_python_conditional(chain: Chain) -> None:
    async def invoke() -> None:
        async with create_exchange('dydx', product='usdc_perpetual') as ex:
            r = await ex.trade.place_trigger_order(
                address=chain.address,
                subaccount=3,
                symbol='BTC-USD',
                client_id=7,
                clob_pair_id=0,
                order_flags=32,
                good_til_block_time=1798779600,
                side='sell',
                quantity='0.005',
                unit='base',
                price='95000',
                trigger_type='native',
                trigger_price='93000',
                trigger_direction='up',
                check=True,
            )
            assert r.final['conditionType'] == 'TAKE_PROFIT'
            assert r.final['conditionalOrderTriggerSubticks'] == 9300000000

    asyncio.run(invoke())
    assert len(chain.calls) == 3
