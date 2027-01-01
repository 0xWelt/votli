"""The same public market commands preserve quote currencies across option books."""

import json
from typing import TYPE_CHECKING

from tests.fixtures import options as opt
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest


api = opt.api
MS = opt.NOW
GATE = {
    'name': opt.GA,
    'position_size': 6,
    'index_price': '50000',
    'mark_price': '300',
    'last_price': '305',
}
BYBIT = {
    'symbol': opt.BY,
    'openInterest': '6',
    'indexPrice': '50000',
    'markPrice': '300',
    'lastPrice': '305',
}
BINANCE = {
    'symbol': opt.BN,
    'markPrice': '300',
    'lastPrice': '305',
    'sumOpenInterest': '6',
    'timestamp': MS,
}
OKX = {
    'instId': opt.OK,
    'instType': 'OPTION',
    'markPx': '0.01',
    'oi': '6',
    'last': '0.01',
    'ts': str(MS),
}


def fetch(
    wire: Wire, cap: pytest.CaptureFixture[str], action: str, data: object
) -> dict[str, object]:
    opt.spec(wire)
    wire.reply(data)
    assert (
        run(
            opt.prefix(wire.venue) + 'market ' + action + ' --symbol ' + opt.SYMBOLS[wire.venue], ''
        )
        == 0
    )
    output = json.loads(cap.readouterr().out)
    assert output['product'] == 'option'
    assert output['optionType'] == 'call'
    assert not wire.queue
    return output


def test_prices_and_interest(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    native = {'okx': opt.ok(OKX), 'binance': [BINANCE], 'gate': [GATE], 'bybit': opt.by(BYBIT)}[v]
    premium = 'BTC' if v == 'okx' else 'USDT'
    for action in ('get-ticker', 'get-mark-price'):
        assert fetch(api, capsys, action, native)['priceCurrency'] == premium
    index = {
        'okx': opt.ok({'instId': 'BTC-USD', 'idxPx': '50000', 'ts': str(MS)}),
        'binance': {'indexPrice': '50000', 'time': MS},
    }.get(v, native)
    obs = fetch(api, capsys, 'get-index-price', index)
    assert obs['priceCurrency'] == ('USD' if v == 'okx' else 'USDT')
    if v == 'okx':
        assert api.params()['instId'] == ['BTC-USD']
    oi = fetch(api, capsys, 'get-open-interest', native)
    data = oi['data']
    assert isinstance(data, list)
    assert data[0]['openInterest'] == '6'
    if v == 'binance':
        assert api.params() == {'underlyingAsset': ['BTC'], 'expiration': ['991225']}


def test_order_book(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    bids = [['0.1', '1']]
    asks = [['0.2', '2']]
    v = api.venue
    data = {
        'okx': opt.ok({'bids': bids, 'asks': asks, 'ts': MS}),
        'binance': {'bids': bids, 'asks': asks, 'T': MS, 'lastUpdateId': 2},
        'bybit': opt.reply({'s': opt.BY, 'a': asks, 'b': bids, 'ts': MS, 'u': 4}),
        'gate': {
            'update': 1700000000,
            'id': 2,
            'bids': [{'s': 1, 'p': '0.1'}],
            'asks': [{'s': 2, 'p': '0.2'}],
        },
    }[v]
    result = fetch(api, capsys, 'get-order-book', data)
    assert result['bids'] == [{'price': '0.1', 'quantity': '1'}]
    if v == 'binance':
        assert api.params()['limit'] == ['10']
        assert result['limit'] == 5
        assert result['nativeDepth'] == 10


def test_prints(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    data = {
        'okx': opt.ok(OKX | {'tradeId': '123', 'side': 'sell', 'px': '0.1', 'sz': '1'}),
        'binance': [
            BINANCE | {'tradeId': 123, 'side': -1, 'price': '300', 'qty': '-1', 'time': MS}
        ],
        'bybit': opt.by(
            BYBIT | {'execId': '123', 'side': 'Sell', 'price': '300', 'size': '1', 'time': MS}
        ),
        'gate': [
            {'contract': opt.GA, 'id': 123, 'size': -1, 'price': '300', 'create_time': MS // 1000}
        ],
    }[api.venue]
    trades = fetch(api, capsys, 'get-recent-trades', data)['data']
    assert isinstance(trades, list)
    assert trades[0]['takerSide'] == 'sell'
    assert trades[0]['quantity'] == '1'


def test_option_candles(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    if api.venue == 'bybit':
        assert run(opt.prefix('bybit') + 'market get-candles --symbol ' + opt.BY, '') == 3
        assert not api.calls
        return
    data = {
        'okx': opt.ok([str(MS), '4', '6', '2', '3', '5', '0.05', '10', '1']),
        'binance': [[MS, '4', '6', '2', '3', '5', MS + 1, '10']],
        'gate': [{'t': MS // 1000, 'o': '4', 'h': '6', 'l': '2', 'c': '3', 'v': 5}],
    }[api.venue]
    candles = fetch(api, capsys, 'get-candles', data)['data']
    assert isinstance(candles, list)
    assert candles[0]['volume'] == '5'
    if api.venue == 'gate':
        assert candles[0]['quoteVolume'] is None
        assert 'from' in api.params()
        assert 'to' in api.params()
        fetch(api, capsys, 'get-candles --start-time 1704067200000 --end-time 1704070800000', [])
        assert api.params()['from'] == ['1704067200']
        assert api.params()['to'] == ['1704070799']


def test_bad_band_or_permission_stops_before_write(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'okx', opt.HOSTS['okx'])
    wire.reply(
        opt.ok(opt.OKX),
        opt.ok(opt.TICKS | {'tickBand': [{'minPx': '0.01', 'maxPx': '0.02', 'tickSz': '0.0001'}]}),
    )
    assert run(opt.order('okx'), '--check') == 1
    wire = Wire(monkeypatch, 'bybit', opt.HOSTS['bybit'])
    wire.login()
    opt.spec(wire)
    wire.reply(
        opt.reply({'readOnly': 0, 'permissions': {'Options': [], 'ContractTrade': ['Order']}})
    )
    assert run(opt.order('bybit')) == 1
    assert not wire.queue
    assert all(c[0] == 'GET' for c in wire.calls)


def test_limits_and_policies(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    cmd = opt.order(v)
    opt.spec(api)
    assert (
        run(
            cmd.split('--quantity')[0]
            + ' --quantity 10001 --unit '
            + ('base' if v == 'bybit' else 'contract'),
            '--check',
        )
        == 1
    )
    capsys.readouterr()
    if v in ('gate', 'bybit'):
        market = (
            cmd.split('--order-type')[0]
            + ' --order-type market --quantity 1 --unit '
            + ('base' if v == 'bybit' else 'contract')
        )
        assert run(market, '') == 0
        data = json.loads(capsys.readouterr().out)['nativeOrder']
        if v == 'gate':
            assert data['price'] == '0'
            assert data['tif'] == 'ioc'
            assert run(cmd + ' --time-in-force fok', '') == 3
            assert json.loads(capsys.readouterr().out)['error']['code'] == 'unsupported'
        else:
            assert 'price' not in data
            assert data['orderType'] == 'Market'
    assert run(cmd + ' --post-only', '') == 0
    order = json.loads(capsys.readouterr().out)['nativeOrder']
    key, expected = {
        'okx': ('ordType', 'post_only'),
        'gate': ('tif', 'poc'),
        'binance': ('post_only', 'true'),
        'bybit': ('timeInForce', 'PostOnly'),
    }[v]
    assert order[key] == expected
