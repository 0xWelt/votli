"""Binance signed order windows, cancellation retention and fail-closed pagination."""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from votli import Binance
from votli.exchanges.binance import history
from votli.products import order_history

from tests.binance_fixtures import ALGO, BILL, FILL, ORDER, STAMP
from tests.helpers import run
from tests.public import HOSTS
from tests.rest_helpers import Wire


END = STAMP + 1
START = END - 7 * 86_400_000
COMMAND = '--venue binance trade get-order-history --symbol BTCUSDT'
ACTIVE = ORDER | {'time': STAMP, 'debug': 'DO_NOT_EXPORT'}
CANCELED = ACTIVE | {'orderId': 122, 'time': START, 'status': 'CANCELED', 'executedQty': '0.002'}


@pytest.fixture
def binance(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    api.login()
    monkeypatch.setattr(order_history.time, 'time_ns', lambda: END * 1_000_000)
    monkeypatch.setattr(history, 'PAGE', 2)
    monkeypatch.setattr(history, 'sleep', AsyncMock())
    return api


def test_split_window(binance: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    binance.reply([ACTIVE, CANCELED], [CANCELED], [ACTIVE])
    assert run(COMMAND + ' --export-dir .', '') == 0
    output = json.loads(capsys.readouterr().out)
    export = Path(output['file'])
    assert 'DO_NOT_EXPORT' not in export.read_text()
    report = json.loads(export.read_text())
    assert report['action'] == 'get_order_history'
    assert report['source'] == '/fapi/v1/allOrders'
    assert report['scope'] == 'active_and_closed'
    assert report['kind'] == 'orders'
    assert report['quantityUnit'] == 'base'
    assert report['warning']
    assert (report['startMs'], report['endMs']) == (START, END)
    assert report['count'] == 2
    assert [(v['ordId'], v['state'], v['accFillSz']) for v in report['data']] == [
        ('123', 'live', '0'),
        ('122', 'canceled', '0.002'),
    ]
    assert report['data'][1]['nativeState'] == 'CANCELED'
    middle = (START + END - 1) // 2
    for i, (lo, hi) in enumerate([(START, END - 1), (START, middle), (middle + 1, END - 1)]):
        method, url, headers, _ = binance.calls[i]
        assert method == 'GET'
        assert '/fapi/v1/allOrders?' in url
        assert 'X-MBX-APIKEY' in headers
        params = binance.params(i)
        assert params['symbol'] == ['BTCUSDT']
        assert params['startTime'] == [str(lo)]
        assert params['endTime'] == [str(hi)]
        assert params['limit'] == ['2']


def test_empty(binance: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    binance.reply([])

    async def check() -> None:
        async with Binance() as exchange:
            result = await exchange.trade.get_order_history(symbol='BTCUSDT')
        assert result.code == 0
        assert result.final['count'] == 0
        assert result.final['data'] == []
        assert result.final['warning']

    asyncio.run(check())


@pytest.mark.parametrize(
    'changes',
    [
        {'symbol': 'ETHUSDT'},
        {'orderId': 0},
        {'status': 'FILLED'},
        {'status': 'PARTIALLY_FILLED'},
        {'executedQty': '0.004'},
        {'time': START - 1},
        {'time': END},
        {'updateTime': STAMP - 1},
    ],
)
def test_invalid_order(binance: Wire, changes: dict[str, object]) -> None:
    binance.reply([ACTIVE | changes])
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


def test_changed_order(binance: Wire) -> None:
    binance.reply([ACTIVE, CANCELED], [CANCELED], [ACTIVE | {'status': 'EXPIRED'}])
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


@pytest.mark.parametrize(
    ('status', 'done', 'state'),
    [
        ('FILLED', '0.005', 'filled'),
        ('PARTIALLY_FILLED', '0.001', 'partially_filled'),
        ('EXPIRED', '0', 'expired'),
        ('CANCELED', '0', 'canceled'),
    ],
)
def test_native_state(
    binance: Wire, capsys: pytest.CaptureFixture[str], status: str, done: str, state: str
) -> None:
    binance.reply([ACTIVE | {'status': status, 'executedQty': done}])
    assert run(COMMAND, '') == 0
    result = json.loads(capsys.readouterr().out)
    (entry,) = result['data']
    assert (entry['nativeState'], entry['state']) == (status, state)
    assert entry['cTime'] == str(STAMP)
    assert entry['uTime'] == str(STAMP)
    assert entry['sz'] == '0.005'
    assert entry['accFillSz'] == done
    assert len(binance.calls) == 1


def test_duplicate_order(binance: Wire) -> None:
    binance.reply([ACTIVE, ACTIVE])
    assert run(COMMAND, '') == 1
    assert len(binance.calls) == 1


STRATEGIES = '--venue binance trade get-algo-order-history --symbol BTCUSDT'
CONDITION = ALGO | {'createTime': START, 'triggerTime': 0, 'private': 'omit'}


def test_strategy_pages(binance: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    triggered = CONDITION | {
        'algoId': 567,
        'createTime': STAMP,
        'triggerTime': STAMP,
        'algoStatus': 'TRIGGERED',
        'actualOrderId': '123',
        'actualQty': '0',
    }
    binance.reply([CONDITION, triggered], [CONDITION], [triggered])
    assert run(STRATEGIES + ' --export-dir .', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['action'] == 'get_algo_order_history'
    assert result['kind'] == 'algo_orders'
    assert result['source'] == '/fapi/v1/allAlgoOrders'
    assert result['scope'] == 'active_and_closed'
    assert result['count'] == 2
    assert result['warning']
    content = Path(result['file']).read_text()
    assert 'omit' not in content
    linked, active = json.loads(content)['data']
    assert linked['nativeState'] == 'TRIGGERED'
    assert linked['state'] == 'triggered'
    assert linked['triggerTime'] == str(STAMP)
    assert linked['actualOrdId'] == '123'
    assert linked['algoId'] == '567'
    assert 'ordId' not in linked
    assert 'accFillSz' not in linked
    assert linked['orderLookups'] == [
        'vt --venue binance trade get-order --symbol BTCUSDT --order-id 123'
    ]
    assert active['orderLookups'] == []
    assert 'triggerTime' not in active
    assert len(binance.calls) == 3
    for i, (method, url, *_) in enumerate(binance.calls):
        assert method == 'GET'
        assert result['source'] + '?' in url
        assert binance.params(i)['symbol'] == ['BTCUSDT']
        assert 'algoId' not in binance.params(i)


@pytest.mark.parametrize(
    ('status', 'child'), [('CANCELED', 0), ('EXPIRED', None), ('FINISHED', '0'), ('TRIGGERED', '')]
)
def test_absent_child(
    binance: Wire, capsys: pytest.CaptureFixture[str], status: str, child: object
) -> None:
    binance.reply([CONDITION | {'algoStatus': status, 'actualOrderId': child}])
    assert run(STRATEGIES, '') == 0
    (entry,) = json.loads(capsys.readouterr().out)['data']
    assert entry['nativeState'] == status
    assert entry['orderLookups'] == []
    assert 'actualOrdId' not in entry


@pytest.mark.parametrize(
    'change',
    [
        {'symbol': 'BTCUSDC'},
        {'actualOrderId': '123 --submit'},
        {'algoId': 0},
        {'algoStatus': 'FILLED'},
        {'algoType': 'OTHER'},
        {'triggerTime': False},
        {'triggerTime': START - 1},
        {'createTime': END},
        {'createTime': START - 1},
        {'updateTime': START - 1},
    ],
)
def test_malformed_strategy(binance: Wire, change: dict[str, object]) -> None:
    binance.reply([CONDITION | change])
    assert run(STRATEGIES + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_duplicate_strategy(binance: Wire) -> None:
    binance.reply([CONDITION, CONDITION])
    assert run(STRATEGIES, '') == 1
    assert len(binance.calls) == 1


USDC = '--venue binance --product usdc_perpetual '


@pytest.mark.parametrize(
    ('command', 'path'),
    [
        ('trade get-fill-history', 'userTrades'),
        ('trade get-order-history', 'allOrders'),
        ('account get-bills', 'income'),
        ('trade get-algo-order-history', 'allAlgoOrders'),
    ],
)
@pytest.mark.parametrize(
    ('prefix', 'symbol', 'settle'),
    [
        (USDC, 'BTCUSDC', 'USDC'),
        ('--venue binance --product usdt_futures ', 'BTCUSDT_991225', 'USDT'),
    ],
)
def test_linear_archive(
    prefix: str,
    symbol: str,
    settle: str,
    binance: Wire,
    command: str,
    path: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    condition = CONDITION | {
        'algoStatus': 'TRIGGERED',
        'actualOrderId': '123',
        'triggerTime': STAMP,
        'actualQty': '0',
    }
    row = {
        'allAlgoOrders': condition,
        'allOrders': ACTIVE,
        'userTrades': FILL | {'commissionAsset': 'BNB', 'time': END},
        'income': BILL | {'asset': 'BNB'},
    }[path]
    count = 13 if path == 'userTrades' else 1
    binance.reply(
        *[[] for _ in range(count - 1)], [row | {'symbol': symbol, 'marginAsset': settle}]
    )
    assert run(prefix + command + f' --symbol {symbol} --export-dir .', '') == 0
    result = json.loads(capsys.readouterr().out)
    report = json.loads(Path(result['file']).read_text())
    assert report['quantityUnit'] == 'base'
    assert report['instId'] == symbol
    assert report['product'] == ('usdc_perpetual' if settle == 'USDC' else 'usdt_futures')
    assert report['settle'] == settle
    assert len(binance.calls) == count
    for i, (method, url, _, _) in enumerate(binance.calls):
        assert method == 'GET'
        assert '/fapi/v1/' + path + '?' in url
        assert binance.params(i)['symbol'] == [symbol]
    (item,) = report['data']
    if path == 'allAlgoOrders':
        assert item['orderLookups'] == [
            'vt ' + prefix + f'trade get-order --symbol {symbol} --order-id 123'
        ]
    if path == 'userTrades':
        assert item['commissionAsset'] == 'BNB'
    if path == 'income':
        assert item['ccy'] == 'BNB'


@pytest.mark.parametrize(
    'change',
    [
        {'symbol': 'BTCUSDT'},
        {'symbol': 'BTCUSDC', 'marginAsset': 'USDT'},
        {'symbol': 'BTCUSDC', 'quoteAsset': 'USD'},
    ],
)
def test_usdc_scope_failure(binance: Wire, change: dict[str, str]) -> None:
    cmd = USDC + 'trade get-order-history --export-dir . --symbol '
    with pytest.raises(SystemExit):
        run(cmd + 'BTCUSDT', '')
    assert not binance.calls
    binance.reply([ACTIVE | change])
    assert run(cmd + 'BTCUSDC', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


COIN = '--venue binance --product coin_perpetual '
INVERSE = 'BTCUSD_PERP'
CM_SCOPE = {'symbol': INVERSE, 'pair': 'BTCUSD', 'quoteAsset': 'USD', 'marginAsset': 'BTC'}


@pytest.fixture
def dapi(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'binance', 'dapi.binance.com')
    api.login()
    monkeypatch.setattr(order_history.time, 'time_ns', lambda: END * 1_000_000)
    monkeypatch.setattr(history, 'sleep', AsyncMock())
    return api


@pytest.mark.parametrize(
    ('cmd', 'path', 'item'),
    [
        ('trade get-order-history', 'allOrders', ACTIVE | {'origQty': '20'}),
        (
            'trade get-algo-order-history',
            'allAlgoOrders',
            CONDITION
            | {
                'quantity': '2',
                'algoStatus': 'TRIGGERED',
                'actualOrderId': '679',
                'triggerTime': STAMP,
            },
        ),
        (
            'trade get-fill-history',
            'userTrades',
            FILL | {'time': END, 'commissionAsset': 'BNB', 'qty': '5'},
        ),
        ('account get-bills', 'income', BILL | {'time': END, 'asset': 'BTC'}),
    ],
)
@pytest.mark.parametrize(
    ('product', 'symbol'), [('coin_perpetual', INVERSE), ('coin_futures', 'BTCUSD_991225')]
)
def test_coin_contract_archives(
    product: str,
    symbol: str,
    dapi: Wire,
    cmd: str,
    path: str,
    item: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    dapi.reply(
        *([[] for _ in range(12)] if path == 'userTrades' else []),
        [item | CM_SCOPE | {'symbol': symbol}],
    )
    assert run(f'--venue binance --product {product} {cmd} --symbol {symbol}', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 1
    assert result['settle'] == 'BTC'
    assert result['quantityUnit'] == 'contract'
    assert result['product'] == product
    assert not dapi.queue
    for i, (method, url, _, _) in enumerate(dapi.calls):
        assert method == 'GET'
        assert urlsplit(url).path == '/dapi/v1/' + path
        params = dapi.params(i)
        assert params['symbol'] == [symbol]
        assert 'pair' not in params
        assert params['limit'] == ['100' if path == 'allOrders' else '1000']
        if path != 'income':
            assert int(params['endTime'][0]) - int(params['startTime'][0]) < 604800000
    if path == 'allAlgoOrders':
        assert result['data'][0]['orderLookups'] == [
            f'vt --venue binance --product {product} trade get-order --symbol {symbol} --order-id 679'
        ]
    if path == 'userTrades':
        assert result['data'][0]['commissionAsset'] == 'BNB'


@pytest.mark.parametrize(
    'bad',
    [
        {'symbol': 'BTCUSD_270326'},
        {'pair': 'ETHUSD'},
        {'marginAsset': 'USDT'},
        {'quoteAsset': 'BTC'},
    ],
)
def test_wrong_coin_series(dapi: Wire, bad: dict[str, object]) -> None:
    dapi.reply([ACTIVE | CM_SCOPE | bad])
    assert run(COIN + 'trade get-order-history --symbol BTCUSD_PERP --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


def test_coin_algo_detail(dapi: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    dapi.reply(ALGO | CM_SCOPE, ALGO | {'symbol': 'BTCUSD_270326'})
    cmd = COIN + 'trade get-algo-order --symbol BTCUSD_PERP --algo-id 456'
    assert run(cmd, '') == 0
    assert dapi.params()['algoId'] == ['456']
    assert urlsplit(dapi.calls[0][1]).path == '/dapi/v1/algoOrder'
    assert json.loads(capsys.readouterr().out)['data'][0]['algoId'] == '456'
    assert run(cmd, '') == 1


def test_full_coin_window_splits_at_one_hundred(
    dapi: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    full = [
        ACTIVE | CM_SCOPE | {'orderId': i + 1, 'time': START if i < 50 else STAMP}
        for i in range(100)
    ]
    dapi.reply(full, full[:50], full[50:])
    assert run(COIN + 'trade get-order-history --symbol BTCUSD_PERP', '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 100
    assert int(dapi.params(1)['endTime'][0]) + 1 == int(dapi.params(2)['startTime'][0])
