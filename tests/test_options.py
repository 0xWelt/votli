"""Native option series, premium grids, signed routing and unknown receipts."""

import asyncio
import json
import sys
from decimal import Decimal

import pytest

from votli import PRODUCTS, create_exchange
from votli.products.derivatives import models as dm
from votli.products.derivatives import options

from tests.fixtures import options as option_data
from tests.fixtures.client_refs import check_reference, reference
from tests.fixtures.options import (
    BINANCE,
    BN,
    BY,
    CONFIG,
    CONTRACT,
    GA,
    GATE,
    GID,
    HOSTS,
    KEY,
    LINEAR,
    MS,
    NOW,
    OK,
    OKX,
    SID,
    SYMBOLS,
    TICKS,
    TRADES,
    P,
    ack,
    by,
    ok,
    order,
    order_info,
    position,
    prefix,
    ready,
    reply,
    spec,
)
from tests.helpers import run
from tests.rest_helpers import Wire


USD_TICKS = {
    'instFamily': 'BTC-USD_UM',
    'instType': 'OPTION',
    'tickBand': [{'minPx': '0', 'maxPx': '100000', 'tickSz': '1'}],
}


api = option_data.api


def test_identity_and_chain(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    assert PRODUCTS['option'].keys() == HOSTS.keys()
    spec(api)
    assert run(prefix(v) + 'market get-instrument --symbol ' + SYMBOLS[v], '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['product'] == 'option'
    assert data['option_type'] == 'call'
    assert Decimal(data['strike_price']) == 50000
    assert data['expires_at'] == MS
    assert (
        data['premium_currency']
        == data['quote']
        == data['settle']
        == ('BTC' if v == 'okx' else 'USDT')
    )
    assert data['strike_currency'] == ('USD' if v == 'okx' else 'USDT')
    assert data['quantity_unit'] == ('base' if v == 'bybit' else 'contract')
    spec(api, chain=True)
    assert run(prefix(v) + 'market get-instruments --base btc --search 50000', '') == 0
    page = json.loads(capsys.readouterr().out)
    assert page['count'] == 1
    assert page['data'][0]['symbol'] == SYMBOLS[v]
    assert not api.queue
    if v == 'okx':
        assert api.params(-2)['uly'] == ['BTC-USD']
    if v == 'bybit':
        assert api.params()['category'] == ['option']
        assert api.params()['baseCoin'] == ['BTC']


def test_offline_intent_and_unsupported(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    cmd = order(v)
    assert run(cmd, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['optionType'] == 'call'
    assert data['strikePrice'] == '50000'
    assert data['nativeOrder']
    assert data['product'] == 'option'
    if v == 'gate':
        assert run(cmd + ' --client-id t-noLookup', '') == 3
    assert run(cmd.replace('one-way', 'hedge'), '') == 3
    assert run(prefix(v) + 'market get-funding-rate --symbol ' + SYMBOLS[v], '') == 3
    assert run(cmd + ' --sl 0.01', '') == 3
    with pytest.raises(SystemExit):
        run(cmd.replace(SYMBOLS[v], 'BTCUSDT'), '')
    with pytest.raises(SystemExit):
        run(cmd.replace(P, ''), '')
    if v != 'binance':
        with pytest.raises(SystemExit):
            run(prefix(v) + 'market get-instruments', '')
    if v in ('binance', 'okx'):
        assert (
            run(
                cmd.partition('--price')[0].replace('limit', 'market')
                + ' --quantity 1 --unit contract',
                '',
            )
            == 3
        )
    assert not api.calls


def test_wrong_series(api: Wire) -> None:
    v = api.venue
    for change in {
        'okx': [
            {'optType': 'P'},
            {'stk': '50001'},
            {'expTime': str(NOW)},
            {'settleCcy': 'USD'},
            {'state': 'suspend'},
        ],
        'bybit': [
            {'optionsType': 'Put'},
            {'baseCoin': 'ETH'},
            {'deliveryTime': str(NOW)},
            {'settleCoin': 'USDC'},
            {'status': 'Settling'},
        ],
        'binance': [
            {'side': 'PUT'},
            {'strikePrice': '50001'},
            {'expiryDate': NOW},
            {'quoteAsset': 'USD'},
            {'status': 'EXPIRED'},
        ],
        'gate': [
            {'is_call': False},
            {'strike_price': '1'},
            {'expiration_time': NOW // 1000},
            {'underlying': 'ETH_USDT'},
            {'is_active': False},
        ],
    }[v]:
        spec(api, dict(change))
        assert run(order(v), '--check') != 0
    assert all(c[0] == 'GET' for c in api.calls)


def test_price_steps(api: Wire) -> None:
    v = api.venue
    valid, invalid = {
        'okx': ('0.0049', '0.0051'),
        'bybit': ('99', '101'),
        'binance': ('5000', '5001'),
        'gate': ('5000', '100.5'),
    }[v]
    cmd = order(v)
    price = '0.1' if v == 'okx' else '5000'
    spec(api)
    assert run(cmd.replace('--price ' + price, '--price ' + valid), '--check') == 0
    spec(api)
    assert run(cmd.replace('--price ' + price, '--price ' + invalid), '--check') == 1
    assert not api.queue


def test_accepted(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    ready(api)
    api.reply(ack(api))
    assert run(order(v)) == 0
    data = json.loads(capsys.readouterr().out)
    result = data['results'][0]
    assert result['status'] == 'accepted'
    assert (
        result['lookup']
        == f'vt --venue {v} --product option trade get-order --symbol {SYMBOLS[v]} --order-id 12'
    )
    assert [c[0] for c in api.calls if c[0] != 'GET'] == ['POST']
    if v == 'binance':
        assert api.params()['type'] == ['LIMIT']
        assert api.params()['quantity'] == ['0.01']
        assert all('/eapi/v1/' in c[1] for c in api.calls)
    if v == 'bybit':
        assert api.body()['category'] == 'option'
        assert 'positionIdx' not in api.body()
        assert api.body()['orderLinkId'] == SID
    if v == 'gate':
        assert api.body()['size'] == 1
        assert all('/options/' in c[1] for c in api.calls)
    if v == 'okx':
        assert api.body()['px'] == '0.1'
        assert not {'posSide', 'reduceOnly', 'pxUsd', 'pxVol'}.intersection(api.body())


@pytest.mark.parametrize('timeout', [True, False])
def test_unknown_without_retry(
    api: Wire, capsys: pytest.CaptureFixture[str], *, timeout: bool
) -> None:
    v = api.venue
    api.login()
    ready(api)
    api.reply(
        TimeoutError()
        if timeout
        else ack(api, clOrdId='other', clientOrderId='other', orderLinkId='other', text='other')
    )
    cmd = order(v)
    if timeout and v != 'gate':
        cmd += ' --client-id ' + reference(v)
    assert run(cmd) == 6
    data = json.loads(capsys.readouterr().out)
    ref = data['results'][0]
    assert ref['status'] == 'unknown'
    assert f'--venue {v} --product option trade' in ref['lookup']
    if v == 'gate':
        assert 'get-open-orders' in ref['lookup']
        assert 'get-fills' in ref['fillsLookup']
        assert ref['clOrdId'] == GID
        assert run(prefix(v) + 'trade get-order --symbol ' + GA + ' --client-id ' + GID, '') == 3
    elif timeout:
        check_reference(api, data)
    else:
        assert '--client-id ' + SID in ref['lookup']
    assert [c[0] for c in api.calls if c[0] != 'GET'] == ['POST']


def test_detail_and_cancel(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    api.reply(order_info(v))
    assert run(prefix(v) + 'trade get-order --symbol ' + SYMBOLS[v] + ' --order-id 12', '') == 0
    info = json.loads(capsys.readouterr().out)
    assert info['product'] == 'option'
    assert '12' in str(info['data'])
    api.reply(order_info(v, contract='wrong', symbol='wrong', instId='wrong'))
    assert run(prefix(v) + 'trade get-order --symbol ' + SYMBOLS[v] + ' --order-id 12', '') == 1
    capsys.readouterr()
    spec(api)
    if v == 'bybit':
        api.reply(KEY)
    if v == 'okx':
        api.reply(CONFIG)
    api.reply(
        order_info(v),
        ack(api, status='finished' if v == 'gate' else 'CANCELED', finish_as='cancelled'),
    )
    assert (
        run(
            prefix(v)
            + 'trade cancel-order --symbol '
            + SYMBOLS[v]
            + ' --order-ids 12 --position-mode one-way'
        )
        == 0
    )
    assert api.calls[-1][0] == ('DELETE' if v in ('gate', 'binance') else 'POST')
    assert not api.queue


def test_reduction(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    close = order(v).replace('--side buy', '--side sell')
    ready(api)
    assert run(close) == 1
    assert all(i[0] == 'GET' for i in api.calls)
    if v == 'okx':
        assert run(close + ' --reduce-only', '') == 3
    else:
        close += ' --reduce-only'
    capsys.readouterr()
    ready(api, position(v))
    api.reply(ack(api, size=-1, side='SELL', is_reduce_only=True, reduceOnly=True))
    assert run(close) == 0
    if v == 'binance':
        assert api.params()['reduceOnly'] == ['true']
    if v == 'gate':
        assert api.body()['size'] == -1
        assert api.body()['reduce_only'] is True
    if v == 'bybit':
        assert api.body()['reduceOnly'] is True
    if v == 'okx':
        assert 'reduceOnly' not in api.body()
        assert json.loads(capsys.readouterr().out)['events'][0]['nativeReduceOnly'] is False


def test_signed_reads_only_own_contract(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    trade = TRADES[v] | {'secretField': 'not-for-output'}
    pos = position(v)
    if v == 'okx':
        api.reply(ok({'details': [{'ccy': 'BTC', 'cashBal': '2'}]}), ok(pos), ok(trade), ok(trade))
    elif v == 'bybit':
        api.reply(
            reply(
                {'list': [{'accountType': 'UNIFIED', 'coin': [{'coin': 'USDT', 'equity': '1'}]}]}
            ),
            by(pos),
            by(trade),
            by(trade),
        )
    elif v == 'gate':
        api.reply(
            {'currency': 'USDT', 'total': '2'},
            [pos, {'contract': GA[:-1] + 'P', 'size': 18}],
            [trade],
            [trade],
        )
    else:
        api.reply({'asset': [{'asset': 'USDT', 'equity': '4'}]}, [pos], [trade], [trade])
    for cmd in (
        'account get-balance' + (' --asset BTC' if v == 'okx' else ''),
        'account get-positions --symbol ' + SYMBOLS[v],
        'trade get-open-orders --symbol ' + SYMBOLS[v],
        'trade get-fills --symbol ' + SYMBOLS[v],
    ):
        assert run(prefix(v) + cmd, '') == 0
        out = json.loads(capsys.readouterr().out)
        assert out['product'] == 'option'
        assert len(out['data']) == 1
        assert 'not-for-output' not in str(out)
    assert not api.queue


def test_fees(api: Wire) -> None:
    v = api.venue
    api.login()
    cmd = prefix(v) + 'account get-fee-rates --symbol ' + SYMBOLS[v]
    if v == 'gate':
        assert run(cmd, '') == 3
        assert not api.calls
        return
    spec(api)
    api.reply(
        {
            'binance': {
                'commissions': [{'underlying': 'BTCUSDT', 'makerFee': '0.1', 'takerFee': '0.2'}]
            },
            'okx': ok(
                {
                    'instType': 'OPTION',
                    'feeGroup': [{'groupId': '7', 'maker': '0.1', 'taker': '0.2'}],
                }
            ),
            'bybit': by({'baseCoin': 'BTC', 'makerFeeRate': '0.1', 'takerFeeRate': '0.2'}),
        }[v]
    )
    assert run(cmd, '') == 0
    if v == 'okx':
        assert api.params()['instFamily'] == ['BTC-USD']
    if v == 'bybit':
        assert api.params()['baseCoin'] == ['BTC']
        assert 'symbol' not in api.params()


def test_okx_books_and_python_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'okx', HOSTS['okx'])
    linear = OKX | {
        'instId': LINEAR,
        'ctType': 'linear',
        'settleCcy': 'USD',
        'instFamily': 'BTC-USD_UM',
        'tickSz': '1',
    }
    wire.reply(ok(OKX, linear), ok(TICKS, USD_TICKS), ok(linear), ok(USD_TICKS))

    async def read() -> None:
        async with create_exchange('okx', product='option') as exchange:
            result = await exchange.market.get_instruments(base='BTC')
            assert result.final['count'] == 2
            item = await exchange.market.get_instrument(LINEAR)
            assert isinstance(item, dm.OptionInstrument)
            assert item.premium_currency == item.strike_currency == 'USD'
            assert item.price_tick == 1
            assert item.option_type == 'call'
            assert item.contract_size == Decimal('0.01')

    asyncio.run(read())
    assert wire.params(-2)['instFamily'] == ['BTC-USD_UM']


def test_naked_short_constraint(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'binance', HOSTS['binance'])
    wire.reply({'optionContracts': [CONTRACT | {'nakedSell': False}], 'optionSymbols': [BINANCE]})
    cmd = (
        order('binance')
        .replace('--side buy', '--side sell')
        .replace('--position-side long', '--position-side short')
    )
    assert run(cmd, '--check') == 3
    assert len(wire.calls) == 1


@pytest.mark.parametrize(
    ('venue', 'name'), [('okx', OK), ('bybit', BY), ('gate', GA), ('binance', BN)]
)
def test_calendar_and_decimal_strike(venue: str, name: str) -> None:
    put = name.replace('50000-C', '0.125-P')
    data = options.series(venue, put)
    assert data.kind == 'put'
    assert data.strike == Decimal('0.125')
    with pytest.raises(ValueError, match='Strike'):
        data.verify(MS, '0.125', 'call')
    with pytest.raises(ValueError, match=r'series|day|month'):
        options.series(venue, name.replace('991225', '991335').replace('25DEC99', '31FEB99'))


@pytest.mark.parametrize(
    ('product', 'symbol'),
    [('coin_futures', 'BTCUSD_991225'), ('coin_perpetual', 'BTCUSD_PERP'), ('option', BN)],
)
def test_binance_contracts_have_no_implicit_unit(
    product: str, symbol: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wire = Wire(monkeypatch, 'binance', HOSTS['binance'])
    assert run('--product ' + product + ' --venue binance capabilities', '') == 0
    assert json.loads(capsys.readouterr().out)['venues']['binance']['unitRequiredForQuantity']
    cmd = (
        order('binance')
        .replace(BN, symbol)
        .replace('--product option', '--product ' + product)
        .replace(' --unit contract', '')
    )
    if product != 'option':
        cmd = cmd.replace('native', 'cross')
    with pytest.raises(SystemExit) as exc:
        run(cmd, '')
    assert exc.value.code == 2
    assert not wire.calls


def test_decimal_strike_search(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wire = Wire(monkeypatch, 'gate', HOSTS['gate'])
    symbol = 'XRP_USDT-20991225-0.25-P'
    wire.reply(
        [
            GATE
            | {'name': symbol, 'underlying': 'XRP_USDT', 'strike_price': '0.25', 'is_call': False}
        ]
    )
    assert run(prefix('gate') + 'market get-instruments --base XRP --search 0.25-P', '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['symbol'] == symbol


@pytest.mark.parametrize('allowed', [False, True])
def test_binance_option_access(
    allowed: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    conn = Wire(monkeypatch, 'binance', 'api.binance.com')
    conn.login()
    conn.reply(
        {
            'enableVanillaOptions': allowed,
            'enableReading': True,
            'enableFutures': not allowed,
            'note': 'PRIVATE',
        }
    )
    assert run(prefix('binance') + 'account get-permissions', '') == 0
    assert '/sapi/v1/account/apiRestrictions?' in conn.calls[0][1]
    assert conn.calls[0][0] == 'GET'
    assert 'signature' in conn.params()
    out = capsys.readouterr()
    assert 'PRIVATE' not in out.out + out.err
    assert 'fake-' not in out.out + out.err
    data = json.loads(out.out)
    assert data['product'] == 'option'
    assert data['scope'] == 'api_key'
    assert data['canRead']
    assert data['canTrade'] is allowed
    assert not data['productEligibilityVerified']


def test_gate_account_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    conn = Wire(monkeypatch, 'gate', HOSTS['gate'])
    conn.login()
    conn.reply(
        {
            'currency': 'USDT',
            'short_enabled': True,
            'mmp_enabled': False,
            'liq_triggered': False,
            'total': 'PRIVATE',
            'user': 42,
        }
    )

    async def read() -> None:
        async with create_exchange('gate', product='option') as adapter:
            result = await adapter.account.get_permissions()
            assert result.code == 0
            data = result.final
            assert data['short_enabled']
            assert not data['mmp_enabled']
            assert data['canRead']
            assert data['canTrade'] is None
            assert 'user' not in data
            assert 'total' not in data

    asyncio.run(read())
    assert conn.calls[0][1].endswith('/options/accounts')


@pytest.mark.parametrize(
    ('venue', 'reply'),
    [
        ('gate', {'currency': 'BTC'}),
        ('gate', {'currency': 'USDT', 'short_enabled': 1}),
        ('binance', {'enableReading': True, 'enableFutures': True}),
        ('binance', {'enableReading': True, 'enableVanillaOptions': 'true'}),
    ],
)
def test_no_inferred_permission(
    venue: str, reply: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = Wire(monkeypatch, venue, 'api.binance.com' if venue == 'binance' else HOSTS['gate'])
    conn.login()
    conn.reply(reply)
    assert run(prefix(venue) + 'account get-permissions', '') == 1


def test_public_option_rates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    conn = Wire(monkeypatch, 'gate', HOSTS['gate'])
    spec(conn, {'maker_fee_rate': '-0.0001', 'taker_fee_rate': '0.0002'})
    assert run(prefix('gate') + 'market get-instrument --symbol ' + GA, '') == 0
    assert json.loads(capsys.readouterr().out)['public_fee_rates'] == {
        'maker': '-0.0001',
        'taker': '0.0002',
    }
    assert 'KEY' not in conn.calls[0][2]
