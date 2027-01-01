"""Verify all read commands through the REST with a synthetic wire."""

import json
import stat
from typing import TYPE_CHECKING

import pytest

from votli.exchanges.binance import history as archive

from tests.fixtures.binance import ALGO, BILL, FILL, MARGIN, ORDER, POSITION, STAMP, SYMBOL
from tests.helpers import FAKES, run


if TYPE_CHECKING:
    from pathlib import Path
    from unittest.mock import Mock

    from tests.fixtures.binance import Exchange

BIN = '--venue binance '


def read(exchange: Exchange, capsys: pytest.CaptureFixture[str], command: str) -> dict:
    assert run(BIN + command, '') == 0
    report = capsys.readouterr()
    assert not report.err
    assert 'never expose' not in report.out
    assert all(key not in report.out for key in FAKES)
    assert exchange.keys
    assert set(exchange.keys) == {FAKES[0]}
    assert all(
        method == 'GET' and 'signature' in q and path.startswith('/fapi/')
        for method, path, q in exchange.calls
    )
    assert not exchange.responses
    data = json.loads(report.out)
    assert data['action'] == command.split()[1].replace('-', '_')
    assert data['venue'] == 'binance'
    if command != 'account get-balance':
        assert data['instId'] == SYMBOL
        assert data['sizeUnit'] == 'BTC'
    return data


def test_scoped_balance(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    exchange.respond(
        [
            {'asset': 'USDC', 'balance': 'never expose'},
            {
                'asset': 'USDT',
                'balance': '1.23',
                'availableBalance': '1.00',
                'accountAlias': 'never expose',
            },
        ]
    )
    assert read(exchange, capsys, 'account get-balance')['data'] == [
        {'ccy': 'USDT', 'cashBal': '1.23', 'availBal': '1.00'}
    ]
    assert exchange.calls[0][1] == '/fapi/v3/balance'


@pytest.mark.parametrize(
    ('side', 'amount', 'expected'),
    [('SHORT', '-0.01', '0.01'), ('LONG', '0.01', '0.01'), ('BOTH', '-0.01', '-0.01')],
)
def test_positions(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], side: str, amount: str, expected: str
) -> None:
    exchange.respond(
        [POSITION | {'positionSide': side, 'positionAmt': amount, 'secret': 'never expose'}], MARGIN
    )
    row = read(exchange, capsys, 'account get-positions --symbol BTCUSDT')['data'][0]
    assert row['pos'] == expected
    assert row['mgnMode'] == 'cross'
    assert row['posSide'] == ('net' if side == 'BOTH' else side.lower())
    assert row['markPx'] == '90000'
    assert 'availPos' not in row
    assert [p for _, p, _ in exchange.calls] == ['/fapi/v3/positionRisk', '/fapi/v1/symbolConfig']
    assert all(q['symbol'] == SYMBOL for _, _, q in exchange.calls)


