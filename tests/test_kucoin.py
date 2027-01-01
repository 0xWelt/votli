"""KuCoin Classic synthetic wire tests. No exchange credentials."""

import json
from urllib.parse import urlsplit

import pytest

from votli.auth import profiles

from tests.fixtures.client_refs import check_reference, reference
from tests.fixtures.kucoin import (
    MARGIN,
    MODE,
    MS,
    ORDER,
    POS,
    SO,
    SPEC,
    SPOT,
    SYM,
    F,
    S,
    good,
    signed,
)
from tests.helpers import run
from tests.rest_helpers import Wire


ENTRY = (
    F
    + 'trade place-order --symbol XBTUSDTM --order-type limit --price 100 --position-side short --side sell --quantity 2 --unit contract --margin-mode cross'
)
CLOSE = (
    F
    + 'trade place-order --symbol XBTUSDTM --order-type market --position-side short --side buy --quantity 2 --unit contract --margin-mode cross'
)
CASH = (
    S
    + 'trade place-order --symbol BTC-USDT --side buy --order-type market --unit quote --quantity 10'
)
FEE = {'symbol': SYM, 'makerFeeRate': '0.0001', 'takerFeeRate': '0.0006'}
DEPTH = {'sequence': '80', 'bids': [['100', '5'], ['99', '4']], 'asks': [['101', '3']]}
TRADE = {'tradeId': '1', 'size': '1', 'price': '10', 'side': 'sell'}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'kucoin', 'api-futures.kucoin.com')


def test_no_plaintext_passphrase_version(api: Wire) -> None:
    with pytest.raises(ValueError, match='凭据'):
        profiles.save('kucoin', lambda: ('fake-key', 'fake-secret', 'fake-pass', '1'))
    assert not api.calls


@pytest.mark.parametrize(
    ('operation', 'reply'),
    [
        ('get-ticker', SPEC),
        ('get-mark-price', SPEC),
        ('get-index-price', SPEC),
        ('get-open-interest', SPEC),
        ('get-funding-rate', {'symbol': '.XBTUSDTMFPI8H', 'value': 0.0002, 'fundingTime': MS}),
        ('get-funding-rate-history', [{'symbol': SYM, 'fundingRate': -0.00001, 'timepoint': MS}]),
        ('get-candles', [[MS, 1, 3, 1, 2, 50, 100]]),
        ('get-order-book --limit 1', DEPTH | {'symbol': SYM, 'ts': MS * 1000000}),
        ('get-recent-trades', [TRADE | {'ts': MS * 1000000}]),
    ],
)
def test_public(api: Wire, operation: str, reply: object) -> None:
    api.reply(good(SPEC), good(reply))
    assert run(F + 'market ' + operation + ' --symbol ' + SYM, '') == 0
    assert not api.queue
    assert all('KC-API-KEY' not in c[2] for c in api.calls)


