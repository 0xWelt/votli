"""Dated contracts retain native expiry, collateral and order scope through placement."""

import asyncio
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from votli import PRODUCTS, create_exchange
from votli.products.market.expiry import expiry

from tests import test_bybit as by
from tests import test_htx as ht
from tests import test_inverse as cm
from tests import test_kucoin as ku
from tests.binance_fixtures import product
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


COIN = 'coin_futures'
LINEAR = 'usdt_futures'
DATE = int(datetime(2099, 12, 25, 8, tzinfo=UTC).timestamp() * 1000)
OKX = 'BTC-USD-991225'
BINANCE_COIN = 'BTCUSD_991225'
BINANCE_USDT = 'BTCUSDT_991225'
BYBIT_COIN = 'BTCUSDZ99'
BYBIT_USDT = 'BTCUSDT-25DEC99'
KUCOIN = 'XBTMZ99'
HTX_COIN = 'BTC991225'
HTX_USDT = 'BTC-USDT-991225'
GATE = 'BTC_USDT_20991225'
HT = {'contract_type': 'quarter', 'delivery_date': '20991225', 'delivery_time': str(DATE)}
DATA: dict[str, Row] = {
    OKX: cm.OK
    | {'instId': OKX, 'instType': 'FUTURES', 'instFamily': 'BTC-USD', 'expTime': str(DATE)},
    BINANCE_COIN: cm.BN
    | {'symbol': BINANCE_COIN, 'contractType': 'CURRENT_QUARTER', 'deliveryDate': DATE},
    BINANCE_USDT: product()
    | {'symbol': BINANCE_USDT, 'contractType': 'NEXT_QUARTER', 'deliveryDate': DATE},
    BYBIT_COIN: cm.BY
    | {'symbol': BYBIT_COIN, 'contractType': 'InverseFutures', 'deliveryTime': str(DATE)},
    BYBIT_USDT: by.PRODUCT
    | {'symbol': BYBIT_USDT, 'contractType': 'LinearFutures', 'deliveryTime': str(DATE)},
    KUCOIN: cm.KU | {'symbol': KUCOIN, 'expireDate': DATE, 'settleDate': DATE},
    HTX_COIN: cm.HT | HT | {'contract_code': HTX_COIN},
    HTX_USDT: ht.SPEC
    | HT
    | {
        'contract_code': HTX_USDT,
        'pair': 'BTC-USDT',
        'support_margin_mode': 'cross',
        'business_type': 'futures',
    },
    GATE: {
        'name': GATE,
        'type': 'direct',
        'underlying': 'BTC_USDT',
        'in_delisting': False,
        'expire_time': DATE // 1000,
        'order_size_min': 1,
        'order_size_max': 1000,
        'order_price_round': '0.1',
        'quanto_multiplier': '0.0001',
        'position_size': 45,
    },
}
SYMBOLS = {
    COIN: {
        'okx': OKX,
        'binance': BINANCE_COIN,
        'bybit': BYBIT_COIN,
        'kucoin': KUCOIN,
        'htx': HTX_COIN,
    },
    LINEAR: {'binance': BINANCE_USDT, 'bybit': BYBIT_USDT, 'htx': HTX_USDT, 'gate': GATE},
}
GATE_TICK = {'contract': GATE, 'last': '100', 'mark_price': '101', 'index_price': '100'}
ACCOUNT = {'currency': 'USDT', 'position_mode': 'single', 'in_dual_mode': False}
POSITION = {'contract': GATE, 'leverage': '0', 'mode': 'single', 'size': -14}


def envelope(symbol: str, item: Row) -> object:
    if symbol == OKX:
        return cm.ok(item)
    if symbol in (BINANCE_COIN, BINANCE_USDT):
        return {'symbols': [item]}
    if symbol in (BYBIT_COIN, BYBIT_USDT):
        return cm.inverse(item) if symbol == BYBIT_COIN else by.page(item)
    if symbol == KUCOIN:
        return ku.good(item)
    if symbol in (HTX_COIN, HTX_USDT):
        return ht.ok([item])
    return item


def family(symbol: str) -> str:
    return COIN if symbol in SYMBOLS[COIN].values() else LINEAR


def venue(symbol: str) -> str:
    return next(k for k, v in SYMBOLS[family(symbol)].items() if v == symbol)


