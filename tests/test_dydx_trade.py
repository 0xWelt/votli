"""A single synthetic key signs locally built messages. The network is intercepted."""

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

from votli.core import transport
from votli.exchanges.dydx import node
from votli.exchanges.dydx.sign import encode

from tests.helpers import run
from tests.test_dydx import META, PREFIX
from tests.test_dydx_node import HEADER
from tests.test_dydx_read import ADDRESS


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
        BUY + LONG + ' --time-in-force post-only --reduce-only',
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
