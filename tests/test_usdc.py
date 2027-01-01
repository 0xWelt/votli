"""Keep cash, USDT and USDC lookups distinct even within a single process."""

import asyncio
import json

import pytest

from votli import PRODUCTS, create_exchange
from votli.cex.orders import Orders

from tests import test_bitget as bg
from tests import test_bybit as by
from tests import test_kucoin as ku
from tests import test_mexc as mx
from tests.binance_fixtures import product
from tests.helpers import run
from tests.rest_helpers import Wire


P = '--product usdc_perpetual '
HOSTS = {
    'binance': 'fapi.binance.com',
    'bybit': 'api.bybit.com',
    'bitget': 'api.bitget.com',
    'mexc': 'api.mexc.com',
    'kucoin': 'api-futures.kucoin.com',
}
SYMBOLS = {
    'binance': 'BTCUSDC',
    'bybit': 'BTCPERP',
    'bitget': 'BTCPERP',
    'mexc': 'BTC_USDC',
    'kucoin': 'XBTUSDCM',
}
USDT = {
    'binance': 'BTCUSDT',
    'bybit': 'BTCUSDT',
    'bitget': 'BTCUSDT',
    'mexc': 'BTC_USDT',
    'kucoin': 'XBTUSDTM',
}
MB = mx.SPEC | {'symbol': 'BTC_USDC', 'quoteCoin': 'USDC', 'settleCoin': 'USDC'}
KC = ku.SPEC | {
    'symbol': 'XBTUSDCM',
    'quoteCurrency': 'USDC',
    'settleCurrency': 'USDC',
    'lastTradePrice': 100000,
    'markPrice': 100000,
}
BP = by.PRODUCT | {'symbol': 'BTCPERP', 'quoteCoin': 'USDC', 'settleCoin': 'USDC'}
BG = bg.PRODUCT | {'symbol': 'BTCPERP', 'quoteCoin': 'USDC', 'supportMarginCoins': ['USDC']}
BN = product('BTCUSDC', quoteAsset='USDC', marginAsset='USDC')
DATA = {
    'binance': {'symbols': [BN]},
    'mexc': mx.good(MB),
    'kucoin': ku.good(KC),
    'bybit': by.page(BP),
    'bitget': bg.reply([BG]),
}
CONTRACT = {'kucoin', 'mexc'}


@pytest.fixture(params=list(HOSTS))
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: 'order1'))
    return Wire(monkeypatch, request.param, HOSTS[request.param])


def prefix(v: str) -> str:
    return P + '--venue ' + v + ' '


