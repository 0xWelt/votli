"""On-chain reads are pinned to one public block and never use scoped credentials."""

import json
from typing import TYPE_CHECKING

import pytest

from votli.core import transport

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_limitless import AMM, DATA, EXCHANGE, FEE, KEY, PREFIX, USDC, VENUE, YES
from tests.test_limitless_read import ADDR


if TYPE_CHECKING:
    from votli.core.values import Row

BALANCE = PREFIX + 'account get-balance --address ' + ADDR
APPROVAL = PREFIX + 'account check-approval' + KEY + ' --address ' + ADDR + ' --outcome ' + YES
ADAPTER = '0x' + '23' * 20


def rpc(value: str | int) -> Row:
    return {
        'id': 1,
        'jsonrpc': '2.0',
        'result': value if isinstance(value, str) else f'0x{value:064x}',
    }


def funds(
    *,
    amount: int = 5500000,
    approved: int = 1,
    allowance: int = 7700000,
    fee: int = 900000,
    shares: int = 11000000,
) -> list[Row]:
    return [
        rpc('0x2105'),
        rpc('0xabc'),
        rpc(amount),
        rpc(approved),
        rpc(allowance),
        rpc(fee),
        rpc(shares),
    ]


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'limitless', 'api.limitless.exchange', 'mainnet.base.org')


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_approval(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(DATA, *funds())
    assert run(APPROVAL, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['tokenApprovals'] == {EXCHANGE: True}
    assert data['usdcAllowances'] == {EXCHANGE: '7700000', FEE: '900000'}
    assert data['tokenBalance'] == '11000000'
    assert data['balance'] == '5500000'
    assert data['chainId'] == 8453
    assert data['block'] == 2748
    assert [api.body(i)['method'] for i in (1, 2)] == ['eth_chainId', 'eth_blockNumber']
    for call, selector in zip(
        api.calls[3:], ['70a08231', 'e985e9c5', 'dd62ed3e', 'dd62ed3e', '00fdd58e'], strict=True
    ):
        method, url, headers, body = call
        assert method == 'POST'
        assert url == 'https://mainnet.base.org/'
        assert not any(k.startswith('lmts') for k in headers)
        rpc_call = json.loads(body)
        assert rpc_call['method'] == 'eth_call'
        assert rpc_call['params'][1] == '0xabc'
        assert rpc_call['params'][0]['data'].startswith('0x' + selector)
    assert json.loads(api.calls[-1][3])['params'][0]['data'].endswith(f'{int(YES):064x}')


def test_group(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    values = funds()
    values.insert(4, rpc(0))
    api.reply(DATA | {'venue': VENUE | {'adapter': ADAPTER}}, *values)
    assert run(APPROVAL, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['tokenApprovals'] == {EXCHANGE: True, ADAPTER: False}


def test_balance(api: Wire) -> None:
    api.reply(*funds()[:3])
    assert run(BALANCE, '') == 0
    assert json.loads(api.calls[-1][3])['params'][0]['to'] == USDC


@pytest.mark.parametrize(
    'bad',
    [
        [rpc('0x1')],
        [rpc('0x2105'), rpc('latest')],
        [rpc('0x2105'), rpc('0x123'), rpc('0x00')],
        [rpc('0x2105'), rpc('0x123'), rpc(8) | {'id': 2}],
        [transport.Response(502, b'{}')],
    ],
)
def test_bad_rpc(api: Wire, bad: list[object]) -> None:
    api.reply(*bad)
    assert run(BALANCE, '') != 0
    assert len(api.calls) == len(bad)


@pytest.mark.parametrize(
    'bad',
    [
        AMM,
        DATA | {'venue': {}},
        DATA | {'venue': VENUE | {'feeModule': None}},
        DATA | {'collateralToken': {'address': ADAPTER, 'symbol': 'USDC', 'decimals': 6}},
    ],
)
def test_no_balance_for_unknown_markets(api: Wire, bad: Row) -> None:
    api.reply(bad)
    assert run(APPROVAL, '') != 0
    assert len(api.calls) == 1


def test_no_non_boolean_flag(api: Wire) -> None:
    api.reply(DATA, *funds(approved=2))
    assert run(APPROVAL, '') != 0