def test_null_spot_funds_preserves_reads(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.host = 'api.kucoin.com'
    pair = SPOT | {'minFunds': None, 'quoteMinSize': '3'}
    api.reply(*map(good, [[pair], pair, pair, {'price': '1'}, pair, DEPTH | {'time': MS}]))
    assert run(S + 'market get-instruments', '') == 0
    item = json.loads(capsys.readouterr().out)['data'][0]
    assert item['min_notional'] is None
    assert item['market_min_notional'] == '3'
    assert item['minimum'] == SPOT['baseMinSize']
    assert item['order_rule_gap'] == 'minFunds'
    assert run(S + 'market get-instrument --symbol BTC-USDT', '') == 0
    assert json.loads(capsys.readouterr().out)['order_rule_gap'] == 'minFunds'
    for op in ('get-ticker', 'get-order-book'):
        assert run(S + 'market ' + op + ' --symbol BTC-USDT', '') == 0
    assert not api.queue


@pytest.mark.parametrize('mode', ['--check', '--submit'])
def test_null_funds_disallows_writes(api: Wire, mode: str) -> None:
    api.host = 'api.kucoin.com'
    api.reply(good(SPOT | {'minFunds': None}))
    assert run(CASH, mode) == 3
    assert len(api.calls) == 1
    assert api.calls[0][1].endswith('/api/v2/symbols/BTC-USDT')


@pytest.mark.parametrize('bad', ['', '0', 'invalid', False])
def test_malformed_spot_funds_still_fail(api: Wire, bad: object) -> None:
    api.host = 'api.kucoin.com'
    api.reply(good(SPOT | {'minFunds': bad}))
    assert run(S + 'market get-instrument --symbol BTC-USDT', '') == 1


def test_spot_market(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.host = 'api.kucoin.com'
    volume = '1.234567891234567891234'
    api.reply(
        *map(
            good,
            [
                SPOT,
                [[str(MS // 1000), '1', '2', '3', '1', volume, '5']],
                SPOT,
                DEPTH | {'time': MS},
                SPOT,
                [TRADE | {'time': MS * 1000000}],
                SPOT,
                {'price': '1'},
            ],
        )
    )
    assert run(S + 'market get-candles --symbol BTC-USDT', '') == 0
    bar = json.loads(capsys.readouterr().out)['data'][0]
    assert bar['close'] == '2'
    assert bar['volume'] == volume
    for op in ('get-order-book', 'get-recent-trades', 'get-ticker'):
        assert run(S + 'market ' + op + ' --symbol BTC-USDT', '') == 0


def test_catalog_and_identity(api: Wire) -> None:
    api.reply(good([SPEC, SPEC | {'expireDate': MS}]), good(SPEC | {'isInverse': True}))
    assert run(F + 'market get-instruments', '') == 0
    assert run(CLOSE, '--check') == 1
    api.host = 'api.kucoin.com'
    api.reply(good([SPOT]), good(SPOT | {'enableTrading': False}))
    assert run(S + 'market get-instruments', '') == 0
    assert run(CASH, '--check') == 1


@pytest.mark.parametrize(
    'cmd',
    [
        ENTRY,
        ENTRY + ' --leverage 2.5',
        ENTRY + ' --leverage 5 --tp 90 --sl 110 --tp-type mark',
        CLOSE + ' --leverage 2',
        ENTRY + ' --leverage 3 --tp 95 --tp-limit 96',
    ],
)
def test_no_silent_change(api: Wire, cmd: str) -> None:
    if cmd in (ENTRY, ENTRY + ' --leverage 2.5'):
        with pytest.raises(SystemExit) as error:
            run(cmd, '')
        assert error.value.code == 2
    else:
        assert run(cmd, '') == 3
    assert not api.calls


@pytest.mark.parametrize(
    ('reply', 'exit_code'),
    [
        (good({'orderId': '18'}), 0),
        (good({'clientOid': 'OTHER', 'orderId': '18'}), 6),
        (good({}), 6),
        ({'code': '400100'}, 4),
        (TimeoutError(), 6),
    ],
)
def test_protected_order(
    api: Wire, reply: object, exit_code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = ENTRY + ' --leverage 3 --tp 95 --tp-type mark --sl 115 --sl-type mark --post-only'
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(*map(good, [SPEC, SPEC, MODE, MARGIN]), reply)
    assert run(cmd) == exit_code
    assert len(api.calls) == 5
    method, url, h, b = api.calls[-1]
    assert method == 'POST'
    assert url.endswith('/api/v1/st-orders')
    assert h['KC-API-PASSPHRASE'] == signed(b'fake-pass')
    assert h['KC-API-KEY-VERSION'] == '2'
    assert h['KC-API-SIGN'] == signed(
        (h['KC-API-TIMESTAMP'] + 'POST/api/v1/st-orders').encode() + b
    )
    body = api.body()
    assert body['triggerStopUpPrice'] == '115'
    assert body['triggerStopDownPrice'] == '95'
    assert body['stopPriceType'] == 'MP'
    assert body['positionSide'] == 'SHORT'
    assert body['leverage'] == 3
    assert body['size'] == 2
    assert body['postOnly']
    result = capsys.readouterr()
    assert 'fake-' not in result.out + result.err
    assert ('vt --venue kucoin trade get-order' in result.out) == (exit_code != 4)


def test_net_close(api: Wire) -> None:
    api.login()
    api.reply(*map(good, [SPEC, SPEC, {'positionMode': 0}, MARGIN, [POS], {'orderId': '44'}]))
    assert run(CLOSE + ' --position-mode one-way') == 0
    data = api.body()
    assert data['reduceOnly'] is True
    assert data['positionSide'] == 'BOTH'
    assert 'leverage' not in data
    assert api.calls[-1][1].endswith('/api/v1/orders')


@pytest.mark.parametrize(
    'difference',
    [{'currentQty': 1}, {'currentQty': -1}, {'crossMode': False}, {'positionSide': 'LONG'}],
)
def test_conflicts(api: Wire, difference: dict[str, object]) -> None:
    api.login()
    api.reply(*map(good, [SPEC, SPEC, {'positionMode': 0}, MARGIN, [POS | difference]]))
    assert run(CLOSE + ' --position-mode one-way') == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_cancel_and_reads(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(*map(good, [SPEC, SPEC, MODE, ORDER, {'cancelledOrderIds': ['1234']}]))
    assert run(F + 'trade cancel-order --symbol XBTUSDTM --order-ids 1234') == 0
    assert api.calls[-1][0] == 'DELETE'
    for cmd, replies in [
        ('account get-position-mode', [MODE]),
        ('account get-margin-mode --symbol XBTUSDTM', [MARGIN]),
        ('account get-positions --symbol XBTUSDTM', [[POS]]),
        ('account get-balance', [{'currency': 'USDT', 'uid': 'PRIVATE'}]),
        ('account get-fee-rates --symbol XBTUSDTM', [SPEC, FEE]),
        (
            'account get-max-order-size --symbol XBTUSDTM --price 100 --leverage 5',
            [SPEC, {'symbol': SYM, 'maxBuyOpenSize': 4, 'maxSellOpenSize': 0}],
        ),
        ('trade get-order --symbol XBTUSDTM --client-id ABC123', [ORDER]),
        ('trade get-open-orders --symbol XBTUSDTM', [{'items': [ORDER]}]),
        (
            'trade get-open-algo-orders --symbol XBTUSDTM',
            [
                {
                    'items': [
                        ORDER
                        | {
                            'stop': 'down',
                            'stopPriceType': 'TP',
                            'stopPrice': '99',
                            'stopTriggered': False,
                        }
                    ]
                }
            ],
        ),
        ('trade get-fills --symbol XBTUSDTM', [{'items': [ORDER]}]),
    ]:
        api.reply(*map(good, replies))
        assert run(F + cmd, '') == 0
        _, url, h, _ = api.calls[-1]
        u = urlsplit(url)
        assert h['KC-API-SIGN'] == signed(
            (h['KC-API-TIMESTAMP'] + 'GET' + u.path + ('?' + u.query if u.query else '')).encode()
        )
    api.host = 'api.kucoin.com'
    api.reply(good({'permission': 'General,Futures', 'apiKey': 'PRIVATE'}))
    assert run(F + 'account get-permissions', '') == 0
    assert 'PRIVATE' not in capsys.readouterr().out


def test_cash_order(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    api.reply(*map(good, [SPOT, {'orderId': 'A1'}, SO, SPOT, SO, {'orderId': 'A1'}]))
    assert run(CASH) == 0
    lookup = json.loads(capsys.readouterr().out)['lookup']
    assert api.body()['funds'] == '10'
    assert 'size' not in api.body()
    assert run(lookup.removeprefix('vt '), '') == 0
    assert run(S + 'trade cancel-order --symbol BTC-USDT --order-ids A1') == 0
    assert api.calls[-1][0] == 'DELETE'


def test_cash_history(api: Wire) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    api.reply(
        *map(
            good,
            [
                [{'currency': 'USDT', 'type': 'trade'}],
                SPOT,
                [FEE | {'symbol': 'BTC-USDT'}],
                [SO],
                {'items': [TRADE | {'symbol': 'BTC-USDT', 'orderId': 'A1'}]},
                SO,
            ],
        )
    )
    for cmd in (
        'account get-balance',
        'account get-fee-rates --symbol BTC-USDT',
        'trade get-open-orders --symbol BTC-USDT',
        'trade get-fills --symbol BTC-USDT',
        'trade get-order --client-id ABC123 --symbol BTC-USDT',
    ):
        assert run(S + cmd, '') == 0


KC_EXIT = S + 'trade place-algo-order --symbol BTC-USDT --side sell --unit base --quantity 1 '
KC_DETAIL = S + 'trade get-algo-order --symbol BTC-USDT --algo-type stop --algo-id vs1'
KC_OPEN = S + 'trade get-open-algo-orders --symbol BTC-USDT --algo-type stop'
KC_CANCEL = S + 'trade cancel-algo-order --symbol BTC-USDT --algo-type stop --algo-id vs1'
KC_STOP = {
    'id': 'vs1',
    'clientOid': 'cash1',
    'symbol': 'BTC-USDT',
    'status': 'NEW',
    'stop': 'loss',
    'tradeType': 'TRADE',
    'type': 'limit',
    'side': 'sell',
    'size': '1.00000000000000000000',
    'price': '89',
    'stopPrice': '90',
    'userId': 'sensitive',
}


@pytest.mark.parametrize('args', ['--sl 90 --sl-limit 89', '--tp 110'])
@pytest.mark.parametrize('case', ['accepted', 'uncertain'])
def test_native_cash_stop(
    api: Wire, args: str, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    api.reply(
        good(SPOT),
        good({'price': '100'}),
        good({'orderId': 'vs1'}) if case == 'accepted' else TimeoutError(),
    )
    assert run(KC_EXIT + args) == (0 if case == 'accepted' else 6)
    result = json.loads(capsys.readouterr().out)
    assert result['algoType'] == 'stop'
    assert result['protectionVerified'] is False
    assert len(api.calls) == 3
    assert api.calls[-1][1].endswith('/api/v1/stop-order')
    body = api.body()
    assert body['stop'] == ('entry' if '--tp' in args else 'loss')
    assert body['tradeType'] == 'TRADE'
    assert body['size'] == '1'
    assert body['type'] == ('market' if '--tp' in args else 'limit')
    assert ('price' in body) == ('--sl' in args)
    stop = KC_STOP | body | {'clientOid': result['algoClOrdId']}
    api.reply(good(stop if case == 'accepted' else [stop]))
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    readback = capsys.readouterr().out
    assert 'sensitive' not in readback
    item = json.loads(readback)['data'][0]
    assert item['algoId'] == 'vs1'
    assert item['state'] == 'live'
    assert item['quantityUnit'] == 'base'


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (good({'cancelledOrderIds': ['vs1']}), 0),
        (good({'cancelledOrderIds': ['vs1', 'vs2']}), 6),
        (TimeoutError(), 6),
    ],
)
def test_cash_stop_cancel(
    api: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    api.reply(good(SPOT), good(KC_STOP), reply)
    assert run(KC_CANCEL) == code
    output = json.loads(capsys.readouterr().out)
    assert output['lookup'].removeprefix('vt ') == KC_DETAIL
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'DELETE']
    assert api.calls[-1][1].endswith('/api/v1/stop-order/vs1')


@pytest.mark.parametrize(
    'change',
    [
        {'tradeType': 'MARGIN_TRADE'},
        {'symbol': 'ETH-USDT'},
        {'id': 'other'},
        {'status': 'TRIGGERED'},
        {'stopTriggerTime': 123},
    ],
)
def test_invalid_cash_stop(api: Wire, change: dict[str, object]) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    api.reply(good(SPOT), good(KC_STOP | change))
    assert run(KC_CANCEL) == 1
    assert len(api.calls) == 2


def test_cash_stop_list(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    page = {'items': [KC_STOP], 'pageSize': 20, 'currentPage': 1, 'totalNum': 1}
    api.reply(
        good(page),
        good(page | {'totalNum': 2, 'items': [KC_STOP, KC_STOP]}),
        good(page | {'totalNum': 2}),
    )
    assert run(KC_OPEN, '') == 0
    assert api.params()['tradeType'] == ['TRADE']
    assert json.loads(capsys.readouterr().out)['possiblyTruncated'] is False
    assert run(KC_OPEN, '') == 1
    assert run(KC_OPEN, '') == 1
    assert run(KC_OPEN.replace('stop', 'unknown'), '') != 0


GROUP = {'orderId': 'group1', 'clientOid': 'ref', 'symbol': 'BTC-USDT', 'status': 'NEW'}
MEMBER = {
    'symbol': 'BTC-USDT',
    'side': 'sell',
    'status': 'NEW',
    'size': '1.00000000000000000000',
    'price': '110',
    'stopPrice': '110',
}
DETAIL = GROUP | {
    'orders': [
        MEMBER | {'id': 'first'},
        MEMBER | {'id': 'second', 'stopPrice': '90', 'price': '89'},
    ]
}
CANCEL_GROUP = KC_CANCEL.replace('stop', 'oco').replace('vs1', 'group1')


@pytest.mark.parametrize('side', ['buy', 'sell'])
def test_kucoin_bracket(api: Wire, side: str, capsys: pytest.CaptureFixture[str]) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    cmd = KC_EXIT.replace('sell', side)
    args = '--bracket 110 90 89' if side == 'sell' else '--bracket 90 110 111'
    assert run(cmd + '--bracket 110 90' if side == 'sell' else cmd + '--bracket 90 110') == 3
    assert not api.calls
    capsys.readouterr()
    api.reply(*map(good, [SPOT, {'price': '100'}, {'orderId': 'group1'}, DETAIL]))
    assert run(cmd + args) == 0
    assert api.calls[-1][1].endswith('/api/v3/oco/order')
    body = api.body()
    assert body['side'] == side
    assert body['tradeType'] == 'TRADE'
    assert [body[k] for k in ('price', 'stopPrice', 'limitPrice')] == args.split()[1:]
    placed = json.loads(capsys.readouterr().out)
    assert placed['algoId'] == 'group1'
    assert placed['algoType'] == 'oco'
    assert run(placed['lookup'].removeprefix('vt '), '') == 0
    assert api.calls[-1][1].endswith('/oco/order/details/group1')


@pytest.mark.parametrize(
    ('ids', 'code'),
    [
        (['second', 'first'], 0),
        (['first'], 6),
        (['group1'], 6),
        (['first', 'first'], 6),
        (['other', 'first'], 6),
    ],
)
def test_kucoin_oco_receipt(api: Wire, ids: list[str], code: int) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    api.reply(*map(good, [SPOT, DETAIL, {'cancelledOrderIds': ids}]))
    assert run(CANCEL_GROUP) == code
    assert api.calls[-1][1].endswith('/oco/order/group1')
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'DELETE']


def test_kucoin_oco_reconcile(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    page = {'items': [GROUP], 'currentPage': 1, 'pageSize': 20, 'totalNum': 1}
    api.reply(*map(good, [page, GROUP, DETAIL]))
    assert run(KC_OPEN.replace('stop', 'oco'), '') == 0
    capsys.readouterr()
    assert 'tradeType' not in api.params()
    assert (
        run(KC_DETAIL.replace('stop', 'oco').replace('--algo-id vs1', '--algo-client-id ref'), '')
        == 0
    )
    result = json.loads(capsys.readouterr().out)['data'][0]
    assert [item['id'] for item in result['orders']] == ['first', 'second']
    for change in (
        {'id': 'first'},
        {'symbol': 'OTHER'},
        {'status': 'FILLED'},
        {'side': 'buy'},
        {'size': '2'},
    ):
        api.reply(
            good(SPOT),
            good(GROUP | {'orders': [MEMBER | {'id': 'first'}, MEMBER | {'id': 'other'} | change]}),
        )
        assert run(CANCEL_GROUP) == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_cash_client_reference(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.host = 'api.kucoin.com'
    api.login()
    api.reply(good(SPOT), TimeoutError(), good(SO | {'clientOid': 'ref-01'}))
    assert run(CASH + ' --client-id ref-01') == 6
    result = json.loads(capsys.readouterr().out)
    assert result['clOrdId'] == 'ref-01'
    assert api.body()['clientOid'] == 'ref-01'
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    assert '/client-order/ref-01' in api.calls[-1][1]
    assert len(api.calls) == 3


def test_derivative_client_reference(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(*map(good, [SPEC, SPEC, MODE, MARGIN]), TimeoutError())
    assert run(ENTRY + ' --leverage 3' + ' --client-id ' + reference('kucoin')) == 6
    check_reference(api, json.loads(capsys.readouterr().out))
    assert not api.queue


@pytest.mark.parametrize('cash', [True, False])
def test_weekly_grid(api: Wire, capsys: pytest.CaptureFixture[str], *, cash: bool) -> None:
    start = 1704067200000
    if cash:
        api.host = 'api.kucoin.com'
    first = start + (3 if cash else 0) * 86400000
    following = first + 7 * 86400000
    api.reply(
        good(SPOT if cash else SPEC),
        good([[first // 1000, 1, 1, 3, 1, 50, 100] if cash else [first, 1, 3, 1, 1, 50, 100]]),
    )
    cmd = (S if cash else F) + 'market get-candles --symbol ' + ('BTC-USDT' if cash else SYM)
    assert (
        run(
            cmd
            + f' --interval 1w --limit 1 --start-time {start} --end-time {start + 14 * 86400000}',
            '',
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result['remainingWindows'][0]['startMs'] == following
    assert api.params()['startAt' if cash else 'from'] == [str(first // 1000 if cash else first)]
    assert api.params()['endAt' if cash else 'to'] == [
        str(following // 1000 if cash else following - 1)
    ]


def test_funding_period_before_slice(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    cmd = (
        F
        + f'market get-funding-rate-history --symbol {SYM} --start-time {MS} --end-time {MS + 40} --limit 1'
    )
    item = {'symbol': SYM, 'fundingRate': '0.001', 'timepoint': MS + 39}
    api.reply(good(SPEC), good([item, item | {'timepoint': MS}]))
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert api.params()['from'] == [str(MS)]
    assert api.params()['to'] == [str(MS + 39)]
    assert result['remainingWindows'] == [{'startMs': MS, 'endMs': MS + 39}]
    for bad in [MS - 1, MS + 39, MS + 40]:
        api.reply(good(SPEC), good([item, item | {'timepoint': bad}]))
        assert run(cmd, '') == 1