def test_discovery(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(P + 'capabilities', '') == 0
    caps = json.loads(capsys.readouterr().out)
    assert caps['defaultVenue'] is None
    assert caps['venues'].keys() == PRODUCTS['usdc_perpetual'].keys()
    venues = {k: v for k, v in caps['venues'].items() if v['kind'] == 'cex'}
    assert venues.keys() == SYMBOLS.keys()
    for name, info in venues.items():
        assert info['nativeUnit'] == ('contract' if name in CONTRACT else 'base')
        assert info['commands']['trade']['place-order']['supported'] is True
        assert info['commands']['account']['set-position-mode']['supported'] is False
    assert run(P + '--venue okx account get-balance', '') == 3


def test_pair_identity(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    name = api.venue
    api.reply(DATA[name])
    assert run(prefix(name) + 'market get-instrument --symbol ' + SYMBOLS[name], '') == 0
    actual = json.loads(capsys.readouterr().out)
    assert actual['quote'] == actual['settle'] == 'USDC'
    assert actual['product'] == 'usdc_perpetual'
    for command in (
        '--venue ' + name + ' market get-instrument --symbol ' + SYMBOLS[name],
        prefix(name) + 'market get-instrument --symbol ' + USDT[name],
    ):
        with pytest.raises(SystemExit) as exc:
            run(command, '')
        assert exc.value.code == 2
    assert len(api.calls) == 1


def test_mismatched_settlement(api: Wire) -> None:
    api.reply(
        {
            'mexc': mx.good(MB | {'settleCoin': 'USDT'}),
            'kucoin': ku.good(KC | {'settleCurrency': 'USDT'}),
            'bybit': by.page(BP | {'settleCoin': 'USDT'}),
            'bitget': bg.reply([BG | {'supportMarginCoins': ['USDT']}]),
            'binance': {'symbols': [BN | {'marginAsset': 'USDT'}]},
        }[api.venue]
    )
    assert run(prefix(api.venue) + 'market get-instrument --symbol ' + SYMBOLS[api.venue], '') != 0
    assert len(api.calls) == 1


def test_private_reads(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    name = api.venue
    api.login()
    amounts = [{'asset': v, 'balance': '4', 'availableBalance': '3'} for v in ('USDT', 'USDC')]
    api.reply(
        {
            'binance': amounts,
            'mexc': mx.good([{'currency': 'USDT'}, {'currency': 'USDC'}]),
            'kucoin': ku.good({'currency': 'USDC'}),
            'bitget': bg.reply([{'marginCoin': 'USDT'}, {'marginCoin': 'USDC'}]),
            'bybit': by.reply(
                {'list': [{'accountType': 'UNIFIED', 'coin': [{'coin': 'USDT'}, {'coin': 'USDC'}]}]}
            ),
        }[name]
    )
    assert run(prefix(name) + 'account get-balance', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert 'USDT' not in str(result['data'])
    assert 'USDC' in str(result['data'])
    if name == 'bitget':
        assert api.params()['productType'] == ['USDC-FUTURES']


def test_timeout_keeps_product(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    venue = api.venue
    symbol = SYMBOLS[venue]
    qty = '1 --unit contract' if venue in CONTRACT else '0.005 --unit base'
    cmd = (
        prefix(venue)
        + f'trade place-order --symbol {symbol} --side sell --position-side short --margin-mode cross --order-type limit --quantity {qty} --price 95000'
    )
    if venue == 'kucoin':
        cmd += ' --leverage 2'
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(DATA[venue])
    if venue == 'binance':
        api.reply(
            {'dualSidePosition': True, 'canTrade': True, 'multiAssetsMargin': False},
            [{'symbol': symbol, 'marginType': 'CROSSED', 'leverage': 4}],
            DATA[venue],
        )
    if venue == 'bitget':
        api.reply(
            bg.reply([bg.TICKER | {'symbol': symbol}]),
            bg.reply(bg.KEY),
            bg.reply(bg.ACCOUNT | {'marginCoin': 'USDC'}),
        )
    if venue == 'bybit':
        api.reply(
            by.page(by.TICKER | {'symbol': symbol}),
            by.reply(by.KEY),
            by.reply({'marginMode': 'REGULAR_MARGIN'}),
            by.page(by.POSITION | {'symbol': symbol}),
        )
    if venue == 'mexc':
        api.reply(
            mx.good(mx.TICK | {'symbol': symbol}),
            mx.good(1),
            mx.good([mx.LEVEL | {'symbol': symbol}]),
        )
    if venue == 'kucoin':
        api.reply(ku.good(KC), ku.good(ku.MODE), ku.good(ku.MARGIN | {'symbol': symbol}))
    api.reply(TimeoutError())
    assert run(cmd) == 6
    assert [i[0] for i in api.calls if i[0] != 'GET'] == ['POST']
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'usdc_perpetual'
    assert result['status'] == 'unknown'
    assert f'vt --venue {venue} --product usdc_perpetual trade get-order --symbol {symbol}' in str(
        result
    )
    if venue == 'bitget':
        assert api.body()['marginCoin'] == 'USDC'
        assert api.body()['productType'] == 'USDC-FUTURES'


def test_independent_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'bybit', HOSTS['bybit'])
    wire.reply(by.page(BP), by.page(by.PRODUCT))

    async def check() -> None:
        async with (
            create_exchange('bybit') as t,
            create_exchange('bybit', product='usdc_perpetual') as c,
        ):
            assert (await c.market.get_instrument('BTCPERP')).settle == 'USDC'
            assert (await t.market.get_instrument('BTCUSDT')).settle == 'USDT'

    asyncio.run(check())


@pytest.mark.parametrize('venue', ['bitget', 'bybit'])
@pytest.mark.parametrize(
    ('op', 'key'),
    [
        ('trade get-fill-history', 'fillList'),
        ('account get-position-history', 'list'),
        ('account get-bills', 'bills'),
    ],
)
def test_usdc_linear_history(
    venue: str,
    op: str,
    key: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = Wire(monkeypatch, venue, HOSTS[venue])
    client.login()
    symbol = SYMBOLS[venue]
    item: dict[str, object] = {
        'symbol': symbol,
        'category': 'linear',
        'currency': 'USDC',
        'coin': 'USDC',
        'marginCoin': 'usdc',
        'settleCoin': 'USDC',
        'private': 'omit',
    }
    data = [item]
    if key == 'bills':
        data.extend([item | {'symbol': 'OTHERPERP'}, item | {'coin': 'USDT', 'currency': 'USDT'}])
    if venue == 'bybit':
        client.reply(by.page(*data, cursor='follow%3Aup'), by.page())
    else:
        client.reply(bg.reply({key: data}))
    assert run(prefix(venue) + op + ' --symbol ' + symbol, '') == 0
    out = capsys.readouterr().out
    assert 'omit' not in out
    result = json.loads(out)
    assert result['product'] == 'usdc_perpetual'
    assert result['settle'] == 'USDC'
    assert [entry['symbol'] for entry in result['data']] == [symbol]
    if key == 'list':
        assert result['historyKind'] == ('closed_pnl' if venue == 'bybit' else 'position_history')
    if venue == 'bybit':
        assert client.params()['category'] == ['linear']
        assert client.params()['cursor'] == ['follow:up']
    else:
        assert client.params()['productType'] == ['USDC-FUTURES']
    if key == 'bills':
        assert client.params()['coin' if venue == 'bitget' else 'currency'] == ['USDC']
    else:
        assert client.params()['symbol'] == [symbol]


@pytest.mark.parametrize('venue', ['bitget', 'bybit'])
def test_linear_history_rejects_other_products(venue: str, monkeypatch: pytest.MonkeyPatch) -> None:
    client = Wire(monkeypatch, venue, HOSTS[venue])
    client.login()
    symbol = SYMBOLS[venue]
    for change in (
        {'symbol': 'BTCUSDT'},
        {'marginCoin': 'USDT', 'settleCoin': 'USDT'},
        {'category': 'inverse', 'productType': 'COIN-FUTURES'},
    ):
        record = {'symbol': symbol} | change
        client.reply(bg.reply({'fillList': [record]}) if venue == 'bitget' else by.page({**record}))
        assert run(prefix(venue) + 'trade get-fill-history --symbol ' + symbol, '') == 1


@pytest.mark.parametrize('venue', ['bitget', 'bybit'])
def test_repeated_usdc_fill(venue: str, monkeypatch: pytest.MonkeyPatch) -> None:
    client = Wire(monkeypatch, venue, HOSTS[venue])
    client.login()
    symbol = SYMBOLS[venue]
    item: dict[str, object] = {'symbol': symbol, 'tradeId': '1', 'execId': '1', 'orderId': 'aa'}
    if venue == 'bybit':
        client.reply(by.page(item, cursor='next'), by.page(item))
    else:
        client.reply(bg.reply({'fillList': [item, item]}))
    assert run(prefix(venue) + 'trade get-fill-history --symbol ' + symbol, '') == 1
