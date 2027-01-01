"""Build exactly one Cosmos message. Only a verified external signature reaches the node."""

import base64
import hashlib
from typing import TYPE_CHECKING

from bech32 import bech32_encode, convertbits
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

from votli.auth.terminal import hidden_input
from votli.core.rest import Call, row, text
from votli.exchanges.dydx import node, trade
from votli.exchanges.dydx.indexer import uint


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.native import Send


def encode(data: bytes) -> str:
    return base64.b64encode(data).decode('ascii')


def decode(value: object, size: int) -> bytes:
    raw = base64.b64decode(text(value), validate=True)
    if len(raw) != size:
        raise ValueError('Wrong encoded length')
    return raw


def signer_key(req: trade.Action, account: Row) -> bytes:
    if (
        account.get('@type') != '/cosmos.auth.v1beta1.BaseAccount'
        or account.get('address') != req.address
    ):
        raise ValueError('Expected owner base account')
    if account.get('pub_key') is not None:
        native = row(account['pub_key'])
        if native.get('@type') != '/cosmos.crypto.secp256k1.PubKey':
            raise ValueError('Unsupported key')
        key = decode(native.get('key'), 33)
        if req.public_key is not None and key.hex() != req.public_key.lower():
            raise ValueError('Different public key on chain')
    else:
        key = bytes.fromhex(text(req.public_key))
    digest = hashlib.new('ripemd160', hashlib.sha256(key).digest()).digest()
    words = convertbits(digest, 8, 5)
    if not words or bech32_encode('dydx', words) != req.address:
        raise ValueError('Signing address mismatch')
    return key


def sign_request(req: trade.Action, plan: Row, account: Row) -> bytes:
    from google.protobuf.any import pack
    from v4_proto.cosmos.crypto.secp256k1.keys_pb2 import PubKey
    from v4_proto.cosmos.tx.signing.v1beta1.signing_pb2 import SignMode
    from v4_proto.cosmos.tx.v1beta1.tx_pb2 import (
        AuthInfo,
        Fee,
        ModeInfo,
        SignDoc,
        SignerInfo,
        TxBody,
        TxRaw,
    )

    key = signer_key(req, account)
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256K1(), key)
    info = SignerInfo(
        public_key=pack(PubKey(key=key), type_url_prefix='/'),
        sequence=uint(account.get('sequence'), 64),
        mode_info=ModeInfo(single=ModeInfo.Single(mode=SignMode.SIGN_MODE_DIRECT)),
    )
    body = TxBody(
        messages=[pack(trade.message(req, plan), type_url_prefix='/')]
    ).SerializeToString()
    auth = AuthInfo(signer_infos=[info], fee=Fee(gas_limit=node.GAS_LIMIT)).SerializeToString()
    doc = SignDoc(
        body_bytes=body,
        auth_info_bytes=auth,
        chain_id=node.CHAIN,
        account_number=uint(account.get('account_number'), 64),
    ).SerializeToString()
    (value,) = hidden_input(
        'dYdX SIGN_MODE_DIRECT ' + encode(doc), ('External signature (base64)',)
    )
    signature = decode(value, 64)
    der = utils.encode_dss_signature(
        int.from_bytes(signature[:32], 'big'), int.from_bytes(signature[32:], 'big')
    )
    try:
        public.verify(der, doc, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise ValueError('Incorrect signature') from None
    return TxRaw(body_bytes=body, auth_info_bytes=auth, signatures=[signature]).SerializeToString()


async def authorize(req: trade.Action, plan: Row) -> Send:
    code, reply = await Call('/cosmos/auth/v1beta1/accounts/' + req.address).send(node.ORIGIN)
    if code != 200:
        raise ValueError('Unable to confirm account number and sequence')
    tx = sign_request(req, plan, row(row(reply).get('account')))
    trade.expiry(req, await node.head())
    expected = hashlib.sha256(tx).hexdigest().upper()
    payload = {'tx_bytes': encode(tx), 'mode': 'BROADCAST_MODE_SYNC'}
    receipt: Row = {
        'txHash': expected,
        'transactionLookup': f'vt --venue dydx --product usdc_perpetual trade get-transaction --tx-hash {expected}',
        'executionVerified': False,
        'fillVerified': False,
    }

    async def send() -> Row:
        try:
            status, raw = await Call(node.TXS, method='POST', payload=payload).send(node.ORIGIN)
            result = row(row(raw).get('tx_response'))
            if status == 200 and text(result.get('txhash')).upper() == expected:
                check = uint(result.get('code'))
                return receipt | {
                    'status': 'accepted' if check == 0 else 'rejected',
                    'exchangeCode': check,
                    'stage': 'check_tx',
                }
        except ValueError, OSError:
            pass
        return receipt | {'status': 'unknown'}

    return send
