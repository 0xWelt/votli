"""Exact native USDT contracts, with path and query encoding checked separately."""

import hashlib
import hmac
import json
from urllib.parse import quote, urlsplit

import pytest

from tests.fixtures import bitget, gate, htx
from tests.helpers import run
from tests.rest_helpers import Wire


@pytest.mark.parametrize(
    ('venue', 'host', 'name', 'record'),
    [
        (
            'bitget',
            'api.bitget.com',
            '龙虾USDT',
            bitget.PRODUCT | {'baseCoin': '龙虾', 'symbol': '龙虾USDT'},
        ),
        ('gate', 'api.gateio.ws', '龙虾_USDT', gate.PRODUCT | {'name': '龙虾_USDT'}),
        (
            'htx',
            'api.hbdm.com',
            '龙虾-USDT',
            htx.SPEC | {'contract_code': '龙虾-USDT', 'symbol': '龙虾'},
        ),
    ],
)
def test_exact_contract(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    venue: str,
    host: str,
    name: str,
    record: dict[str, object],
) -> None:
    api = Wire(monkeypatch, venue, host)
    forms = {'bitget': bitget.reply([record]), 'gate': [record], 'htx': htx.ok([record])}
    details = record if venue == 'gate' else forms[venue]
    api.reply(forms[venue], details, details)
    market = f'--venue {venue} market '
    assert run(market + 'get-instruments --base 龙虾', '') == 0
    assert [r['symbol'] for r in json.loads(capsys.readouterr().out)['data']] == [name]
    assert run(market + 'get-instrument --symbol ' + name, '') == 0
    assert json.loads(capsys.readouterr().out)['symbol'] == name
    assert quote(name) in api.calls[-1][1]
    assert run(market + 'get-instrument --symbol ' + name.replace('龙虾', '牛来'), '') == 1
    for bad in ('龙/虾', '龙%虾', '龙\u200b虾', '龙?虾', '龙（虾）'):
        with pytest.raises(SystemExit) as err:
            run(market + 'get-instrument --symbol ' + name.replace('龙虾', bad), '')
        assert err.value.code == 2
    assert len(api.calls) == 3


def test_gate_signs_encoded_paths_and_original_query(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'gate', 'api.gateio.ws')
    api.login()
    name = '牛来_USDT'
    api.reply(gate.ACCOUNT, [gate.POS | {'contract': name}], [gate.ORDER | {'contract': name}])
    assert run(gate.PREFIX + 'account get-positions --symbol ' + name, '') == 0
    assert api.calls[-1][1].endswith('/dual_comp/positions/' + quote(name))
    gate.verify_signature(api.calls[-1])
    assert run(gate.PREFIX + 'trade get-open-orders --ordinary-only --symbol ' + name, '') == 0
    method, url, headers, body = api.calls[-1]
    parts = urlsplit(url)
    assert quote(name) in parts.query
    query = parts.query.replace(quote(name), name)
    message = '\n'.join(
        [method, parts.path, query, hashlib.sha512(body).hexdigest(), headers['Timestamp']]
    )
    assert headers['SIGN'] == hmac.digest(b'fake-secret', message.encode(), 'sha512').hex()
