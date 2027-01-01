"""The Data API reports existing grants. No wallet, RPC or L2 credential is needed."""

import json
import sys
from typing import TYPE_CHECKING

import pytest

from tests.fixtures.polymarket import OTHER, PREFIX, SIGNER, connect
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

CMD = PREFIX + 'account check-approval --address ' + OTHER
PAIR = {
    'id': 'spot',
    'feature': 'trading',
    'spender': SIGNER,
    'token': '0x' + '11' * 20,
    'standard': 'ERC20',
    'amount': 'max',
    'approved': True,
}
OPERATOR = {
    'id': 'sell',
    'feature': 'trading',
    'spender': SIGNER,
    'token': '0x' + '22' * 20,
    'standard': 'ERC1155',
    'approved': False,
}
STAMP = '2026-12-28T00:00:00.122Z'
SNAPSHOT = {
    'chain_id': 137,
    'address': OTHER,
    'checked_at': STAMP,
    'contracts': [PAIR, OPERATOR],
}


@pytest.mark.parametrize('amount', ['max', '0', '19000000000000000001'])
def test_approval_state(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], amount: str
) -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: False)
    api = connect(monkeypatch)
    coin = PAIR | {'amount': amount, 'approved': amount == 'max'}
    api.reply(
        {
            'data': SNAPSHOT
            | {
                'address': '0x' + OTHER[2:].upper(),
                'profile': 'private',
                'contracts': [coin | {'other': 'private'}, OPERATOR | {'amount': None}],
            }
        }
    )
    assert run(CMD, '') == 0
    ((method, url, headers, body),) = api.calls
    assert method == 'GET'
    assert not body
    assert url == 'https://data-api.polymarket.com/v2/approvals?user=' + OTHER
    assert not any(h.lower().startswith(('poly', 'authorization')) for h in headers)
    output = capsys.readouterr().out
    assert 'private' not in output
    result = json.loads(output)
    assert result['contracts'] == [coin, OPERATOR]
    assert result['address'] == OTHER
    assert result['checkedAt'] == STAMP
    assert result['cacheSeconds'] == 20
    assert result['chainId'] == 137
    assert result['quantityUnit'] == 'raw'


@pytest.mark.parametrize(
    'patch',
    [
        {'address': SIGNER},
        {'chain_id': '137'},
        {'chain_id': 1},
        {'checked_at': 'invalid'},
        {'checked_at': '2026-12-28T00:00:00'},
        {'contracts': []},
        {'contracts': [PAIR, OPERATOR | {'id': PAIR['id']}]},
        {'contracts': [PAIR, PAIR | {'id': 'other'}]},
        *[
            {'contracts': [PAIR | {'amount': v}]}
            for v in (None, 'MAX', '-1', '0.5', 1, str(2**256))
        ],
        {'contracts': [OPERATOR | {'approved': 1}]},
        {'contracts': [OPERATOR | {'amount': '6'}]},
        {'contracts': [OPERATOR | {'token': 'invalid'}]},
        {'contracts': [OPERATOR | {'standard': 'unknown'}]},
    ],
)
def test_reject_wrong_scope_or_malformed_state(monkeypatch: pytest.MonkeyPatch, patch: Row) -> None:
    api = connect(monkeypatch)
    api.reply({'data': SNAPSHOT | patch})
    assert run(CMD, '') == 1
    assert len(api.calls) == 1