def prefix(symbol: str) -> str:
    return f'--venue {venue(symbol)} --product {family(symbol)} '


def order(symbol: str) -> str:
    qty = '0.005 --unit base' if symbol in (BINANCE_USDT, BYBIT_USDT) else '10 --unit contract'
    mode = 'native' if symbol == HTX_COIN else 'cross'
    extra = {GATE: ' --position-mode one-way', KUCOIN: ' --leverage 2'}.get(symbol, '')
    return (
        prefix(symbol)
        + f'trade place-order --symbol {symbol} --position-side short --side sell --margin-mode {mode} --quantity {qty} --order-type limit --price 95000'
        + extra
    )


def intercepted(monkeypatch: pytest.MonkeyPatch, symbol: str) -> Wire:
    key = venue(symbol)
    return Wire(monkeypatch, key, 'fapi.binance.com' if symbol == BINANCE_USDT else cm.HOSTS[key])


@pytest.mark.parametrize('symbol', list(DATA))
def test_instrument(
    symbol: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = intercepted(monkeypatch, symbol)
    api.reply(envelope(symbol, DATA[symbol]))
    assert run(prefix(symbol) + 'market get-instrument --symbol ' + symbol, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['expires_at'] == DATE
    assert data['symbol'] == symbol
    assert data['product'] == family(symbol)
    assert data['trading_status']
    assert data['settle'] == (data['base'] if family(symbol) == COIN else 'USDT')
    assert data['quantity_unit'] == ('base' if symbol in (BINANCE_USDT, BYBIT_USDT) else 'contract')
    if symbol == OKX:
        assert api.params()['instType'] == ['FUTURES']
    if symbol == HTX_USDT:
        assert api.params()['business_type'] == ['futures']
    for op in ('get-funding-rate', 'get-funding-rate-history'):
        assert run(prefix(symbol) + 'market ' + op + ' --symbol ' + symbol, '') == 3
    with pytest.raises(SystemExit):
        run('--venue ' + venue(symbol) + ' market get-instrument --symbol ' + symbol, '')
    assert len(api.calls) == 1


@pytest.mark.parametrize('symbol', list(DATA))
def test_reject_wrong_expiry_and_state(symbol: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = intercepted(monkeypatch, symbol)
    stamp, status = {
        OKX: ('expTime', 'state'),
        BINANCE_COIN: ('deliveryDate', 'contractStatus'),
        BINANCE_USDT: ('deliveryDate', 'status'),
        BYBIT_COIN: ('deliveryTime', 'status'),
        BYBIT_USDT: ('deliveryTime', 'status'),
        KUCOIN: ('expireDate', 'status'),
        HTX_COIN: ('delivery_time', 'contract_status'),
        HTX_USDT: ('delivery_time', 'contract_status'),
        GATE: ('expire_time', 'in_delisting'),
    }[symbol]
    for change in ({stamp: DATE + 32 * 86400000}, {stamp: 0}, {status: 'suspended'}):
        api.reply(envelope(symbol, DATA[symbol] | change))
        assert run(order(symbol), '--check') != 0
    assert len(api.calls) == 3


@pytest.mark.parametrize('symbol', list(DATA))
def test_submit_timeout(
    symbol: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = intercepted(monkeypatch, symbol)
    cmd = order(symbol)
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    data = envelope(symbol, DATA[symbol])
    api.reply(data)
    if symbol == OKX:
        api.reply(cm.ok({'posMode': 'long_short_mode'}))
    if symbol == BINANCE_COIN:
        api.reply(
            [cm.PRICE[0] | {'symbol': BINANCE_COIN}],
            [cm.MARK[0] | {'symbol': BINANCE_COIN}],
            *cm.CONFIG,
            [cm.BPOS | {'symbol': BINANCE_COIN}],
            data,
        )
    if symbol == BINANCE_USDT:
        api.reply(
            {'dualSidePosition': True, 'canTrade': True, 'multiAssetsMargin': False},
            [{'symbol': symbol, 'marginType': 'CROSSED', 'leverage': 4}],
            data,
        )
    if symbol in (BYBIT_COIN, BYBIT_USDT):
        wrap = cm.inverse if symbol == BYBIT_COIN else by.page
        api.reply(
            wrap(by.TICKER | {'symbol': symbol}),
            by.reply(by.KEY),
            by.reply({'marginMode': 'REGULAR_MARGIN'}),
            wrap(by.POSITION | {'symbol': symbol}),
        )
    if symbol == KUCOIN:
        api.reply(data, ku.good(ku.MODE), ku.good(ku.MARGIN | {'symbol': KUCOIN}))
    if symbol in (HTX_USDT, HTX_COIN):
        api.reply(
            ht.TICK,
            ht.ok([ht.BAR]),
            ht.v5(ht.MODE) if symbol == HTX_USDT else ht.ok([{'symbol': 'BTC', 'lever_rate': 2}]),
        )
    if symbol == GATE:
        api.reply([GATE_TICK], ACCOUNT, POSITION)
    api.reply(TimeoutError())
    assert run(cmd) == 6
    assert not api.queue
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'unknown'
    assert (
        f'vt --venue {venue(symbol)} --product {family(symbol)} trade get-order --symbol {symbol}'
        in str(result)
    )
    assert api.calls[-1][0] == 'POST'
    assert sum(c[0] == 'POST' for c in api.calls) == (2 if symbol == HTX_COIN else 1)
    if symbol in (BINANCE_USDT, BINANCE_COIN):
        assert api.params()['symbol'] == [symbol]
        if symbol == BINANCE_USDT:
            assert result['sizeUnit'] == 'BTC'
    if symbol in (BYBIT_COIN, BYBIT_USDT):
        assert api.body()['category'] == ('inverse' if symbol == BYBIT_COIN else 'linear')
    if symbol in (HTX_USDT, HTX_COIN):
        assert api.body()['contract_code'] == symbol
    if symbol == GATE:
        assert all('/delivery/usdt/' in c[1] for c in api.calls)
        assert api.body()['size'] == -10


@pytest.mark.parametrize('p', [COIN, LINEAR])
def test_native_capabilities(p: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run('--product ' + p + ' capabilities', '') == 0
    caps = json.loads(capsys.readouterr().out)['venues']
    assert caps.keys() == SYMBOLS[p].keys() == PRODUCTS[p].keys()
    for value in caps.values():
        assert value['commands']['trade']['place-order']['supported']
        assert 'get-funding-rate' not in value['commands']['market']
        assert 'set-position-mode' not in value['commands']['account']


def test_discovery_does_not_cross_series(monkeypatch: pytest.MonkeyPatch) -> None:
    api = intercepted(monkeypatch, BINANCE_COIN)
    api.reply(
        {'symbols': [cm.BN, DATA[BINANCE_COIN], DATA[BINANCE_COIN] | {'deliveryDate': cm.MS}]}
    )

    async def run_api() -> None:
        async with create_exchange('binance', product='coin_futures') as client:
            result = await client.market.get_instruments(base='BTC')
            assert result.final['count'] == 1
            assert result.final['excluded'] == 2
            assert result.final['product'] == COIN

    asyncio.run(run_api())


def test_expiry_and_calendar() -> None:
    for value, code in [
        (cm.MS, '231114'),
        (DATE, '990229'),
        (DATE, '25JAN99'),
        (DATE, 'U99'),
        (DATE, 'Z98'),
    ]:
        with pytest.raises(ValueError, match=r'expired|day .*range|disagree'):
            expiry(value, code)


def test_htx_never_borrows_other_expiry(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = intercepted(monkeypatch, HTX_COIN)
    api.login()
    target = {'symbol': 'BTC', 'contract_code': HTX_COIN, 'direction': 'sell', 'available': 1}
    wrong = target | {'contract_code': 'BTC990930', 'available': 100}
    positions = [target, wrong]
    api.reply(ht.ok(positions), ht.ok({'orders': positions, 'total_page': 2}))
    assert run(prefix(HTX_COIN) + 'account get-positions --symbol ' + HTX_COIN, '') == 0
    assert api.body() == {'symbol': 'BTC'}
    assert json.loads(capsys.readouterr().out)['data'] == [
        {'contract_code': HTX_COIN, 'direction': 'sell', 'available': 1}
    ]
    assert run(prefix(HTX_COIN) + 'trade get-open-orders --symbol ' + HTX_COIN, '') == 0
    page = json.loads(capsys.readouterr().out)
    assert page['possiblyTruncated']
    assert len(page['data']) == 1
    raw = {'symbol': 'BTC', 'positions': positions, 'lever_rate': 3}
    cmd = order(HTX_COIN).replace('--side sell', '--side buy')
    preflight = (envelope(HTX_COIN, DATA[HTX_COIN]), ht.TICK, ht.ok([ht.BAR]))
    api.reply(*preflight, ht.ok([raw]))
    assert run(cmd) == 1
    assert 'contract_account_position_info' in api.calls[-1][1]
    api.reply(
        *preflight,
        ht.ok([raw | {'positions': [target | {'available': 10}, wrong]}]),
        ht.ok({'order_id': 23}),
    )
    assert run(cmd) == 0
    assert api.body()['contract_code'] == HTX_COIN
    assert 'contract_type' not in api.body()
    assert api.body()['offset'] == 'close'
    api.reply(
        *preflight,
        ht.ok([target | {'order_id': 23, 'status': 3}]),
        ht.ok({'successes': '23', 'errors': []}),
    )
    assert (
        run(prefix(HTX_COIN) + 'trade cancel-order --symbol ' + HTX_COIN + ' --order-ids 23') == 0
    )
    assert api.body() == {'symbol': 'BTC', 'order_id': '23'}


def test_gate_quantity_and_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    api = intercepted(monkeypatch, GATE)
    api.login()
    cmd = order(GATE).replace('--side sell', '--side buy')
    assert run(cmd.replace('one-way', 'hedge'), '') == 3
    assert run(cmd.replace('--side buy', '--side sell') + ' --sl 120000', '') == 3
    assert not api.calls
    api.reply(DATA[GATE], [GATE_TICK], ACCOUNT, POSITION | {'leverage': '3'})
    assert run(cmd) == 1
    assert all(i[0] == 'GET' for i in api.calls)
    from votli.exchanges.gate.trade import GateOrders

    monkeypatch.setattr(GateOrders, 'new_id', staticmethod(lambda: 't-order123'))
    api.reply(
        DATA[GATE],
        [GATE_TICK],
        ACCOUNT,
        POSITION,
        {
            'id': 23,
            'status': 'finished',
            'text': 't-order123',
            'size': 10,
            'contract': GATE,
            'is_reduce_only': True,
        },
    )
    assert run(cmd) == 0
    assert api.body()['size'] == 10
    assert api.body()['reduce_only'] is True
    assert 'X-Gate-Size-Decimal' not in api.calls[-1][2]


def test_delivery_expires_during_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    from votli.products.market import expiry as times

    api = intercepted(monkeypatch, OKX)
    api.login()
    api.reply(envelope(OKX, DATA[OKX]), cm.ok({'posMode': 'long_short_mode'}))
    monkeypatch.setattr(
        times.time, 'time_ns', lambda: (DATE if len(api.calls) > 1 else DATE - 1) * 1000000
    )
    assert run(order(OKX)) == 1
    assert all(call[0] == 'GET' for call in api.calls)
    assert len(api.calls) == 2


def test_htx_unsupported_margin(monkeypatch: pytest.MonkeyPatch) -> None:
    api = intercepted(monkeypatch, HTX_USDT)
    assert run(order(HTX_USDT).replace('cross', 'isolated'), '') == 3
    assert not api.calls
    api.reply(ht.ok([DATA[HTX_USDT] | {'support_margin_mode': 'isolated'}]))
    assert run(order(HTX_USDT), '--check') == 1


def test_htx_settlement_and_fills(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = intercepted(monkeypatch, HTX_COIN)
    api.login()
    api.reply(ht.ok([{'symbol': 'BTC', 'margin_available': '1.2'}]))
    assert run(prefix(HTX_COIN) + 'account get-balance --asset BTC', '') == 0
    assert api.body() == {'symbol': 'BTC'}
    capsys.readouterr()
    api.reply(
        envelope(HTX_COIN, DATA[HTX_COIN]),
        ht.ok(
            [
                {
                    'symbol': 'BTC',
                    'open_maker_fee': '0.001',
                    'open_taker_fee': '0.002',
                    'close_maker_fee': '0.003',
                    'close_taker_fee': '0.004',
                }
            ]
        ),
    )
    assert run(prefix(HTX_COIN) + 'account get-fee-rates --symbol ' + HTX_COIN, '') == 0
    assert json.loads(capsys.readouterr().out)['scope'] == 'family'
    api.reply(
        ht.v5(
            [{'contract_code': HTX_COIN, 'symbol': 'BTC', 'trade_volume': 3, 'order_id_str': '12'}]
        )
    )
    assert run(prefix(HTX_COIN) + 'trade get-fills --symbol ' + HTX_COIN, '') == 0
    assert api.body() == {'symbol': 'BTC', 'contract': HTX_COIN, 'trade_type': 0}
    api.reply(ht.v5([{'contract_code': 'BTC990930', 'symbol': 'BTC'}]))
    assert run(prefix(HTX_COIN) + 'trade get-fills --symbol ' + HTX_COIN, '') == 1


def test_gate_delivery_market_scope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = intercepted(monkeypatch, GATE)
    api.reply([DATA[GATE], DATA[GATE] | {'in_delisting': True}])
    assert run(prefix(GATE) + 'market get-instruments', '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 1
    api.reply(DATA[GATE], DATA[GATE])
    assert run(prefix(GATE) + 'market get-open-interest --symbol ' + GATE, '') == 0
    obs = json.loads(capsys.readouterr().out)['data'][0]
    assert obs['scope'] == 'long_positions'
    assert obs['openInterest'] == '45'
    api.reply(DATA[GATE], [{'t': 1700000000, 'o': '13', 'h': '14', 'l': '10', 'c': '12', 'v': 8}])
    assert run(prefix(GATE) + 'market get-candles --symbol ' + GATE, '') == 0
    bar = json.loads(capsys.readouterr().out)['data'][0]
    assert bar['volume'] == '8'
    assert bar['quoteVolume'] is None
    assert all('/delivery/usdt/' in item[1] for item in api.calls)


def test_okx_futures_private_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    api = intercepted(monkeypatch, OKX)
    api.login()
    api.reply(cm.ok({'instId': OKX, 'instType': 'FUTURES', 'ordId': '1'}))
    assert run(prefix(OKX) + 'trade get-fills --symbol ' + OKX, '') == 0
    assert api.params()['instType'] == ['FUTURES']
    api.reply(cm.ok({'instId': OKX, 'instType': 'SWAP', 'ordId': '1'}))
    assert run(prefix(OKX) + 'trade get-order --symbol ' + OKX + ' --order-id 1', '') == 1
    api.reply(
        envelope(OKX, DATA[OKX]),
        cm.ok(
            {
                'instType': 'FUTURES',
                'feeGroup': [{'groupId': '1', 'maker': '0.001', 'taker': '-0.002'}],
            }
        ),
    )
    assert run(prefix(OKX) + 'account get-fee-rates --symbol ' + OKX, '') == 0
    assert api.params()['instType'] == ['FUTURES']
    assert api.params()['instFamily'] == ['BTC-USD']


@pytest.mark.parametrize('case', ['delivery', 'perpetual', 'wrong_currency', 'missing_taker'])
def test_gate_delivery_rates(
    case: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    conn = intercepted(monkeypatch, GATE)
    conn.login()
    rates = {'delivery_maker_fee': '-0.0001', 'delivery_taker_fee': '0.0002'}
    extras = {
        'delivery': rates,
        'perpetual': {},
        'wrong_currency': rates | {'settle': 'btc'},
        'missing_taker': {'delivery_maker_fee': '0.001'},
    }
    conn.reply(
        DATA[GATE], {'futures_maker_fee': '0.01', 'futures_taker_fee': '0.03'} | extras[case]
    )
    assert run(prefix(GATE) + 'account get-fee-rates --symbol ' + GATE, '') == (
        0 if case == 'delivery' else 1
    )
    assert conn.calls[-1][1].endswith('/wallet/fee?settle=usdt')
    assert conn.calls[-1][2]['KEY'] == 'fake-key'
    if case == 'delivery':
        result = json.loads(capsys.readouterr().out)
        assert result['scope'] == 'settlement'
        assert result['settlement'] == 'USDT'
        assert result['data'] == [{'maker': '-0.0001', 'taker': '0.0002'}]
