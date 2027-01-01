"""Check exact dapi strategy payloads. No real keys or live requests."""

import json
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from tests import test_inverse as inv
from tests.binance_fixtures import ALGO
from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_binance_coin_management import ORDER, D, P, S


INFO = {
    'symbols': [
        inv.BN
        | {
            'orderTypes': [
                'LIMIT',
                'MARKET',
                'STOP_MARKET',
                'TAKE_PROFIT_MARKET',
                'STOP',
                'TAKE_PROFIT',
                'TRAILING_STOP_MARKET',
            ]
        }
    ]
}
PRICES = [INFO, inv.PRICE, inv.MARK]
RESERVED = [[inv.BPOS], [], [], [inv.BPOS]]
STOP = P + 'place-algo-order' + S + D + ' --quantity 2 --sl 110 --sl-type mark'
LIMIT = STOP + ' --sl-limit 111'
TRAIL = (
    P
    + 'place-trailing-stop'
    + S
    + D
    + ' --quantity 2 --activation-price 90 --callback-pct 1 --trigger-type mark'
)
OPEN = (
    P
    + 'place-trigger-order'
    + S
    + D
    + ' --side sell --quantity 2 --trigger-type mark --trigger-price 110 --trigger-direction up --order-type market'
)
CURRENT = ALGO | {'symbol': inv.SYMBOLS['binance'], 'quantity': '2', 'triggerPrice': '110'}
REMOVE = P + 'cancel-algo-order' + S + ' --algo-id 456'


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'binance', inv.HOSTS['binance'])
    wire.login()
    monkeypatch.setattr(
        'votli.products.derivatives.trigger.uuid4', lambda: SimpleNamespace(hex='c-456')
    )
    return wire


@pytest.mark.parametrize(
    ('cmd', 'kind', 'extras'),
    [
        (STOP, 'STOP_MARKET', {}),
        (LIMIT, 'STOP', {'timeInForce': 'GTC', 'price': '111'}),
        (TRAIL, 'TRAILING_STOP_MARKET', {'callbackRate': '1', 'activatePrice': '90'}),
        (OPEN, 'TAKE_PROFIT_MARKET', {'side': 'SELL'}),
    ],
)
@pytest.mark.parametrize('timeout', [False, True])
def test_conditional(
    api: Wire,
    cmd: str,
    kind: str,
    extras: dict[str, str],
    timeout: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.reply(
        *PRICES,
        *inv.CONFIG,
        *([[inv.BPOS]] if cmd == OPEN else RESERVED),
        *PRICES,
        TimeoutError() if timeout else CURRENT | {'orderType': kind} | extras,
    )
    assert run(cmd) == (6 if timeout else 0)
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'coin_perpetual'
    assert '--product coin_perpetual trade get-algo-order --symbol BTCUSD_PERP' in result['lookup']
    assert not api.queue
    writes = [(m, urlsplit(u).path) for m, u, _, _ in api.calls if m != 'GET']
    assert writes == [('POST', '/dapi/v1/algoOrder')]
    params = api.params()
    assert params['symbol'] == ['BTCUSD_PERP']
    assert params['workingType'] == ['MARK_PRICE']
    assert params['quantity'] == ['2']
    assert params['type'] == [kind]
    assert 'reduceOnly' not in params
    assert params.get('triggerPrice') == (None if cmd == TRAIL else ['110'])
    assert all(params[k] == [v] for k, v in extras.items())


def test_net_reduce(api: Wire) -> None:
    item = inv.BPOS | {'positionSide': 'BOTH'}
    api.reply(
        *PRICES,
        inv.CONFIG[0],
        {'dualSidePosition': False},
        [item],
        [],
        [],
        [item],
        *PRICES,
        CURRENT | {'positionSide': 'BOTH', 'reduceOnly': True},
    )
    assert run(STOP + ' --position-mode one-way') == 0
    assert api.params()['positionSide'] == ['BOTH']
    assert api.params()['reduceOnly'] == ['true']


@pytest.mark.parametrize(
    'before',
    [
        [[inv.BPOS], [], [CURRENT | {'quantity': '22'}], [inv.BPOS]],
        [[inv.BPOS], [ORDER | {'side': 'BUY', 'origQty': '22'}], [], [inv.BPOS]],
        [[inv.BPOS], [], [], [inv.BPOS | {'positionAmt': '-22'}]],
    ],
)
def test_capacity_drift(api: Wire, before: list[object]) -> None:
    api.reply(*PRICES, *inv.CONFIG, *before)
    assert run(STOP) == 1
    assert all(m == 'GET' for m, _, _, _ in api.calls)


def test_no_synthetic_pair(api: Wire) -> None:
    assert run(STOP + ' --tp 90') == 3
    assert not api.calls


def test_cancellation(api: Wire) -> None:
    api.reply(
        *PRICES,
        *inv.CONFIG,
        CURRENT,
        [CURRENT],
        CURRENT,
        [CURRENT],
        {'algoId': 456, 'clientAlgoId': 'c-456', 'code': '200', 'msg': 'success'},
    )
    assert run(REMOVE) == 0
    assert api.calls[-1][0] == 'DELETE'
    assert urlsplit(api.calls[-1][1]).path == '/dapi/v1/algoOrder'
    assert api.params()['algoId'] == ['456']
    assert sum(m != 'GET' for m, _, _, _ in api.calls) == 1


@pytest.mark.parametrize('cmd', [STOP, TRAIL])
def test_conditional_spec_drift(api: Wire, cmd: str) -> None:
    api.reply(*PRICES, *inv.CONFIG, *RESERVED, {'symbols': [inv.BN | {'contractSize': 10}]})
    assert run(cmd) == 1
    assert not api.queue
    assert all(m == 'GET' for m, _, _, _ in api.calls)


@pytest.mark.parametrize('kind', ['STOP_MARKET', 'TRAILING_STOP_MARKET'])
def test_wrong_strategy_state(api: Wire, kind: str) -> None:
    item = CURRENT | {'orderType': kind}
    api.reply(*PRICES, *inv.CONFIG, item, [item | {'updateTime': 1800000000001}])
    assert run(REMOVE) == 1
    assert all(m == 'GET' for m, _, _, _ in api.calls)