def test_open_sets(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    partial = ORDER | {
        'status': 'PARTIALLY_FILLED',
        'executedQty': '0.002',
        'updateTime': STAMP + 1,
        'private': 'never expose',
    }
    exchange.respond([ORDER | {'orderId': 99, 'clientOrderId': 'o-99'}, partial], [ALGO])
    report = read(exchange, capsys, 'trade get-open-orders --symbol BTCUSDT --limit 1')
    assert report['ordinaryCount'] == 1
    assert report['data'][0]['state'] == 'partially_filled'
    assert report['data'][0]['accFillSz'] == '0.002'
    assert report['possiblyTruncated'] == ['ordinary']
    assert report['algoCounts'] == {'stop_market': 1}
    leg = report['algos'][0]
    assert leg['slTriggerPxType'] == 'mark'
    assert leg['slTriggerPx'] == '100000'
    assert leg['sz'] == '0.002'
    assert leg['algoId'] == '456'
    assert [p for _, p, _ in exchange.calls] == ['/fapi/v1/openOrders', '/fapi/v1/openAlgoOrders']
    assert all('limit' not in q and q['symbol'] == SYMBOL for _, _, q in exchange.calls)


def test_ordinary_only(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    exchange.respond([])
    report = read(exchange, capsys, 'trade get-open-orders --symbol BTCUSDT --ordinary-only')
    assert report['data'] == []
    assert 'algos' not in report
    assert len(exchange.calls) == 1


def test_conditional_orders(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    take = ALGO | {
        'orderType': 'TAKE_PROFIT',
        'price': '80000',
        'triggerPrice': '81000',
        'workingType': 'CONTRACT_PRICE',
    }
    trailing = ALGO | {
        'orderType': 'TRAILING_STOP_MARKET',
        'algoId': 5,
        'clientAlgoId': 'c5',
        'activatePrice': '97000',
        'callbackRate': '0.5',
    }
    exchange.respond([take, trailing])
    result = read(exchange, capsys, 'trade get-open-algo-orders --symbol BTCUSDT')
    assert result['data'][0]['tpTriggerPxType'] == 'last'
    assert result['data'][0]['tpOrdPx'] == '80000'
    assert result['data'][1]['callbackRate'] == '0.5'
    assert 'slTriggerPx' not in result['data'][1]


@pytest.mark.parametrize(
    ('cmd', 'param', 'value', 'strategy'),
    [
        ('trade get-order --symbol BTCUSDT --order-id 123', 'orderId', '123', False),
        (
            'trade get-order --symbol BTCUSDT --client-id open.123',
            'origClientOrderId',
            'open.123',
            False,
        ),
        ('trade get-algo-order --symbol BTCUSDT --algo-id 456', 'algoId', '456', True),
        (
            'trade get-algo-order --symbol BTCUSDT --algo-client-id c-456',
            'clientAlgoId',
            'c-456',
            True,
        ),
    ],
)
def test_identifiers(
    exchange: Exchange,
    capsys: pytest.CaptureFixture[str],
    cmd: str,
    param: str,
    value: str,
    *,
    strategy: bool,
) -> None:
    exchange.respond(
        (ALGO | {'algoStatus': 'TRIGGERED', 'actualOrderId': '908'}) if strategy else ORDER
    )
    row = read(exchange, capsys, cmd)['data'][0]
    _, path, q = exchange.calls[0]
    assert q[param] == value
    if strategy:
        assert path == '/fapi/v1/algoOrder'
        assert 'symbol' not in q
        assert row['actualOrdId'] == '908'
        assert row['state'] == 'triggered'
    else:
        assert path == '/fapi/v1/order'
        assert q['symbol'] == SYMBOL
        assert row['ordId'] == '123'
        assert row['state'] == 'live'


def test_recent_trades(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    exchange.respond([FILL, FILL | {'id': 42, 'time': STAMP + 1}])
    report = read(exchange, capsys, 'trade get-fills --symbol BTCUSDT --limit 2')
    assert report['possiblyTruncated'] == ['fills']
    assert [r['tradeId'] for r in report['data']] == ['42', '41']
    assert report['data'][0]['commission'] == '0.005'
    assert exchange.calls[0][2]['limit'] == '2'


@pytest.mark.parametrize(
    ('command', 'responses'),
    [
        ('account get-balance', ([{'asset': 'FOO'}],)),
        ('account get-balance', ([{'asset': 'USDT'}] * 2,)),
        ('account get-positions --symbol BTCUSDT', ([POSITION | {'positionAmt': '0.01'}],)),
        ('account get-positions --symbol BTCUSDT', ([POSITION | {'marginAsset': 'USDC'}],)),
        (
            'account get-positions --symbol BTCUSDT',
            ([POSITION], [{'symbol': 'ETHUSDT', 'marginType': 'CROSSED'}]),
        ),
        ('account get-positions --symbol BTCUSDT', ([POSITION, POSITION],)),
        ('trade get-open-orders --symbol BTCUSDT', ([ORDER], [ALGO | {'workingType': 'other'}])),
        ('trade get-open-orders --symbol BTCUSDT', ([ORDER | {'executedQty': '0.001'}],)),
        ('trade get-open-orders --symbol BTCUSDT', ([ORDER, ORDER],)),
        ('trade get-open-algo-orders --symbol BTCUSDT', ([ALGO | {'algoStatus': 'TRIGGERED'}],)),
        ('trade get-open-algo-orders --symbol BTCUSDT', ([ALGO | {'actualOrderId': '42'}],)),
        ('trade get-open-algo-orders --symbol BTCUSDT', ([ALGO | {'slTriggerPrice': 1.1}],)),
        ('trade get-open-algo-orders --symbol BTCUSDT', ([ALGO | {'closePosition': 'false'}],)),
        ('trade get-open-algo-orders --symbol BTCUSDT', ([ALGO | {'orderType': 'DELETED'}],)),
        ('trade get-algo-order --symbol BTCUSDT --algo-id 456', (ALGO | {'symbol': 'ETHUSDT'},)),
        ('trade get-algo-order --symbol BTCUSDT --algo-client-id wrong', (ALGO,)),
        ('trade get-order --symbol BTCUSDT --order-id 789', (ORDER,)),
        ('trade get-order --symbol BTCUSDT --client-id wrong', (ORDER,)),
        ('trade get-fills --symbol BTCUSDT', ([FILL, FILL],)),
        ('trade get-fills --symbol BTCUSDT', ([FILL | {'id': True}],)),
        ('trade get-fills --symbol BTCUSDT', ([FILL | {'symbol': 'ETHUSDT'}],)),
    ],
)
def test_scope_and_response_validation(
    exchange: Exchange,
    capsys: pytest.CaptureFixture[str],
    command: str,
    responses: tuple[object, ...],
) -> None:
    exchange.respond(*responses)
    assert run(BIN + command, '') == 1
    assert json.loads(capsys.readouterr().out)['error']['code'] == 'failed'
    assert len(exchange.calls) == len(responses)


@pytest.mark.parametrize(
    'command',
    [
        'account get-position-history --symbol BTCUSDT',
        'trade get-fills --symbol BTCUSDT --limit 0',
        'trade get-open-orders --symbol BTCUSDT --limit 101',
        'trade get-order --symbol BTCUSDT --order-id ' + '9' * 22,
    ],
)
def test_pre_auth_failure(command: str, wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BIN + command, '') == (3 if 'history' in command else 1)
    report = capsys.readouterr()
    if 'history' in command:
        assert '不支持' in json.loads(report.out)['warning']
        assert json.loads(report.out)['status'] == 'unsupported'
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archive.time, 'time_ns', lambda: STAMP * 1_000_000)


@pytest.mark.usefixtures('clock')
def test_history_fills(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    first = STAMP - archive.LOOKBACK + 1
    exchange.respond([FILL | {'id': 0, 'time': first}], *([[]] * 11), [FILL])
    report = read(exchange, capsys, 'trade get-fill-history --symbol BTCUSDT')
    assert report['count'] == 2
    assert [r['tradeId'] for r in report['data']] == ['41', '0']
    assert report['startMs'] == first
    assert report['endMs'] == STAMP + 1
    expected = first
    for _, path, params in exchange.calls:
        assert path == '/fapi/v1/userTrades'
        assert params['symbol'] == SYMBOL
        assert params['limit'] == '1000'
        assert 'fromId' not in params
        assert int(params['startTime']) == expected
        expected = int(params['endTime']) + 1
        assert 0 < expected - int(params['startTime']) <= archive.DAY * 7
    assert expected == STAMP + 1


@pytest.mark.usefixtures('clock')
def test_income_export(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    exchange.respond([BILL, BILL | {'incomeType': 'REALIZED_PNL', 'tradeId': '', 'income': '2.5'}])
    folder = tmp_path / 'private'
    folder.mkdir(mode=0o700)
    report = read(exchange, capsys, f'account get-bills --symbol BTCUSDT --export-dir {folder}')
    assert 'data' not in report
    assert report['count'] == 2
    path = next(folder.iterdir())
    assert str(path) == report['file']
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    exported = path.read_text()
    assert 'never expose' not in exported
    rows = json.loads(exported)['data']
    assert rows[0]['balChg'] == '-0.005'
    assert rows[0]['tradeId'] == '41'
    assert 'tradeId' not in rows[1]
    assert exchange.calls[0][1] == '/fapi/v1/income'


@pytest.mark.usefixtures('clock')
def test_split_full_page(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive, 'PAGE', 3)
    mid = STAMP - archive.LOOKBACK // 2
    a, b, c, d = [
        BILL | {'tranId': n, 'time': ts} for n, ts in enumerate((mid - 1, mid, mid + 1, STAMP), 1)
    ]
    exchange.respond([d, c, b], [a, b], [c, d])
    report = read(exchange, capsys, 'account get-bills --symbol BTCUSDT')
    assert [r['billId'] for r in report['data']] == list('4321')
    assert int(exchange.calls[1][2]['endTime']) == mid
    assert int(exchange.calls[2][2]['startTime']) == mid + 1


@pytest.mark.usefixtures('clock')
@pytest.mark.parametrize(
    'case',
    [
        'vanished',
        'changed',
        'collision',
        'too-many',
        'boundary',
        'cross-duplicate',
        'bad-time',
        'limit',
        'bad-trade',
    ],
)
def test_no_partial_history_files(
    case: str, exchange: Exchange, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / 'private'
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(archive, 'PAGE', 2)
    monkeypatch.setattr(archive, 'LOOKBACK', 2)
    a, b = BILL | {'time': STAMP - 1}, BILL | {'tranId': 242}
    if case == 'limit':
        monkeypatch.setattr(archive, 'MAX_PAGES', 1)
    scenarios = {
        'vanished': ([a, b], [], []),
        'changed': ([a, b], [a], [b | {'income': '0'}]),
        'collision': ([a, b], [a, a | {'tranId': 243}]),
        'too-many': ([a, b, b | {'tranId': 243}],),
        'boundary': ([b | {'time': STAMP + 1}],),
        'cross-duplicate': ([a, b], [a], [b | {'tranId': 241}]),
        'bad-time': ([b | {'time': float(STAMP)}],),
        'limit': ([a, b],),
        'bad-trade': ([a | {'tradeId': []}],),
    }
    exchange.respond(*scenarios[case])
    assert run(BIN + f'account get-bills --symbol BTCUSDT --export-dir {folder}', '') == 1
    assert not list(folder.iterdir())
    assert not exchange.responses


@pytest.mark.parametrize('private', [FAKES[0], FAKES[1], 'id-' + FAKES[0]])
def test_no_echo_in_client_id(
    exchange: Exchange, private: str, capsys: pytest.CaptureFixture[str]
) -> None:
    exchange.respond(ORDER | {'clientOrderId': private})
    assert run(BIN + 'trade get-order --symbol BTCUSDT --order-id 123', '') == 1
    result = capsys.readouterr()
    assert private not in result.out + result.err


@pytest.mark.parametrize('bad', [False, 0.0, [], {}, 'unknown'])
def test_bad_actual_id(exchange: Exchange, bad: object) -> None:
    exchange.respond([ALGO | {'actualOrderId': bad}])
    assert run(BIN + 'trade get-open-algo-orders --symbol BTCUSDT', '') == 1
