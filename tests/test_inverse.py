"""Native inverse markets, settlement and reconciliation, independent of linear products."""

import json
from decimal import Decimal

import pytest

from votli import PRODUCTS
from votli.exchanges.binance import coin

from tests import test_bybit as by
from tests import test_gate as ga
from tests import test_htx as ht
from tests import test_kucoin as ku
from tests import test_mexc as mx
from tests.binance_fixtures import product
from tests.helpers import PRODUCT, run
from tests.rest_helpers import Wire


P = '--product coin_perpetual '
MS = 1700000000000
SYMBOLS = {
    'okx': 'BTC-USD-SWAP',
    'kucoin': 'XBTUSDM',
    'binance': 'BTCUSD_PERP',
    'bybit': 'BTCUSD',
    'gate': 'BTC_USD',
    'mexc': 'BTC_USD',
    'htx': 'BTC-USD',
}
HOSTS = {
    'okx': 'openapi.okx.com',
    'kucoin': 'api-futures.kucoin.com',
    'binance': 'dapi.binance.com',
    'bybit': 'api.bybit.com',
    'gate': 'api.gateio.ws',
    'mexc': 'api.mexc.com',
    'htx': 'api.hbdm.com',
}
MX = mx.SPEC | {'symbol': 'BTC_USD', 'quoteCoin': 'USD', 'settleCoin': 'BTC', 'contractSize': 100}
KU = ku.SPEC | {
    'symbol': 'XBTUSDM',
    'quoteCurrency': 'USD',
    'settleCurrency': 'XBT',
    'isInverse': True,
    'multiplier': -1,
}
BY = by.PRODUCT | {
    'symbol': 'BTCUSD',
    'quoteCoin': 'USD',
    'settleCoin': 'BTC',
    'contractType': 'InversePerpetual',
    'lotSizeFilter': {
        'minOrderQty': '1',
        'maxOrderQty': '5000',
        'qtyStep': '1',
        'maxMktOrderQty': '5000',
        'minNotionalValue': '5',
    },
}
GA = ga.PRODUCT | {
    'name': 'BTC_USD',
    'type': 'inverse',
    'order_size_min': '1',
    'enable_decimal': False,
    'quanto_multiplier': '0',
}
OK = PRODUCT | {
    'instId': 'BTC-USD-SWAP',
    'ctType': 'inverse',
    'settleCcy': 'BTC',
    'ctValCcy': 'USD',
    'ctVal': '100',
}
HT = {
    'symbol': 'BTC',
    'contract_code': 'BTC-USD',
    'contract_size': 100,
    'price_tick': 0.1,
    'delivery_time': '',
    'contract_status': 1,
}
BN = product(
    'BTCUSD_PERP',
    pair='BTCUSD',
    baseAsset='BTC',
    quoteAsset='USD',
    contractStatus='TRADING',
    marginAsset='BTC',
    contractSize=100,
    filters=[
        {'filterType': 'LOT_SIZE', 'minQty': '1', 'maxQty': '5000', 'stepSize': '1'},
        {'filterType': 'MARKET_LOT_SIZE', 'minQty': '1', 'maxQty': '2000', 'stepSize': '1'},
        {'filterType': 'PRICE_FILTER', 'tickSize': '0.1', 'minPrice': '1', 'maxPrice': '1000000'},
    ],
)
PRICE = [{'symbol': 'BTCUSD_PERP', 'price': '100', 'time': MS}]
MARK = [{'symbol': 'BTCUSD_PERP', 'markPrice': '101', 'indexPrice': '101', 'time': MS}]
BPOS = {
    'symbol': 'BTCUSD_PERP',
    'positionSide': 'SHORT',
    'positionAmt': '-23',
    'marginType': 'cross',
}


def ok(item: object) -> dict[str, object]:
    return {'code': '0', 'data': [item]}


def inverse(item: object) -> dict[str, object]:
    return by.reply({'category': 'inverse', 'list': [item], 'nextPageCursor': ''})


SPEC = {
    'mexc': mx.good(MX),
    'kucoin': ku.good(KU),
    'binance': {'symbols': [BN]},
    'okx': ok(OK),
    'htx': ht.ok([HT]),
    'gate': GA,
    'bybit': inverse(BY),
}


@pytest.fixture(params=list(SYMBOLS))
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, request.param, HOSTS[request.param])


def prefix(v: str) -> str:
    return P + '--venue ' + v + ' '


