"""Intercepted key-scope checks. Never use a live key or consult spot balances."""

import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli import PRODUCTS
from votli.core import models as m

from tests.fixtures import bitget, bybit, htx, kucoin, spot
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


HOSTS = spot.ORIGINS | {'htx': 'api.huobi.pro', 'kucoin': 'api.kucoin.com', 'mexc': 'api.mexc.com'}
PATHS = {
    'okx': '/api/v5/account/config',
    'binance': '/sapi/v1/account/apiRestrictions',
    'bybit': '/v5/user/query-api',
    'bitget': '/api/v2/spot/account/info',
    'mexc': '/api/v3/apiKeyInfo',
    'kucoin': '/api/v1/user/api-key',
    'htx': '/v2/user/api-key',
}
PRIVATE = {
    'uid': 'hidden-user',
    'apiKey': 'private-key',
    'ipAddresses': ['private-host'],
    'label': 'private-label',
}


def cmd(venue: str) -> str:
    return f'--venue {venue} --product spot account get-permissions'


def payload(venue: str, fields: Row) -> object:
    item = PRIVATE | fields
    if venue == 'okx':
        return {'code': '0', 'data': [item]}
    if venue == 'htx':
        return htx.v5([{'accessKey': 'fake-key', 'status': 'normal'} | item])
    if venue == 'kucoin':
        return kucoin.good(item)
    if venue == 'bitget':
        return bitget.reply(item)
    if venue == 'bybit':
        return bybit.reply(item)
    return item


@pytest.mark.parametrize(
    ('venue', 'fields', 'expected'),
    [
        ('okx', {'perm': 'read_only,trade'}, True),
        ('okx', {'perm': 'read_only,withdraw'}, False),
        ('okx', {'perm': 'read_only,other'}, None),
        ('binance', {'enableFutures': False, 'enableSpotAndMarginTrading': True}, True),
        ('binance', {'enableFutures': True, 'enableSpotAndMarginTrading': False}, False),
        ('binance', {'enableFutures': True, 'enableSpotAndMarginTrading': 'true'}, None),
        ('bybit', {'readOnly': 0, 'permissions': {'Spot': ['SpotTrade']}}, True),
        ('bybit', {'readOnly': 1, 'permissions': {'Spot': ['SpotTrade']}}, False),
        ('bybit', {'readOnly': 0, 'permissions': {'Spot': [], 'ContractTrade': ['Order']}}, False),
        ('bybit', {'readOnly': 0, 'permissions': {'ContractTrade': ['Order']}}, None),
        ('bitget', {'authorities': ['stow']}, True),
        ('bitget', {'authorities': ['coow', 'stor']}, False),
        ('kucoin', {'permission': 'General, Spot'}, True),
        ('kucoin', {'permission': 'Futures,General'}, False),
        (
            'mexc',
            {'status': 'VALID', 'permissions': 'SPOT_DEAL_WRITE', 'remainingValidity': -999},
            True,
        ),
        (
            'mexc',
            {'status': 'VALID', 'permissions': 'CONTRACT_DEAL_WRITE', 'remainingValidity': 6},
            False,
        ),
        (
            'mexc',
            {'status': 'FROZEN', 'permissions': 'SPOT_DEAL_WRITE', 'remainingValidity': 6},
            False,
        ),
        (
            'mexc',
            {'status': 'VALID', 'permissions': 'SPOT_DEAL_WRITE', 'remainingValidity': 0},
            False,
        ),
        ('mexc', {'status': 'VALID', 'permissions': 'SPOT_DEAL_WRITE'}, None),
        (
            'mexc',
            {'status': 'VALID', 'permissions': 'SPOT_DEAL_WRITE', 'remainingValidity': True},
            None,
        ),
        ('htx', {'permission': 'readOnly,trade'}, True),
        ('htx', {'status': 'expired', 'permission': 'trade'}, False),
    ],
)
def test_only_key_flags(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    venue: str,
    fields: Row,
    expected: object,
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    api.login()
    api.reply(payload(venue, fields))
    assert run(cmd(venue), '') == 0
    streams = capsys.readouterr()
    assert not any(
        s in streams.out + streams.err
        for s in (
            'fake-key',
            'fake-secret',
            'fake-pass',
            'private-key',
            'hidden-user',
            'private-host',
            'private-label',
            'accessKey',
        )
    )
    out = json.loads(streams.out)
    assert out['authenticated']
    assert not out['productEligibilityVerified']
    assert out['scope'] == 'api_key'
    assert out['tradeScope'] == {
        'okx': 'key_wide',
        'htx': 'parent_key',
        'binance': 'spot_and_margin',
    }.get(venue, 'spot')
    assert out['canTrade'] is expected
    assert len(api.calls) == 1
    method, url, _, body = api.calls[0]
    assert method == 'GET'
    assert not body
    assert urlsplit(url).path == PATHS[venue]


@pytest.mark.parametrize(
    ('venue', 'fields'),
    [
        ('bybit', {'readOnly': 0, 'permissions': {'Spot': 'SpotTrade'}}),
        ('bitget', {'authorities': 'stow'}),
        ('htx', {'permission': 'trade', 'accessKey': 'other'}),
        ('kucoin', {'permission': None}),
        ('mexc', {'permissions': None}),
    ],
)
def test_invalid_key_data(monkeypatch: pytest.MonkeyPatch, venue: str, fields: Row) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    api.login()
    api.reply(payload(venue, fields))
    assert run(cmd(venue), '') == 1


def test_gate_does_not_infer_authority(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'gate', HOSTS['gate'])
    assert not PRODUCTS['spot']['gate'].capabilities.supports(m.GetPermissions)
    assert run(cmd('gate'), '') == 3
    assert not api.calls
