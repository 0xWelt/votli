"""Node receipts never establish a market fill."""

import json

import pytest

from votli.core import transport
from votli.exchanges.dydx import node

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_dydx import DATE, PREFIX


HASH = 'AB' * 32
HEADER = {'chain_id': 'dydx-mainnet-1', 'height': '120000000', 'time': DATE}
TX = {'txhash': HASH, 'height': '119999999', 'code': 0, 'timestamp': DATE, 'raw_log': 'untrusted'}
CMD = PREFIX + 'trade get-transaction --tx-hash ' + HASH.lower()


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'dydx', node.HOST)


def test_head(gateway: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    gateway.reply(
        {'block': {'header': HEADER}}, {'block': {'header': HEADER | {'chain_id': 'other'}}}
    )
    assert run(PREFIX + 'market get-chain-head', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['height'] == 120000000
    assert result['network'] == node.CHAIN
    assert gateway.calls[0][1] == node.ORIGIN + '/cosmos/base/tendermint/v1beta1/blocks/latest'
    assert run(PREFIX + 'market get-chain-head', '') == 1


@pytest.mark.parametrize('code', [0, 7])
def test_inclusion_is_not_execution(
    gateway: Wire, capsys: pytest.CaptureFixture[str], code: int
) -> None:
    gateway.reply({'tx_response': TX | {'code': code}})
    assert run(CMD, '') == 0
    assert gateway.calls[0][1] == node.ORIGIN + node.TXS + '/' + HASH
    out = capsys.readouterr().out
    assert 'untrusted' not in out
    result = json.loads(out)
    assert result['included']
    assert not result['fillVerified']
    assert result['executionSucceeded'] == (code == 0)


def test_mismatch_and_unconfirmed(gateway: Wire) -> None:
    gateway.reply(
        {'tx_response': TX | {'txhash': 'ba' * 32}},
        {'tx_response': TX | {'height': '0'}},
        transport.Response(404, b'{}'),
    )
    assert run(CMD, '') == 1
    assert run(CMD, '') == 1
    assert run(CMD, '') == 6
    with pytest.raises(SystemExit) as exc:
        run(CMD + 'X', '')
    assert exc.value.code == 2
    assert len(gateway.calls) == 3
