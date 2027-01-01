"""Signed reads stay on the appropriate host and expose only verified fields."""

import json

import pytest

from tests.fixtures.delivery import DATA, HTX_USDT
from tests.fixtures.htx import SPEC, SYM, P, ok, v5, verify
from tests.helpers import run
from tests.rest_helpers import Wire


KEY = {
    'accessKey': 'fake-key',
    'note': 'PRIVATE',
    'ipAddresses': 'PRIVATE',
    'status': 'normal',
    'permission': 'readOnly,trade',
}
FEE = {
    'contract_code': SYM,
    'contract_type': 'swap',
    'business_type': 'swap',
    'symbol': 'BTC',
    'pair': SYM,
    'open_maker_fee': '-0.0001',
    'close_maker_fee': '0.0002',
    'open_taker_fee': '0.0005',
    'close_taker_fee': '0.0006',
    'fee_asset': 'USDT',
    'delivery_fee': '0',
    'rpi_fee_rate': '-0.0002',
    'internal': 'PRIVATE',
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    conn.login()
    return conn


@pytest.mark.parametrize(
    'product', ['usdt_perpetual', 'usdt_futures', 'coin_perpetual', 'coin_futures']
)
@pytest.mark.parametrize(
    ('status', 'flags', 'trade'),
    [
        ('normal', 'trade,readOnly', True),
        ('normal', 'readOnly', False),
        ('expired', 'trade,readOnly', False),
    ],
)
def test_permissions(
    api: Wire,
    product: str,
    status: str,
    flags: str,
    trade: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api.host = 'api.huobi.pro'
    api.reply(v5([KEY | {'status': status, 'permission': flags}]))
    assert run(P + f'--product {product} account get-permissions', '') == 0
    assert len(api.calls) == 1
    assert api.calls[0][0] == 'GET'
    assert '/v2/user/api-key?' in api.calls[0][1]
    assert api.params()['accessKey'] == ['fake-key']
    verify(api)
    out = capsys.readouterr()
    for value in ('PRIVATE', 'fake-key', 'fake-secret', 'ipAddresses', 'accessKey'):
        assert value not in out.out + out.err
    result = json.loads(out.out)
    assert result['scope'] == 'api_key'
    assert not result['productEligibilityVerified']
    assert result['canTrade'] is trade
    assert result['canRead'] is (status == 'normal')


@pytest.mark.parametrize(
    'items',
    [
        [],
        [KEY, KEY],
        [KEY | {'accessKey': 'private-other'}],
        [KEY | {'status': 'unknown'}],
        [KEY | {'permission': None}],
    ],
)
def test_ambiguous_or_mismatched_key(
    api: Wire, items: object, capsys: pytest.CaptureFixture[str]
) -> None:
    api.host = 'api.huobi.pro'
    api.reply(v5(items))
    assert run(P + 'account get-permissions', '') == 1
    out = capsys.readouterr()
    assert all(v not in out.out + out.err for v in ('private-other', 'PRIVATE', 'fake-key'))


@pytest.mark.parametrize('dated', [True, False])
def test_linear_rates(api: Wire, dated: bool, capsys: pytest.CaptureFixture[str]) -> None:
    sym = HTX_USDT if dated else SYM
    kind = 'futures' if dated else 'swap'
    item = (
        FEE
        | {
            'contract_code': sym,
            'business_type': kind,
            'contract_type': 'quarter',
            'delivery_fee': '0.00015',
        }
        if dated
        else FEE
    )
    api.reply(ok([DATA[HTX_USDT] if dated else SPEC]), ok([item]))
    assert (
        run(
            P
            + ('--product usdt_futures ' if dated else '')
            + f'account get-fee-rates --symbol {sym}',
            '',
        )
        == 0
    )
    assert len(api.calls) == 2
    method, url, _, _ = api.calls[-1]
    assert method == 'POST'
    assert '/linear-swap-api/v1/swap_fee?' in url
    assert api.body() == {'contract_code': sym, 'business_type': kind}
    verify(api)
    out = capsys.readouterr()
    assert 'PRIVATE' not in out.out + out.err
    result = json.loads(out.out)
    assert result['feeAsset'] == 'USDT'
    assert result['data'] == [
        {'maker': '-0.0001', 'taker': '0.0005', 'effect': 'open'},
        {'maker': '0.0002', 'taker': '0.0006', 'effect': 'close'},
    ]
    assert result['rpiFeeRate'] == '-0.0002'
    assert result.get('deliveryFeeRate') == ('0.00015' if dated else None)


@pytest.mark.parametrize(
    'change',
    [
        {'fee_asset': 'USD'},
        {'contract_code': HTX_USDT},
        {'contract_type': 'quarter'},
        {'business_type': 'futures'},
        {'open_maker_fee': 'NaN'},
        {'pair': 'ETH-USDT'},
    ],
)
def test_fee_identity(api: Wire, change: dict[str, str]) -> None:
    api.reply(ok([SPEC]), ok([FEE | change]))
    assert run(P + 'account get-fee-rates --symbol BTC-USDT', '') == 1


def test_neighboring_expiry(api: Wire) -> None:
    other = FEE | {
        'business_type': 'futures',
        'contract_type': 'quarter',
        'contract_code': 'BTC-USDT-990326',
    }
    api.reply(ok([DATA[HTX_USDT]]), ok([other]))
    assert run(P + '--product usdt_futures account get-fee-rates --symbol ' + HTX_USDT, '') == 1


MAX_QUERY = P + 'account get-max-order-size --symbol BTC-USDT'
MAX = MAX_QUERY + ' --order-price-type '
LIMIT = {
    'contract_code': SYM,
    'contract_type': 'swap',
    'business_type': 'swap',
    'symbol': 'BTC',
    'pair': SYM,
    'open_limit': '23.125',
    'close_limit': 0,
}


@pytest.mark.parametrize('kind', ['limit', 'fok', 'opponent_ioc', 'optimal_20_fok', 'lightning'])
def test_price_scope(api: Wire, kind: str, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(ok([SPEC]), ok({'order_price_type': kind, 'list': [LIMIT]}))
    assert run(MAX + kind, '') == 0
    assert len(api.calls) == 2
    assert '/linear-swap-api/v1/swap_order_limit?' in api.calls[-1][1]
    assert api.body() == {'contract_code': SYM, 'order_price_type': kind, 'business_type': 'swap'}
    verify(api)
    result = json.loads(capsys.readouterr().out)
    assert not result['estimate']
    assert result['quantityUnit'] == 'contract'
    limits = result['data'][0]
    assert (limits['maxOpen'], limits['maxClose']) == ('23.125', '0')
    assert limits['scope'] == 'single_order'
    assert not limits['remainingCapacityVerified']


def test_unsupported_scope(api: Wire) -> None:
    with pytest.raises(SystemExit):
        run(MAX_QUERY, '')
    for suffix in (
        'limit --leverage 3',
        'limit --price 123',
        'limit --margin-mode isolated',
        'limit --position-side short',
        'market',
    ):
        assert run(MAX + suffix, '') == 3
    assert (
        run(
            '--venue okx account get-max-order-size --symbol BTC-USDT-SWAP --order-price-type limit --margin-mode cross',
            '',
        )
        == 3
    )
    assert not api.calls


@pytest.mark.parametrize(
    'change',
    [
        {'order_price_type': 'fok'},
        {'list': []},
        {'list': [LIMIT, LIMIT]},
        {'list': [LIMIT | {'open_limit': -2}]},
        {'list': [LIMIT | {'contract_code': 'OTHER'}]},
    ],
)
def test_malformed_limit(api: Wire, change: dict[str, object]) -> None:
    api.reply(ok([SPEC]), ok({'order_price_type': 'limit', 'list': [LIMIT]} | change))
    assert run(MAX + 'limit', '') == 1
