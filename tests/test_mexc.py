"""MEXC cash and perpetual routing, using synthetic credentials only."""

import hashlib
import hmac
import json
import shlex
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from votli.exchanges.mexc import read
from votli.exchanges.mexc.client import decode

from tests.fixtures.client_refs import check_reference, reference
from tests.fixtures.mexc import CASH, LEVEL, MS, ORDER, POS, SO, SPEC, SPOT, SYM, TICK, F, S, good
from tests.helpers import run
from tests.rest_helpers import Wire


ENTRY = (
    F
    + 'trade place-order --symbol BTC_USDT --margin-mode cross --position-side short --quantity 3 --unit contract --order-type limit --price 52000 --side sell --tp 48000 --tp-type mark --sl 56000'
)
SPOT_ORDER = (
    S
    + 'trade place-order --symbol BTCUSDT --side buy --order-type market --quantity 20 --unit quote'
)


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'mexc', 'api.mexc.com')


HISTORY = F + 'trade get-fill-history --symbol BTC_USDT'
FILL: dict[str, object] = {
    'id': '91',
    'orderId': '83',
    'symbol': SYM,
    'timestamp': MS,
    'fee': '0.2',
    'feeCurrency': 'USDT',
    'vol': 2,
}


@pytest.fixture
def archive(api: Wire, monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(read, 'time_ns', lambda: MS * 1_000_000)
    monkeypatch.setattr(read, 'HISTORY_PAGE', 2)
    monkeypatch.setattr(read, 'sleep', AsyncMock())
    api.login()
    return api


def page(n: int, *items: object) -> dict[str, object]:
    return {
        'currentPage': n,
        'totalCount': 3,
        'totalPage': 2,
        'pageSize': 2,
        'resultList': list(items),
    }


@pytest.mark.parametrize('wrapped', [True, False])
def test_history(archive: Wire, capsys: pytest.CaptureFixture[str], *, wrapped: bool) -> None:
    items = [
        FILL | {'internal': 'hidden'},
        FILL | {'id': '92', 'timestamp': MS - 2},
        FILL | {'id': '93', 'timestamp': MS - 3},
    ]
    archive.reply(
        good(page(1, *items[:2]) if wrapped else items[:2]),
        good(page(2, items[2]) if wrapped else items[2:]),
    )
    assert run(HISTORY + ' --export-dir .', '') == 0
    output = json.loads(capsys.readouterr().out)
    assert output['count'] == 3
    assert 'data' not in output
    assert output['quantityUnit'] == 'contract'
    assert output['kind'] == 'fills'
    report = json.loads(Path(output['file']).read_text())
    assert report['data'] == [FILL, *items[1:]]
    assert report['instId'] == SYM
    assert report['endMs'] == MS + 1
    assert report['startMs'] == MS + 1 - 7 * 86400000
    assert len(archive.calls) == 2
    for idx in range(2):
        assert (
            archive.calls[idx][1]
            .split('?')[0]
            .endswith('/api/v1/private/order/list/order_deals/v3')
        )
        assert archive.params(idx) == {
            'symbol': [SYM],
            'page_num': [str(idx + 1)],
            'page_size': ['2'],
            'start_time': [str(MS - 7 * 86400000 + 1)],
            'end_time': [str(MS)],
        }


@pytest.mark.parametrize(
    'bad',
    [
        page(2, FILL),
        page(1, FILL),
        page(2, FILL | {'id': '94'}) | {'totalCount': 4},
        page(2, FILL | {'id': '94', 'timestamp': MS + 1}),
        page(2, FILL | {'id': '94', 'symbol': 'BTC_USDC'}),
        page(2, FILL | {'id': None}),
        page(2),
        page(2, FILL) | {'totalPage': 1},
        [],
    ],
)
def test_history_no_partial_export(archive: Wire, bad: object) -> None:
    archive.reply(good(page(1, FILL, FILL | {'id': '92'})), good(bad))
    assert run(HISTORY + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_history_full_and_empty_pages(archive: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    archive.reply(
        good([FILL, FILL | {'id': 92}]), good([]), good(page(1) | {'totalCount': 0, 'totalPage': 0})
    )
    for count in (2, 0):
        assert run(HISTORY, '') == 0
        assert json.loads(capsys.readouterr().out)['count'] == count
    assert len(archive.calls) == 3


@pytest.mark.parametrize(
    ('cmd', 'reply'),
    [
        ('get-ticker', TICK),
        ('get-mark-price', TICK),
        ('get-index-price', TICK),
        ('get-open-interest', TICK),
        ('get-recent-trades', [{'T': 1, 'p': 1.5, 'v': 4, 't': MS, 'i': '32'}]),
        ('get-order-book', {'version': 2, 'asks': [[7, 1]], 'bids': [[6, 2]], 'timestamp': MS}),
        ('get-funding-rate', {'symbol': SYM, 'fundingRate': 0.0001, 'nextSettleTime': MS}),
        (
            'get-funding-rate-history',
            {'resultList': [{'symbol': SYM, 'fundingRate': -0.00001, 'settleTime': MS}]},
        ),
        (
            'get-candles',
            {
                'time': [MS // 1000],
                'open': [1],
                'high': [3],
                'low': [1],
                'close': [2],
                'vol': [55],
                'amount': [2.01],
            },
        ),
    ],
)
def test_market(api: Wire, cmd: str, reply: object, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(good(SPEC), good(reply))
    assert run(F + f'market {cmd} --symbol {SYM}', '') == 0
    assert json.loads(capsys.readouterr().out)['quantityUnit'] == 'contract'
    assert all(not call[2] and '/contract/' in call[1] for call in api.calls)


def test_cash_public(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        CASH,
        [[MS, '100', '102', '99', '101', '1', MS + 1, '101']],
        CASH,
        [{'id': None, 'price': '2', 'qty': '2', 'time': MS, 'isBuyerMaker': True}],
    )
    assert run(S + 'market get-candles --symbol BTCUSDT', '') == 0
    assert api.params()['interval'] == ['60m']
    capsys.readouterr()
    assert run(S + 'market get-recent-trades --symbol BTCUSDT', '') == 0
    trade = json.loads(capsys.readouterr().out)['data'][0]
    assert trade['tradeId'] is None
    assert trade['takerSide'] == 'sell'
    assert all(not call[2] and '/api/v3/' in call[1] for call in api.calls)


def test_catalog(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(good([SPEC, SPEC | {'apiAllowed': False}, SPEC | {'futureType': 2}]), CASH)
    for venue in (F, S):
        assert run(venue + 'market get-instruments', '') == 0
        assert json.loads(capsys.readouterr().out)['count'] == 1


def test_precise_decimal_and_duplicate_keys() -> None:
    assert str(decode(b'0.000000000000000001')) == '1E-18'
    with pytest.raises(ValueError, match='Duplicate'):
        decode(b'{"x":1,"x":2}')


@pytest.mark.parametrize(
    ('cmd', 'response', 'path'),
    [
        ('account get-positions --symbol BTC_USDT', [POS], 'position/open_positions'),
        ('account get-position-mode', 1, 'position/position_mode'),
        ('account get-balance', [{'currency': 'USDT', 'equity': 1.2}], 'account/assets'),
        ('trade get-order --symbol BTC_USDT --order-id 1234', ORDER, 'order/get/1234'),
        (
            'trade get-order --symbol BTC_USDT --client-id abc',
            ORDER | {'externalOid': 'abc'},
            'order/external/BTC_USDT/abc',
        ),
        (
            'trade get-open-orders --symbol BTC_USDT',
            [ORDER, ORDER | {'symbol': 'OTHER'}],
            'order/list/open_orders',
        ),
        (
            'trade get-fills --symbol BTC_USDT',
            [{'symbol': SYM, 'id': '8', 'vol': 1}],
            'order/list/order_deals/v3',
        ),
    ],
)
def test_private(
    api: Wire, cmd: str, response: object, path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    api.login()
    api.reply(good(response))
    assert run(F + cmd, '') == 0
    _, url, headers, _ = api.calls[0]
    assert urlsplit(url).path == '/api/v1/private/' + path
    source = 'fake-key' + headers['Request-Time'] + urlsplit(url).query
    assert headers['Signature'] == hmac.digest(b'fake-secret', source.encode(), 'sha256').hex()
    out = capsys.readouterr()
    assert 'fake-' not in out.out + out.err
    assert 'OTHER' not in out.out


@pytest.mark.parametrize('case', ['accepted', 'timeout', 'mismatch', 'rejected'])
def test_entry(api: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(ENTRY, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(
        good(SPEC),
        good(TICK),
        good(1),
        good([LEVEL]),
        {
            'accepted': good({'orderId': '777', 'ts': MS}),
            'timeout': TimeoutError(),
            'mismatch': good({'symbol': 'OTHER', 'orderId': 123}),
            'rejected': {'success': False, 'code': 2005},
        }[case],
    )
    assert run(ENTRY) == {'accepted': 0, 'rejected': 4, 'timeout': 6, 'mismatch': 6}[case]
    method, url, headers, body = api.calls[-1]
    assert method == 'POST'
    assert url.endswith('/order/create')
    assert (
        headers['Signature']
        == hmac.digest(
            b'fake-secret', ('fake-key' + headers['Request-Time']).encode() + body, hashlib.sha256
        ).hex()
    )
    data = json.loads(body)
    assert data['vol'] == '3'
    assert data['leverage'] == 7
    assert data['side'] == 3
    assert data['profitTrend'] == 2
    assert data['stopLossPrice'] == '56000'
    assert data['takeProfitPrice'] == '48000'
    assert 'reduceOnly' not in data
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    receipt = json.loads(capsys.readouterr().out)['results'][0]
    if case != 'rejected':
        assert 'trade get-order' in receipt['lookup']


def test_reduce(api: Wire) -> None:
    cmd = (
        F
        + 'trade place-order --symbol BTC_USDT --order-type market --side buy --position-side short --margin-mode cross --quantity 4 --reduce-only --position-mode one-way'
    )
    api.login()
    api.reply(good(SPEC), good(TICK), good(2), good([POS]), good({'orderId': '77'}))
    assert run(cmd) == 0
    assert api.body()['positionId'] == 9
    assert api.body()['reduceOnly'] is True
    assert api.body()['side'] == 2


def test_insufficient(api: Wire) -> None:
    api.login()
    api.reply(good(SPEC), good(TICK), good(1), good([POS]))
    assert (
        run(
            F
            + 'trade place-order --symbol BTC_USDT --order-type market --side buy --position-side short --margin-mode cross --quantity 5'
        )
        == 1
    )
    assert all(i[0] == 'GET' for i in api.calls)


def test_cancel_amend(api: Wire) -> None:
    api.login()
    api.reply(
        good(SPEC), good(TICK), good(1), good(ORDER), good([{'orderId': 1234, 'errorCode': 0}])
    )
    assert run(F + 'trade cancel-order --symbol BTC_USDT --order-ids 1234') == 0
    assert json.loads(api.calls[-1][3]) == [1234]
    api.reply(good(SPEC), good(TICK), good(1), good(ORDER), good('1234'))
    assert (
        run(F + 'trade amend-order --symbol BTC_USDT --order-id 1234 --price 51000 --quantity 2')
        == 0
    )
    assert api.body() == {'orderId': 1234, 'vol': '2', 'price': '51000'}


def test_spot_zero_minimum_preserves_market_data(
    api: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    pair = SPOT | {
        'baseSizePrecision': '0',
        'baseAssetPrecision': 2,
        'quoteAmountPrecision': '3',
    }
    market = S + 'market '
    single = {'symbols': [pair]}
    api.reply(
        {'symbols': [pair, pair | {'status': '2'}]},
        single,
        single,
        {'symbol': 'BTCUSDT', 'lastPrice': '10'},
        single,
        {'bids': [['9', '1']], 'asks': [['11', '1']], 'lastUpdateId': 5},
    )
    assert run(market + 'get-instruments', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert (report['count'], report['excluded']) == (1, 1)
    item = report['data'][0]
    assert item['minimum'] is None
    assert item['order_rule_gap'] == 'baseSizePrecision'
    assert item['step'] == '0.01'
    assert item['min_notional'] == '3'
    assert run(market + 'get-instrument --symbol BTCUSDT', '') == 0
    assert json.loads(capsys.readouterr().out)['order_rule_gap'] == 'baseSizePrecision'
    for op in ('get-ticker', 'get-order-book'):
        assert run(market + op + ' --symbol BTCUSDT', '') == 0
    assert not api.queue


@pytest.mark.parametrize('raw', [None, '', '-1', '0e0', 0, False])
def test_spot_invalid_minimum_still_fails(api: Wire, raw: object) -> None:
    api.reply({'symbols': [SPOT | {'baseSizePrecision': raw}]})
    assert run(S + 'market get-instrument --symbol BTCUSDT', '') == 1


@pytest.mark.parametrize(
    'command',
    [
        SPOT_ORDER,
        S
        + 'trade place-batch-orders --symbol BTCUSDT --unit base --side buy --order 99 1 --order 98 2',
        S + 'trade cancel-order --symbol BTCUSDT --order-ids abc12',
        S + 'trade cancel-all-orders --symbol BTCUSDT --order-kind all',
    ],
)
@pytest.mark.parametrize('flag', [' --submit', ' --check'])
def test_spot_unverified_rule_stops_before_private_access(
    api: Wire, command: str, flag: str
) -> None:
    api.reply({'symbols': [SPOT | {'baseSizePrecision': '0.000'}]})
    assert run(command, flag) == 3
    assert len(api.calls) == 1
    assert api.calls[0][1].endswith('/api/v3/exchangeInfo?symbol=BTCUSDT')


def test_spot(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(SPOT_ORDER, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(CASH, {'symbol': 'BTCUSDT', 'side': 'BUY', 'type': 'MARKET', 'orderId': 'abc12'})
    assert run(SPOT_ORDER) == 0
    query = urlsplit(api.calls[-1][1]).query
    message, signature = query.rsplit('&signature=', 1)
    assert signature == hmac.digest(b'fake-secret', message.encode(), 'sha256').hex()
    assert api.calls[-1][2]['X-MEXC-APIKEY'] == 'fake-key'
    assert api.params()['quoteOrderQty'] == ['20']
    assert 'quantity' not in api.params()
    lookup = json.loads(capsys.readouterr().out)['lookup']
    api.reply(SO, CASH, SO, SO | {'status': 'CANCELED'})
    assert run(lookup.removeprefix('vt '), '') == 0
    assert run(S + 'trade cancel-order --symbol BTCUSDT --order-ids abc12') == 0
    assert api.calls[-1][0] == 'DELETE'


def test_parenthesized_symbol_round_trip(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    name = 'GOLD(XAUT)USDT'
    pair = SPOT | {'symbol': name, 'baseAsset': 'GOLD(XAUT)'}
    api.reply(
        {'symbols': [SPOT, pair]},
        {'symbols': [pair]},
        {'symbol': name, 'side': 'BUY', 'type': 'MARKET', 'orderId': 'abc12'},
        SO | {'symbol': name},
        {'accountType': 'SPOT', 'balances': [{'asset': 'GOLD(XAUT)', 'free': '1', 'locked': '0'}]},
    )
    assert run(S + 'market get-instruments --base GOLD(XAUT) --search (XAUT)', '') == 0
    assert [i['symbol'] for i in json.loads(capsys.readouterr().out)['data']] == [name]
    assert run(SPOT_ORDER.replace('BTCUSDT', name)) == 0
    assert 'symbol=GOLD%28XAUT%29USDT' in api.calls[1][1]
    query, signature = urlsplit(api.calls[2][1]).query.rsplit('&signature=', 1)
    assert api.params(2)['symbol'] == [name]
    assert signature == hmac.digest(b'fake-secret', query.encode(), 'sha256').hex()
    lookup = json.loads(capsys.readouterr().out)['lookup']
    assert "'GOLD(XAUT)USDT'" in lookup
    assert run(' '.join(shlex.split(lookup)[1:]), '') == 0
    assert api.params(3)['symbol'] == [name]
    assert run(S + 'account get-balance --asset GOLD(XAUT)', '') == 0
    assert not api.queue


@pytest.mark.parametrize(
    'name', ['GOLD()USDT', '(X)USD', 'G(A)(B)USD', 'G(X/Y)USD', 'G(A)', 'G(A)USD;']
)
def test_reject_malformed_spot_code(api: Wire, name: str) -> None:
    with pytest.raises(SystemExit) as err:
        run(S + 'market get-instrument --symbol ' + name, '')
    assert err.value.code == 2
    assert not api.calls


def test_wrapped_asset_is_product_specific(api: Wire) -> None:
    name = 'GOLD(XAUT)USDT'
    api.reply({'symbols': [SPOT | {'symbol': name, 'baseAsset': 'GOLD(PAXG)'}]})
    assert run(S + 'market get-instrument --symbol ' + name, '') == 1
    for prefix in (F, '--venue binance --product spot '):
        with pytest.raises(SystemExit) as err:
            run(prefix + 'market get-instrument --symbol ' + name, '')
        assert err.value.code == 2
    assert len(api.calls) == 1


def test_spot_private(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(
        {
            'accountType': 'SPOT',
            'balances': [{'asset': 'BTC', 'free': '1', 'locked': '0', 'uid': 'private-field'}],
        },
        [SO],
        [
            {
                'symbol': 'BTCUSDT',
                'id': 's1',
                'orderId': 'abc12',
                'price': '20',
                'qty': '1',
                'isBuyer': True,
            }
        ],
    )
    for cmd in (
        'account get-balance',
        'trade get-open-orders --symbol BTCUSDT',
        'trade get-fills --symbol BTCUSDT',
    ):
        assert run(S + cmd, '') == 0
        assert 'private-field' not in capsys.readouterr().out


def test_rates_modes_and_tp_sl(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(
        {'accessKey': 'PRIVATE', 'permissions': 'CONTRACT_DEAL_WRITE', 'status': 'VALID'},
        good(1),
        good([LEVEL, LEVEL | {'positionType': 1}]),
        good(SPEC),
        good(
            {'symbol': SYM, 'realMakerFee': 0, 'realTakerFee': '0.0005', 'walletBalance': 'PRIVATE'}
        ),
        CASH,
        {'code': 0, 'data': {'makerCommission': 0, 'takerCommission': 0.001}},
        good(
            [
                {
                    'symbol': SYM,
                    'state': 1,
                    'id': '62',
                    'vol': 2,
                    'positionId': 22,
                    'takeProfitPrice': 43000,
                    'uid': 'PRIVATE',
                }
            ]
        ),
    )
    for cmd in (
        F + 'account get-permissions',
        F + 'account get-leverage --symbol BTC_USDT --margin-mode cross',
        F + 'account get-fee-rates --symbol BTC_USDT',
        S + 'account get-fee-rates --symbol BTCUSDT',
        F + 'trade get-open-algo-orders --symbol BTC_USDT',
    ):
        assert run(cmd, '') == 0
        out = capsys.readouterr()
        assert 'PRIVATE' not in out.out + out.err
    assert not api.queue
    assert all(i[0] == 'GET' for i in api.calls)


def test_reject_other_product(api: Wire) -> None:
    api.reply(good(SPEC | {'futureType': 2}))
    assert run(ENTRY, '--check') == 1
    assert len(api.calls) == 1
    assert not api.calls[0][2]


def test_no_synthetic_operations(api: Wire) -> None:
    assert run(ENTRY + ' --tp-limit 47000', '') == 3
    assert run(F + 'trade amend-order --symbol BTC_USDT --order-id 1 --price 1', '') == 3
    assert not api.calls


def test_spot_uncertain(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(CASH, TimeoutError())
    assert run(SPOT_ORDER) == 6
    assert '--product spot trade get-order' in json.loads(capsys.readouterr().out)['lookup']
    assert [i[0] for i in api.calls] == ['GET', 'POST']


POSITIONS = F + 'account get-position-history --symbol ' + SYM
PAST = {
    'positionId': 1,
    'symbol': SYM,
    'state': 3,
    'positionType': 2,
    'openType': 1,
    'holdVol': 0,
    'closeVol': 5,
    'createTime': MS - 10_000,
    'updateTime': MS - 1,
    'holdFee': -0.125,
    'fee': -0.1,
    'totalFee': 0.1,
    'closeProfitLoss': 1,
    'realised': 0.775,
    'debug': 'hidden',
}


@pytest.mark.parametrize('wrapped', [True, False])
def test_positions_archive(
    archive: Wire,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    wrapped: bool,
) -> None:
    monkeypatch.setattr(read, 'POSITION_PAGE', 2)
    records = [PAST, PAST | {'positionId': 2}, PAST | {'positionId': 3, 'updateTime': MS - 50}]
    archive.reply(
        good(page(1, *records[:2]) if wrapped else records[:2]),
        good(page(2, records[2]) if wrapped else records[2:]),
    )
    assert run(POSITIONS + f' --start-time {MS - 50} --end-time {MS} --export-dir .', '') == 0
    result = json.loads(capsys.readouterr().out)
    report = Path(result['file']).read_text()
    assert 'hidden' not in report
    data = json.loads(report)
    assert data['historyKind'] == 'position_history'
    assert data['windowField'] == 'updateTime'
    assert (data['startTime'], data['endTime']) == (MS - 50, MS)
    assert data['count'] == 3
    assert data['quantityUnit'] == 'contract'
    entry = data['data'][0]
    assert entry['holdFee'] == '-0.125'
    assert entry['fee'] == '-0.1'
    assert entry['realised'] == '0.775'
    assert entry['closeProfitLoss'] == '1'
    assert len(archive.calls) == 2
    for i, (method, url, *_) in enumerate(archive.calls):
        assert method == 'GET'
        assert 'position/list/history_positions?' in url
        assert archive.params(i) == {
            'symbol': [SYM],
            'page_num': [str(i + 1)],
            'page_size': ['2'],
            'start_time': [str(MS - 50)],
            'end_time': [str(MS - 1)],
        }


@pytest.mark.parametrize(
    'bad',
    [
        {'positionId': 0},
        {'state': True},
        {'openType': 4},
        {'positionType': None},
        {'holdVol': -1},
        {'updateTime': MS + 1},
        {'createTime': MS},
        {'fee': 'x'},
        {'symbol': 'ETH_USDT'},
    ],
)
def test_invalid_position_archive(archive: Wire, bad: dict[str, object]) -> None:
    archive.reply(good([PAST | bad]))
    assert run(POSITIONS + ' --export-dir .', '') == 1
    assert archive.params(0)['page_size'] == ['100']
    assert not list(Path.cwd().glob('vt-*.json'))


@pytest.mark.parametrize('closes', [True, False])
def test_mexc_usdc_history(archive: Wire, closes: bool, capsys: pytest.CaptureFixture[str]) -> None:
    source = PAST if closes else FILL
    entry = source | {'symbol': 'BTC_USDC', 'settleCoin': 'USDC'}
    archive.reply(good([entry]), good([entry | {'settleCoin': 'USDT'}]))
    cmd = '--product usdc_perpetual ' + (POSITIONS if closes else HISTORY).replace(
        'BTC_USDT', 'BTC_USDC'
    )
    assert run(cmd, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['settle'] == 'USDC'
    assert report['quantityUnit'] == 'contract'
    assert archive.params()['symbol'] == ['BTC_USDC']
    assert report['count'] == 1
    assert run(cmd, '') == 1


MX_END = 1_800_000_000_000
PAST_ORDER: dict[str, object] = {
    'orderId': '81',
    'state': 4,
    'side': 1,
    'vol': 3,
    'dealVol': 1,
    'createTime': MX_END - 3,
    'updateTime': MX_END - 1,
    'symbol': SYM,
    'debug': 'ignored',
}


@pytest.fixture
def timeline(archive: Wire, monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr('votli.products.order_history.recent', lambda: (MX_END - 604800000, MX_END))
    return archive


@pytest.mark.parametrize(
    ('product', 'symbol'), [('usdt_perpetual', 'BTC_USDT'), ('usdc_perpetual', 'BTC_USDC')]
)
def test_contract_order_archive(
    timeline: Wire, product: str, symbol: str, capsys: pytest.CaptureFixture[str]
) -> None:
    item = PAST_ORDER | {'symbol': symbol}
    timeline.reply(good([item | {'orderId': str(i)} for i in range(100, 200)]), good([item]))
    assert (
        run(f'--venue mexc --product {product} trade get-order-history --symbol {symbol}', '') == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 101
    assert 'ignored' not in str(report)
    assert report['quantityUnit'] == 'contract'
    assert report['data'][-1]['ordId'] == '81'
    assert report['data'][-1]['dealVol'] == 1
    assert timeline.params(0)['states'] == ['1,2,3,4,5']
    assert timeline.params(1)['page_num'] == ['2']
    assert timeline.params(1)['end_time'] == [str(MX_END - 1)]


@pytest.mark.parametrize(
    ('product', 'symbol'), [('usdt_perpetual', 'BTC_USDT'), ('usdc_perpetual', 'BTC_USDC')]
)
def test_contract_strategy_ids(
    timeline: Wire, product: str, symbol: str, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = PAST_ORDER | {'symbol': symbol, 'id': 12, 'state': 3}
    timeline.reply(
        good([plan]),
        good([plan | {'placeOrderId': 91}]),
        good([]),
        good([]),
        good([plan | {'state': 2, 'orderId': 94}]),
        good([]),
        good([]),
    )
    assert (
        run(f'--venue mexc --product {product} trade get-algo-order-history --symbol {symbol}', '')
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    data = report['data']
    assert [i['family'] for i in data] == ['trigger', 'tp_sl', 'trailing']
    assert all(i['algoId'] == '12' for i in data)
    assert 'ignored' not in str(report)
    prefix = 'vt --venue mexc' + (' --product ' + product if product != 'usdt_perpetual' else '')
    for entry, child in zip(data, [81, 91, 94], strict=True):
        assert entry['orderLookups'] == [
            f'{prefix} trade get-order --symbol {symbol} --order-id {child}'
        ]
    assert [timeline.params(i)['states'] for i in range(2, 7)] == [[str(i)] for i in range(5)]
    assert timeline.params(2)['pageIndex'] == ['1']
    assert all(timeline.params(i)['symbol'] == [symbol] for i in range(7))


@pytest.mark.parametrize(
    'pages',
    [
        [[PAST_ORDER, PAST_ORDER]],
        [[PAST_ORDER | {'dealVol': 4}]],
        [[PAST_ORDER | {'settleCoin': 'USDC'}]],
        [[PAST_ORDER | {'state': True}]],
        [[PAST_ORDER | {'updateTime': MX_END - 8}]],
    ],
)
def test_order_conflict(timeline: Wire, pages: list[list[dict[str, object]]]) -> None:
    timeline.reply(*(good(items) for items in pages))
    assert run('--venue mexc trade get-order-history --symbol BTC_USDT --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


def test_strategy_state_conflict(timeline: Wire) -> None:
    timeline.reply(good([]), good([]), good([PAST_ORDER | {'id': 20}]))
    assert (
        run('--venue mexc trade get-algo-order-history --symbol BTC_USDT --export-dir .', '') == 1
    )
    assert not list(Path('.').glob('vt-*.json'))


def test_mexc_inverse_archives(timeline: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    scope = {'symbol': 'BTC_USD', 'settleCoin': 'BTC'}
    timeline.reply(
        good([FILL | scope]),
        good([PAST | scope]),
        good([PAST_ORDER | scope]),
        good([PAST_ORDER | scope | {'id': 55, 'state': 3}]),
        *(good([]) for _ in range(6)),
    )
    for cmd in (
        'trade get-fill-history',
        'account get-position-history',
        'trade get-order-history',
        'trade get-algo-order-history',
    ):
        assert run('--venue mexc --product coin_perpetual ' + cmd + ' --symbol BTC_USD', '') == 0
        report = json.loads(capsys.readouterr().out)
        assert report['count'] == 1
        assert report['settle'] == 'BTC'
        assert report['quantityUnit'] == 'contract'
        if 'algo' in cmd:
            assert report['data'][0]['orderLookups'] == [
                'vt --venue mexc --product coin_perpetual trade get-order --symbol BTC_USD --order-id 81'
            ]
    assert not timeline.queue


def test_cash_client_reference(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(CASH, TimeoutError(), SO | {'clientOrderId': 'ref-01'})
    assert run(SPOT_ORDER + ' --client-id ref-01') == 6
    result = json.loads(capsys.readouterr().out)
    assert result['clOrdId'] == 'ref-01'
    assert api.params()['newClientOrderId'] == ['ref-01']
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    assert api.params()['origClientOrderId'] == ['ref-01']
    assert len(api.calls) == 3


def test_derivative_client_reference(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(good(SPEC), good(TICK), good(1), good([LEVEL]), TimeoutError())
    assert run(ENTRY + ' --client-id ' + reference('mexc')) == 6
    check_reference(api, json.loads(capsys.readouterr().out))
    assert not api.queue


@pytest.mark.parametrize('spot', [True, False])
def test_month_end(api: Wire, capsys: pytest.CaptureFixture[str], *, spot: bool) -> None:
    feb, mar, apr = 1706745600000, 1709251200000, 1711929600000
    if spot:
        api.reply(CASH, [[feb, '1', '3', '1', '2', '3', mar - 1, '4']])
    else:
        api.reply(
            good(SPEC),
            good(
                {
                    'time': [feb // 1000],
                    'open': [1],
                    'high': [3],
                    'low': [1],
                    'close': [2],
                    'vol': [3],
                    'amount': [4],
                }
            ),
        )
    cmd = (S if spot else F) + 'market get-candles --symbol ' + ('BTCUSDT' if spot else SYM)
    assert run(cmd + f' --interval 1M --start-time {feb - 1} --end-time {apr} --limit 1', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['remainingWindows'] == [{'startMs': mar, 'endMs': apr}]
    assert result['missingIntervals'] == 0
    if spot:
        assert api.params()['startTime'] == [str(feb)]
        assert api.params()['endTime'] == [str(mar)]
    else:
        assert api.params()['start'] == [str(feb // 1000)]
        assert api.params()['end'] == [str(mar // 1000 - 1)]
        assert 'limit' not in api.params()