def order(v: str) -> str:
    mode = 'native' if v == 'htx' else 'cross'
    extra = ' --leverage 3' if v == 'kucoin' else ''
    return (
        prefix(v)
        + 'trade place-order --symbol '
        + SYMBOLS[v]
        + f' --position-side short --side sell --margin-mode {mode} --unit contract --quantity 10 --order-type limit --price 100'
        + extra
    )


def test_product(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    name = api.venue
    assert PRODUCTS['coin_perpetual'].keys() == SYMBOLS.keys()
    api.reply(SPEC[name])
    assert run(prefix(name) + 'market get-instrument --symbol ' + SYMBOLS[name], '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'coin_perpetual'
    assert result['quantity_unit'] == 'contract'
    assert result['quote'] == result['contract_value_currency'] == 'USD'
    assert result['inverse']
    assert result['settle'] == result['base']
    assert Decimal(result['contract_size']) == (1 if name in ('gate', 'kucoin', 'bybit') else 100)
    with pytest.raises(SystemExit) as error:
        run(prefix(name) + 'account get-balance', '')
    assert error.value.code == 2
    with pytest.raises(SystemExit):
        run(order(name).replace('--unit contract', '--unit base'), '')
    assert len(api.calls) == 1


def test_invalid_spec(api: Wire) -> None:
    bad = {
        'okx': ok(OK | {'ctType': 'linear'}),
        'mexc': mx.good(MX | {'settleCoin': 'USDT'}),
        'htx': ht.ok([HT | {'delivery_time': '1700000000000'}]),
        'kucoin': ku.good(KU | {'multiplier': 1}),
        'bybit': inverse(BY | {'settleCoin': 'USD'}),
        'gate': GA | {'type': 'direct'},
        'binance': {'symbols': [BN | {'marginAsset': 'USD'}]},
    }
    api.reply(bad[api.venue])
    assert run(prefix(api.venue) + 'market get-instrument --symbol ' + SYMBOLS[api.venue], '') != 0


def test_timeout(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    cmd = order(v)
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(SPEC[v])
    if v == 'htx':
        api.reply(ht.TICK, ht.ok([ht.BAR]), ht.ok([HT | {'lever_rate': 3}]))
    elif v == 'okx':
        api.reply(ok({'posMode': 'long_short_mode'}))
    elif v == 'gate':
        api.reply(
            [ga.TICKER | {'contract': 'BTC_USD'}],
            ga.ACCOUNT | {'currency': 'BTC'},
            [ga.POS | {'contract': 'BTC_USD', 'size': '-5'}],
        )
    elif v == 'kucoin':
        api.reply(ku.good(KU), ku.good(ku.MODE), ku.good(ku.MARGIN | {'symbol': 'XBTUSDM'}))
    elif v == 'mexc':
        api.reply(
            mx.good(mx.TICK | {'symbol': 'BTC_USD'}),
            mx.good(1),
            mx.good([mx.LEVEL | {'symbol': 'BTC_USD'}]),
        )
    elif v == 'bybit':
        api.reply(
            inverse(by.TICKER | {'symbol': 'BTCUSD'}),
            by.reply(by.KEY),
            by.reply({'marginMode': 'REGULAR_MARGIN'}),
            inverse(by.POSITION | {'symbol': 'BTCUSD', 'size': '100'}),
        )
    else:
        api.reply(PRICE, MARK, {'canTrade': True}, {'dualSidePosition': True}, [BPOS], SPEC[v])
    api.reply(TimeoutError())
    assert run(cmd) == 6
    assert not api.queue
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'unknown'
    assert f'vt --venue {v} --product coin_perpetual trade get-order --symbol {SYMBOLS[v]}' in str(
        result
    )
    if v == 'gate':
        assert all('/futures/btc/' in c[1] for c in api.calls)
    if v == 'bybit':
        assert api.body()['category'] == 'inverse'
    if v == 'binance':
        assert api.params()['quantity'] == ['10']
        assert api.params()['positionSide'] == ['SHORT']


def test_valuation_and_side(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wire = Wire(monkeypatch, 'bybit', HOSTS['bybit'])
    wire.reply(
        SPEC['bybit'],
        inverse({'symbol': 'BTCUSD', 'openInterest': '100', 'openInterestValue': '0.002'}),
    )
    assert run(prefix('bybit') + 'market get-open-interest --symbol BTCUSD', '') == 0
    data = json.loads(capsys.readouterr().out)['data'][0]
    assert data['baseAmount'] == '0.002'
    assert 'quoteValue' not in data
    wire.reply(SPEC['bybit'], inverse(by.TICKER | {'symbol': 'BTCUSD'}))
    assert run(order('bybit').replace('--quantity 10', '--quantity 1'), '--check') == 1
    assert all('/market/' in c[1] for c in wire.calls)


def test_unsupported_htx_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'htx', HOSTS['htx'])
    cmd = order('htx')
    for bad in (
        cmd.replace('limit --price 100', 'market'),
        cmd + ' --sl 130',
        cmd.replace('native', 'cross'),
    ):
        assert run(bad, '') == 3
    assert run(cmd + ' --sl 130 --sl-limit 140', '') == 0
    assert not wire.calls


def test_binance_coin_only(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    api.login()
    api.reply(
        SPEC['binance'],
        PRICE,
        MARK,
        {'canTrade': True},
        {'dualSidePosition': True},
        [BPOS],
        {'symbols': [BN | {'contractSize': 10}]},
    )
    assert run(order('binance')) == 1
    assert all(i[0] == 'GET' for i in api.calls)
    assert coin.parse(BN).inverse


LIVE = {
    'symbol': 'BTCUSD_PERP',
    'orderId': 12,
    'clientOrderId': 'coin123',
    'status': 'NEW',
    'side': 'SELL',
    'positionSide': 'SHORT',
    'type': 'LIMIT',
    'price': '100',
    'origQty': '10',
    'executedQty': '0',
    'updateTime': MS,
    'closePosition': False,
    'reduceOnly': False,
}
CONFIG = ({'canTrade': True}, {'dualSidePosition': True})


def test_dapi_reads_and_cancel(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wire = Wire(monkeypatch, 'binance', HOSTS['binance'])
    wire.login()
    p = prefix('binance')
    wire.reply([{'asset': 'ETH'}, {'asset': 'BTC', 'balance': '3', 'availableBalance': '2'}])
    assert run(p + 'account get-balance --asset BTC', '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == [
        {'ccy': 'BTC', 'cashBal': '3', 'availBal': '2'}
    ]
    wire.reply(
        [
            BPOS | {'symbol': 'BTCUSD_991231'},
            BPOS | {'entryPrice': '100', 'markPrice': '101', 'unRealizedProfit': '-1'},
        ]
    )
    assert run(p + 'account get-positions --symbol BTCUSD_PERP', '') == 0
    assert wire.params()['pair'] == ['BTCUSD']
    assert len(json.loads(capsys.readouterr().out)['data']) == 1
    wire.reply(
        SPEC['binance'],
        {'symbol': 'BTCUSD_PERP', 'makerCommissionRate': '0', 'takerCommissionRate': '0.002'},
    )
    assert run(p + 'account get-fee-rates --symbol BTCUSD_PERP', '') == 0
    wire.reply(*CONFIG, LIVE, LIVE, [LIVE], [], [], [])
    for cmd in (
        'account get-permissions',
        'trade get-order --symbol BTCUSD_PERP --client-id coin123',
        'trade get-order --symbol BTCUSD_PERP --order-id 12',
        'trade get-open-orders --symbol BTCUSD_PERP',
        'trade get-open-algo-orders --symbol BTCUSD_PERP',
        'trade get-fills --symbol BTCUSD_PERP',
    ):
        assert run(p + cmd, '') == 0
    wire.reply(SPEC['binance'], PRICE, MARK, *CONFIG, LIVE, LIVE | {'status': 'CANCELED'})
    assert run(p + 'trade cancel-order --symbol BTCUSD_PERP --order-ids 12') == 0
    assert wire.calls[-1][0] == 'DELETE'
    assert all('/dapi/' in call[1] for call in wire.calls)
    assert not wire.queue


def test_dapi_reduce_only(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'binance', HOSTS['binance'])
    wire.login()
    monkeypatch.setattr(coin.CoinOrders, 'new_id', staticmethod(lambda: 'coin123'))
    cmd = order('binance').replace('--side sell', '--side buy') + ' --position-mode one-way'
    preflight = (SPEC['binance'], PRICE, MARK, CONFIG[0], {'dualSidePosition': False})
    pos = BPOS | {'positionSide': 'BOTH'}
    for bad in (
        {'positionAmt': '-2'},
        {'positionAmt': '23'},
        {'marginAsset': 'USDT'},
        {'marginType': 'isolated'},
    ):
        wire.reply(*preflight, [pos | bad])
        assert run(cmd) == 1
    assert all(i[0] == 'GET' for i in wire.calls)
    wire.reply(
        *preflight,
        [pos],
        SPEC['binance'],
        LIVE | {'positionSide': 'BOTH', 'side': 'BUY', 'reduceOnly': True},
    )
    assert run(cmd) == 0
    assert wire.params()['reduceOnly'] == ['true']
    assert wire.params()['positionSide'] == ['BOTH']
    assert wire.calls[-1][0] == 'POST'


def test_dapi_limits_at_public_check(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'binance', HOSTS['binance'])
    band = {'filterType': 'PERCENT_PRICE', 'multiplierDown': '0.95', 'multiplierUp': '1.05'}
    filters = BN['filters']
    assert isinstance(filters, list)
    wire.reply({'symbols': [BN | {'filters': [*filters, band]}]}, PRICE, MARK)
    assert run(order('binance').replace('--price 100', '--price 80'), '--check') == 1
    wire.reply(SPEC['binance'], PRICE, MARK)
    assert run(order('binance') + ' --post-only', '--check') == 1
    assert len(wire.calls) == 6


def test_htx_swap_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'htx', HOSTS['htx'])
    wire.login()
    item = HT | {
        'order_id': 12,
        'client_order_id': 123,
        'direction': 'buy',
        'volume': 2,
        'status': 3,
    }
    wire.reply(
        ht.ok([HT | {'margin_available': '5'}]),
        ht.ok([item]),
        ht.ok([item]),
        ht.ok({'orders': [item]}),
        ht.ok(
            {
                'orders': [
                    item
                    | {
                        'status': 2,
                        'order_id_str': '12',
                        'created_at': MS,
                        'trigger_price': 23000,
                        'tpsl_order_type': 'tp',
                    }
                ]
            }
        ),
        ht.v5([item]),
    )
    for cmd in (
        'account get-balance --asset BTC',
        'account get-positions --symbol BTC-USD',
        'trade get-order --symbol BTC-USD --client-id 123',
        'trade get-open-orders --symbol BTC-USD',
        'trade get-open-algo-orders --symbol BTC-USD',
        'trade get-fills --symbol BTC-USD',
    ):
        assert run(prefix('htx') + cmd, '') == 0
    assert wire.body() == {'contract': 'BTC-USD', 'trade_type': 0}
    wire.reply(
        SPEC['htx'],
        ht.ok(
            [
                HT
                | {
                    'open_maker_fee': 0,
                    'open_taker_fee': '0.001',
                    'close_maker_fee': '0.001',
                    'close_taker_fee': '0.002',
                }
            ]
        ),
    )
    assert run(prefix('htx') + 'account get-fee-rates --symbol BTC-USD', '') == 0
    assert not wire.queue
    wire.reply(ht.ok([item | {'contract_code': 'ETH-USD'}]))
    assert run(prefix('htx') + 'trade get-order --symbol BTC-USD --order-id 12', '') == 1
    assert all('/swap-api/' in call[1] for call in wire.calls)


def test_htx_coin_order_and_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'htx', HOSTS['htx'])
    wire.login()
    preflight = (SPEC['htx'], ht.TICK, ht.ok([ht.BAR]))
    close = order('htx').replace('--side sell', '--side buy')

    def account(available: int) -> object:
        return ht.ok(
            [
                HT
                | {
                    'lever_rate': 3,
                    'positions': [HT | {'direction': 'sell', 'available': available}],
                }
            ]
        )

    wire.reply(*preflight, account(9))
    assert run(close) == 1
    assert 'account_position_info' in wire.calls[-1][1]
    wire.reply(*preflight, account(10), ht.ok({'order_id': 12, 'order_id_str': '12'}))
    assert run(close) == 0
    assert wire.body()['offset'] == 'close'
    assert wire.body()['lever_rate'] == 3
    wire.reply(
        *preflight,
        ht.ok([HT | {'status': 3, 'order_id': 12}]),
        ht.ok({'successes': '12', 'errors': []}),
    )
    assert run(prefix('htx') + 'trade cancel-order --symbol BTC-USD --order-ids 12') == 0
    assert wire.body() == {'contract_code': 'BTC-USD', 'order_id': '12'}
    assert not wire.queue
