"""Kraken spot alias, nonce and cash-only transaction tests."""

import asyncio
import base64
import hashlib
import hmac
import json
import shlex
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from votli.auth import profiles
from votli.exchanges.kraken.spot import KrakenSpot
from votli.products.spot import records

from tests.helpers import run
from tests.rest_helpers import Wire


P = '--venue kraken --product spot '
BUY = (
    P
    + 'trade place-order --symbol XBTUSD --side buy --unit quote --quantity 50 --order-type market'
)
OID = 'OABCDE-12345-123456'
CID = 'a' * 32
SYM = 'XBTUSD'
KEY = 'XXBTZUSD'
CANCEL = P + 'trade cancel-order --symbol XBTUSD --order-ids ' + OID
PAIR = {
    'altname': SYM,
    'wsname': 'XBT/USD',
    'aclass_base': 'currency',
    'aclass_quote': 'currency',
    'lot_multiplier': 1,
    'ordermin': '0.00006',
    'costmin': '0.5',
    'tick_size': '0.1',
    'lot_decimals': 8,
    'cost_decimals': 5,
    'status': 'online',
}
ORDER = {
    'status': 'open',
    'cl_ord_id': CID,
    'descr': {'pair': SYM, 'type': 'buy', 'leverage': 'none'},
    'vol': '0.1',
    'vol_exec': '0',
}
TRADE = {
    'pair': KEY,
    'ordertxid': OID,
    'margin': '0.0',
    'type': 'sell',
    'vol': '0.1',
    'price': '100',
}
BAR = [1700000000, '100', '102', '99', '101', '101', '0.1', 32]


def good(value: object) -> dict[str, object]:
    return {'error': [], 'result': value}


SPEC = good({KEY: PAIR})


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(KrakenSpot, 'new_id', staticmethod(lambda: CID))
    return Wire(monkeypatch, 'kraken', 'api.kraken.com')


def login() -> None:
    profiles.save('kraken', lambda: ('offline-key', base64.b64encode(b'local-only').decode()))


def verify(api: Wire) -> None:
    for method, url, h, b in api.calls:
        path = urlsplit(url).path
        if '/public/' in path:
            assert 'API-Key' not in h
            continue
        assert method == 'POST'
        assert h['API-Key'] == 'offline-key'
        digest = hashlib.sha256(str(json.loads(b)['nonce']).encode() + b).digest()
        assert (
            h['API-Sign']
            == base64.b64encode(
                hmac.digest(b'local-only', path.encode() + digest, 'sha512')
            ).decode()
        )


def test_cash_market(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(SPEC)
    assert run(P + 'market get-instruments', '') == 0
    capsys.readouterr()
    for op, data in [
        ('get-ticker', {'c': ['100.1', '1']}),
        ('get-order-book', {'asks': [['101', '1', 1700000001]], 'bids': [['99', '2', 1700000002]]}),
        ('get-recent-trades', [['102', '0.3', 1700000000.125, 'b', 'l', '', 42]]),
        ('get-candles', [BAR, [1700003600, *BAR[1:]]]),
    ]:
        api.reply(SPEC, good({KEY: data}))
        assert run(P + 'market ' + op + ' --symbol XBTUSD', '') == 0
        result = json.loads(capsys.readouterr().out)
        if op == 'get-candles':
            assert [i['closed'] for i in result['data']] == [True, False]
            assert result['data'][0]['volume'] == '0.1'
            assert result['data'][0]['quoteVolume'] is None
        if op == 'get-recent-trades':
            assert result['data'][0]['timestamp'] == 1700000000125
    verify(api)


def test_identity(api: Wire) -> None:
    api.reply(
        SPEC, good({'WRONG': {'c': ['100.1', '1']}}), good({KEY: PAIR | {'status': 'post_only'}})
    )
    assert run(P + 'market get-ticker --symbol XBTUSD', '') == 1
    assert run(BUY, '--check') != 0
    with pytest.raises(SystemExit) as error:
        run(CANCEL.replace(OID, '42'))
    assert error.value.code == 2
    assert len(api.calls) == 3


@pytest.mark.parametrize(
    ('policy', 'field', 'value'),
    [
        (' --time-in-force ioc', 'timeinforce', 'IOC'),
        (' --post-only', 'oflags', 'post'),
        (' --time-in-force fok', 'timeinforce', 'FOK'),
    ],
)
def test_limit(
    api: Wire, policy: str, field: str, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = (
        P
        + 'trade place-order --symbol XBTUSD --side sell --unit base --quantity 1 --order-type limit --price 100'
    )
    assert run(cmd + policy, '') == 0
    payload = json.loads(capsys.readouterr().out)['order']
    assert payload[field] == value
    assert 'leverage' not in payload
    assert run(BUY.replace('side buy', 'side sell'), '') == 3
    assert not api.calls


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (good({'txid': [OID]}), 0),
        ({'error': ['EOrder:Insufficient funds']}, 4),
        (good({'txid': [OID, OID]}), 6),
        ({'error': ['EService:Unavailable']}, 6),
        (TimeoutError(), 6),
    ],
)
def test_write_once(
    api: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    login()
    api.reply(SPEC, reply)
    assert run(BUY) == code
    assert api.body()['oflags'] == 'viqc'
    assert api.body()['cl_ord_id'] == CID
    assert len(api.calls) == 2
    result = capsys.readouterr()
    assert 'offline-key' not in result.out + result.err
    if code == 6:
        api.reply(SPEC, good({'open': {}}), good({'closed': {OID: ORDER | {'status': 'closed'}}}))
        assert run(json.loads(result.out)['lookup'].removeprefix('vt '), '') == 0
        assert int(str(api.body(-2)['nonce'])) < int(str(api.body()['nonce']))
        assert api.body()['cl_ord_id'] == CID
    verify(api)


@pytest.mark.parametrize(('count', 'code'), [(1, 0), (2, 6), (True, 6), (0, 6)])
def test_cancel(api: Wire, count: int, code: int) -> None:
    login()
    api.reply(SPEC, good({OID: ORDER}), good({'count': count}))
    assert run(CANCEL) == code
    assert api.calls[-1][1].endswith('/CancelOrder')
    assert api.body()['txid'] == OID
    assert api.body()['pair'] == SYM
    verify(api)


def test_margin_order(api: Wire) -> None:
    login()
    api.reply(SPEC, good({OID: ORDER | {'descr': {'pair': SYM, 'leverage': '2'}}}))
    assert run(CANCEL) == 1
    assert len(api.calls) == 2


def test_reads(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    login()
    api.reply(
        good({'BTC': '0.1', 'BTC.S': '1'}),
        SPEC,
        SPEC,
        good({'fees': {KEY: {'fee': '0.4'}}, 'fees_maker': {KEY: {'fee': '0.25'}}}),
        SPEC,
        good({'open': {OID: ORDER}}),
        SPEC,
        good({'trades': {'T1': TRADE}}),
    )
    for op in (
        'account get-balance',
        'account get-fee-rates --symbol XBTUSD',
        'trade get-open-orders --symbol XBTUSD',
        'trade get-fills --symbol XBTUSD',
    ):
        assert run(P + op, '') == 0
        data = json.loads(capsys.readouterr().out)['data']
        if 'fee-rates' in op:
            assert data == [{'maker': '0.0025', 'taker': '0.004'}]
        if 'balance' in op:
            assert data == [{'asset': 'BTC', 'balance': '0.1'}]
    verify(api)


FILL_HISTORY = P + 'trade get-fill-history --symbol XBTUSD'


def test_fill_history(
    api: Wire,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    login()
    end = 1_800_000_000_123
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    start = end - 7 * 86_400_000
    api.reply(
        SPEC,
        good(
            {
                'count': 0,
                'trades': {
                    'T1': TRADE | {'time': 1_800_000_000.1229, 'private': 'sensitive'},
                    'T2': TRADE | {'time': 1_800_000_000.123},
                },
                'cursor': {'next': 'opaque+/'},
            }
        ),
        good(
            {
                'trades': {
                    'T3': TRADE | {'time': start / 1000, 'pair': SYM},
                    'T4': TRADE | {'time': (start - 1) / 1000},
                },
                'cursor': {'next': None},
            }
        ),
    )
    assert run(FILL_HISTORY, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert [(i['tradeId'], i['tradeTimeMs']) for i in report['data']] == [
        ('T1', end - 1),
        ('T3', start),
    ]
    assert 'sensitive' not in str(report)
    assert api.body(1)['start'] == start // 1000 - 1
    assert api.body(1)['type'] == 'no position'
    assert api.body(1)['consolidate_taker'] is False
    assert api.body(2)['cursor'] == 'opaque+/'
    verify(api)


@pytest.mark.parametrize('update', [{'margin': '1'}, {'pair': 'XETHZUSD'}, {'time': 0}, {}])
def test_incomplete_fill_history(
    api: Wire,
    monkeypatch: pytest.MonkeyPatch,
    update: dict[str, object],
) -> None:
    login()
    end = 1_800_000_000_123
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    page = good(
        {'trades': {'T1': TRADE | {'time': 1_800_000_000.1229} | update}, 'cursor': {'next': 'dup'}}
    )
    api.reply(SPEC, page, page)
    assert run(FILL_HISTORY + ' --export-dir .', '') == 1
    assert len(api.calls) == (2 if update else 3)
    assert not list(Path().glob('*.json'))
    verify(api)


CLOSED_HISTORY = P + 'trade get-order-history --symbol XBTUSD'


def test_closed_history(
    api: Wire, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    login()
    end = 1_800_000_000_123
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    start = end - 7 * 86_400_000
    data = ORDER | {
        'opentm': start // 1000 - 10,
        'closetm': start / 1000,
        'status': 'canceled',
        'vol_exec': '0.03',
        'userref': 'sensitive',
    }
    api.reply(
        SPEC,
        good(
            {
                'closed': {
                    'OABC01-12345-123456': data
                    | {'descr': {'pair': 'XETHZUSD', 'leverage': 'none'}},
                    'OABC02-12345-123456': data | {'descr': {'pair': KEY, 'leverage': '3:1'}},
                    'OABC03-12345-123456': data | {'closetm': end / 1000},
                },
                'cursor': {'next': 'abc+/'},
                'count': 0,
            }
        ),
        good({'closed': {OID: data}, 'cursor': {}}),
    )
    assert run(CLOSED_HISTORY, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert 'sensitive' not in str(report)
    assert report['count'] == 1
    assert report['excluded'] == 2
    assert report['source'] == '/0/private/ClosedOrders'
    assert report['windowField'] == 'closedMs'
    record = report['data'][0]
    assert record['ordId'] == OID
    assert record['state'] == 'canceled'
    assert record['closedMs'] == start
    assert record['accFillSz'] == '0.03'
    assert api.body(1)['closetime'] == 'close'
    assert 'pair' not in api.body(1)
    assert api.body(2)['cursor'] == 'abc+/'
    verify(api)


@pytest.mark.parametrize('update', [{'status': 'open'}, {'closetm': None}, {'vol_exec': '100'}, {}])
def test_invalid_closed_history(
    api: Wire, monkeypatch: pytest.MonkeyPatch, update: dict[str, object]
) -> None:
    login()
    end = 1_800_000_000_123
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    page = good(
        {
            'closed': {OID: ORDER | {'status': 'expired', 'closetm': 1_800_000_000.0} | update},
            'cursor': {'next': 'dup'},
        }
    )
    api.reply(SPEC, page, page)
    assert run(CLOSED_HISTORY + ' --export-dir .', '') == 1
    assert not list(Path().glob('*.json'))
    verify(api)


USD = good({'ZUSD': {'aclass': 'currency', 'altname': 'USD'}})
LEDGER = {
    'asset': 'ZUSD',
    'aclass': 'currency',
    'time': 1_800_000_000.0012,
    'type': 'trade',
    'amount': '-24.5000',
    'fee': '0.0490',
    'account_id': 'sensitive',
}


def test_ledger(
    api: Wire, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    login()
    end = 1_800_000_000_123
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    api.reply(
        USD,
        good({'ledger': {'L1': LEDGER}, 'cursor': {'next': 'abc+/'}}),
        good({'ledger': {'L2': LEDGER | {'time': end / 1000}}}),
    )
    assert run(P + 'account get-bills --asset USD', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 1
    assert result['asset'] == 'USD'
    assert result['scope'] == 'default wallet'
    entry = result['data'][0]
    assert entry['nativeAsset'] == 'ZUSD'
    assert entry['fee'] == '0.0490'
    assert entry['amount'] == '-24.5000'
    assert entry['eventMs'] == 1_800_000_000_001
    assert 'sensitive' not in str(result)
    assert api.params(0)['asset'] == ['USD']
    assert api.body(1)['asset'] == 'ZUSD'
    assert api.body(2)['cursor'] == 'abc+/'
    verify(api)


@pytest.mark.parametrize(
    'update', [{'asset': 'ZGBP'}, {'asset': 'ZUSD.S'}, {'aclass': 'tokenized_asset'}]
)
def test_foreign_ledger(api: Wire, monkeypatch: pytest.MonkeyPatch, update: dict[str, str]) -> None:
    login()
    end = 1_800_000_000_123
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    api.reply(USD, good({'ledger': {'L1': LEDGER | update}}))
    assert run(P + 'account get-bills --asset USD --export-dir .', '') == 1
    assert not list(Path().glob('*.json'))
    verify(api)


AMEND = P + 'trade amend-order --symbol XBTUSD --order-id ' + OID
RESTING = ORDER | {
    'descr': {'pair': KEY, 'type': 'buy', 'leverage': 'none', 'ordertype': 'limit', 'price': '99'},
    'price': '0',
    'oflags': 'fciq,post',
}


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (good({'amend_id': 'TEZA4R-DSDGT-IJBOJK'}), 0),
        (good({}), 6),
        (good({'amend_id': 'xxx', 'txid': 'other'}), 6),
        (TimeoutError(), 6),
    ],
)
def test_amend(api: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]) -> None:
    login()
    api.reply(SPEC, good({OID: RESTING}), reply)
    assert run(AMEND + ' --price 100 --quantity 0.2 --unit base') == code
    report = json.loads(capsys.readouterr().out)
    if code == 0:
        assert report['amendId'] == 'TEZA4R-DSDGT-IJBOJK'
    assert report['lookup'].endswith('--order-id ' + OID)
    assert len(api.calls) == 3
    assert api.calls[-1][1].endswith('/AmendOrder')
    assert api.body()['limit_price'] == '100'
    assert api.body()['order_qty'] == '0.2'
    assert api.body()['post_only'] is True
    assert api.body()['txid'] == OID
    verify(api)


def test_amend_volume_only(api: Wire) -> None:
    login()
    api.reply(SPEC, good({OID: RESTING}), good({'amend_id': 'TEST-1'}))
    assert run(AMEND + ' --quantity 0.2 --unit base') == 0
    assert 'limit_price' not in api.body()
    assert 'post_only' not in api.body()
    verify(api)


OTHER_TX = '9K6KFS-5H3PL-XBRC7A'
ADD_BATCH = (
    P
    + 'trade place-batch-orders --symbol XBTUSD --side buy --order 99 0.2 --order 98 0.3 --unit base'
)


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (good({'orders': [{'txid': OID}, {'txid': OTHER_TX}]}), 0),
        (good({'orders': [{'txid': OID}, {'error': 'EOrder:Insufficient funds'}]}), 5),
        (good({'orders': [{'txid': OID}, {'txid': OID}]}), 6),
        (good({'orders': [{'txid': OID}]}), 6),
        (TimeoutError(), 6),
    ],
)
def test_kraken_batch(
    api: Wire,
    monkeypatch: pytest.MonkeyPatch,
    reply: object,
    code: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    login()
    ids = iter([CID, 'b' * 32])
    monkeypatch.setattr(KrakenSpot, 'new_id', staticmethod(lambda: next(ids)))
    api.reply(SPEC, reply)
    assert run(ADD_BATCH) == code
    report = json.loads(capsys.readouterr().out)
    if code == 0:
        assert report['results'][1]['lookup'].endswith('--order-id ' + OTHER_TX)
    assert len(api.calls) == 2
    assert api.calls[-1][1].endswith('/AddOrderBatch')
    body = json.loads(api.calls[-1][3])
    assert body['pair'] == SYM
    assert [i['volume'] for i in body['orders']] == ['0.2', '0.3']
    assert all('pair' not in i for i in body['orders'])
    verify(api)


@pytest.mark.parametrize(('count', 'code'), [(2, 0), (1, 6), (True, 6), (3, 6)])
def test_kraken_cancel_batch(api: Wire, count: int, code: int) -> None:
    login()
    api.reply(SPEC, good({OID: ORDER, OTHER_TX: ORDER}), good({'count': count}))
    assert run(CANCEL + ' ' + OTHER_TX) == code
    assert len(api.calls) == 3
    assert api.body(1)['txid'] == OID + ',' + OTHER_TX
    assert api.body()['orders'] == [OID, OTHER_TX]
    assert api.calls[-1][1].endswith('/CancelOrderBatch')
    verify(api)


def test_no_cancel_userref_or_group(api: Wire) -> None:
    login()
    with pytest.raises(SystemExit):
        run(CANCEL + ' 42')
    assert not api.calls
    api.reply(SPEC, good({OID: ORDER, OTHER_TX: ORDER | {'group_id': 'other'}}))
    assert run(CANCEL + ' ' + OTHER_TX) == 1
    assert len(api.calls) == 2


GROUP = 'GABCDE-12345-123456'
CHILD = 'OABCDE-12345-123458'
PROTECTED = (
    P
    + 'trade place-order --symbol XBTUSD --side buy --order-type limit --unit base --quantity 1 --price 100 --sl 90 --sl-limit 89'
)


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (good({'group_id': GROUP, 'order_ids': [OTHER_TX, OID, CHILD]}), 0),
        (good({'group_id': GROUP, 'order_ids': [OTHER_TX, OID, OID]}), 6),
        (good({'group_id': GROUP, 'order_ids': [OTHER_TX, OID]}), 6),
        (good({'group_id': GROUP, 'order_ids': [GROUP, OID, CHILD]}), 6),
        (good({'order_ids': [OTHER_TX, OID, CHILD]}), 6),
        ({'error': ['EOrder:Insufficient funds']}, 4),
        (TimeoutError(), 6),
    ],
)
def test_bracket_receipt(
    api: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    login()
    api.reply(SPEC, reply)
    assert run(PROTECTED + ' --tp 110 --post-only') == code
    result = json.loads(capsys.readouterr().out)
    assert result['protectionVerified'] is False
    assert result['ordId'] is None
    assert result['lookup'].endswith('--client-id ' + CID)
    if code == 0:
        assert result['groupId'] == GROUP
        assert result['groupOrderIds'] == [OTHER_TX, OID, CHILD]
    else:
        assert 'groupId' not in result
    assert len(api.calls) == 2
    assert api.calls[-1][1].endswith('/AddGroup')
    body = json.loads(api.calls[-1][3])
    assert body['group_type'] == 'bracket'
    entry = body['primary_order']
    assert entry['cl_ord_id'] == CID
    assert entry['oflags'] == 'post'
    tp, sl = body['orders']
    assert len({CID, tp['cl_ord_id'], sl['cl_ord_id']}) == 3
    assert tp['ordertype'] == 'take-profit'
    assert tp['price'] == '110'
    assert 'price2' not in tp
    assert sl['ordertype'] == 'stop-loss-limit'
    assert sl['price'] == '90'
    assert sl['price2'] == '89'
    for child in (tp, sl):
        assert child['type'] == 'sell'
        assert child['volume'] == entry['volume']
        assert child['pair'] == entry['pair']
        assert child['trigger'] == 'last'
        assert not {'oflags', 'leverage', 'userref'} & child.keys()
    verify(api)


def test_oto_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BUY + ' --sl 90') == 3
    assert run(PROTECTED + ' --time-in-force ioc') == 3
    assert not api.calls
    capsys.readouterr()
    login()
    api.reply(
        SPEC,
        good({KEY: {'c': ['100.1', '1']}}),
        good({'group_id': GROUP, 'order_ids': [OTHER_TX, OID]}),
    )
    assert run(BUY.replace('quote', 'base').replace('side buy', 'side sell') + ' --tp 90') == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt['groupId'] == GROUP
    assert api.body()['group_type'] == 'oto'
    assert json.loads(api.calls[-1][3])['orders'][0]['type'] == 'buy'
    verify(api)


def test_group_role_and_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    login()
    template = ORDER | {
        'group_role': 'template',
        'group_id': GROUP,
        'descr': {
            'pair': SYM,
            'leverage': 'none',
            'type': 'sell',
            'ordertype': 'stop-loss-limit',
            'price': '90',
            'price2': '89',
        },
    }
    api.reply(SPEC, good({OID: template}))
    assert run(P + 'trade get-order --symbol XBTUSD --order-id ' + OID, '') == 0
    item = json.loads(capsys.readouterr().out)['data'][0]
    assert item['state'] == 'template'
    assert item['group_id'] == GROUP
    assert item['triggerPrice'] == '90'
    assert item['limitPrice'] == '89'
    for cmd in (CANCEL, AMEND + ' --price 105'):
        api.reply(SPEC, good({OID: RESTING | {'group_role': 'primary', 'group_id': GROUP}}))
        assert run(cmd) == 3
    assert all(
        '/Add' not in url and '/Amend' not in url and '/Cancel' not in url
        for _, url, _, _ in api.calls
    )


CASH_EXIT = (
    P
    + 'trade place-algo-order --symbol XBTUSD --side sell --quantity 0.1 --unit base --tp 110 --tp-limit 109'
)


@pytest.mark.parametrize('pair', [False, True])
@pytest.mark.parametrize('case', ['accepted', 'timeout', 'rejected'])
def test_cash_exits(api: Wire, pair: bool, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    login()
    reply = good({'group_id': GROUP, 'order_ids': [OID, CHILD]} if pair else {'txid': [OID]})
    api.reply(
        SPEC,
        good({KEY: {'c': ['100', '1']}}),
        {
            'accepted': reply,
            'timeout': TimeoutError(),
            'rejected': {'error': ['EOrder:Insufficient funds']},
        }[case],
    )
    assert (
        run(CASH_EXIT + (' --sl 90' if pair else ''))
        == {'accepted': 0, 'timeout': 6, 'rejected': 4}[case]
    )
    assert len(api.calls) == 3
    verify(api)
    body = json.loads(api.calls[-1][3])
    receipt = json.loads(capsys.readouterr().out)
    assert receipt['protectionVerified'] is False
    if pair:
        assert api.calls[-1][1].endswith('/AddGroup')
        assert body['group_type'] == 'oco'
        assert 'primary_order' not in body
        profit, loss = body['orders']
        assert loss['type'] == 'sell'
        assert loss['volume'] == '0.1'
        assert loss['ordertype'] == 'stop-loss'
        assert loss['price'] == '90'
        assert loss['cl_ord_id'] != CID
        if case == 'accepted':
            assert receipt['groupId'] == GROUP
            assert receipt['groupOrderIds'] == [OID, CHILD]
            assert receipt['groupLookups'] == [
                f'vt {P}trade get-order --symbol XBTUSD --order-id {i}' for i in (OID, CHILD)
            ]
            assert receipt['ordId'] is None
    else:
        assert api.calls[-1][1].endswith('/AddOrder')
        profit = body
    assert profit['type'] == 'sell'
    assert profit['price'] == '110'
    assert profit['price2'] == '109'
    assert profit['cl_ord_id'] == CID
    assert profit['volume'] == '0.1'
    assert profit['ordertype'] == 'take-profit-limit'


GROUP_CANCEL = P + 'trade cancel-algo-order --symbol XBTUSD --algo-id ' + GROUP + ' --algo-type '
SECONDARY = 'OABCDE-12345-123459'


def member(kind: str, role: str) -> dict[str, object]:
    return ORDER | {
        'group_id': GROUP,
        'group_type': kind,
        'group_role': role,
        'descr': {
            'type': 'buy' if role == 'primary' else 'sell',
            'pair': KEY,
            'leverage': 'none',
            'ordertype': 'limit',
            'price': '100',
        },
    }


@pytest.mark.parametrize(
    ('kind', 'roles'),
    [
        ('oco', ['child', 'child']),
        ('oto', ['primary', 'template']),
        ('bracket', ['primary', 'template', 'template']),
        ('oto', ['secondary', 'secondary']),
        ('oto', ['primary', 'template', 'secondary', 'secondary']),
    ],
)
def test_group_cancel(
    api: Wire, capsys: pytest.CaptureFixture[str], kind: str, roles: list[str]
) -> None:
    login()
    book = {
        oid: member(kind, role)
        for oid, role in zip((OID, OTHER_TX, CHILD, SECONDARY), roles, strict=False)
    }
    if 'primary' in roles and 'secondary' in roles:
        book[OID]['vol_exec'] = '0.05'
    api.reply(
        SPEC, good({'open': book | {'other': ORDER}}), good({'order_ids': list(reversed(book))})
    )
    assert run(GROUP_CANCEL + kind) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['groupId'] == GROUP
    assert set(result['groupOrderIds']) == set(book)
    assert len(result['groupLookups']) == len(book)
    assert 'get-open-orders' in result['lookup']
    assert set(api.body()) == {'nonce', 'group_id'}
    assert api.body()['group_id'] == GROUP
    assert [urlsplit(c[1]).path.split('/')[-1] for c in api.calls] == [
        'AssetPairs',
        'OpenOrders',
        'CancelGroup',
    ]
    verify(api)


def test_kraken_group_preview(api: Wire) -> None:
    async def preview() -> None:
        async with KrakenSpot() as session:
            result = await session.trade.cancel_algo_order(
                symbol=SYM, algo_type='oto', algo_id=GROUP
            )
            assert result.final['status'] == 'preview'

    asyncio.run(preview())
    assert not api.calls
    api.reply(SPEC)
    assert run(GROUP_CANCEL + 'oco', '--check') == 0
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    'entry',
    [
        {},
        {OID: member('oco', 'child')},
        {OID: member('oco', 'child'), OTHER_TX: member('oto', 'template')},
        {OID: member('oco', 'child'), OTHER_TX: member('oco', 'primary')},
        {OID: member('oco', 'child'), OTHER_TX: member('oco', 'child') | {'status': 'closed'}},
        {
            OID: member('oco', 'child'),
            OTHER_TX: member('oco', 'child') | {'descr': {'pair': 'ETHUSD', 'leverage': 'none'}},
        },
    ],
)
def test_unclear_group_membership(api: Wire, entry: dict[str, object]) -> None:
    login()
    api.reply(SPEC, good({'open': entry}))
    assert run(GROUP_CANCEL + 'oco') == 1
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    'reply',
    [
        good({'order_ids': [OID]}),
        good({'order_ids': [OID, OID]}),
        good({'order_ids': [OID, CHILD]}),
        good({'order_ids': [OTHER_TX, OID], 'group_id': CHILD}),
        TimeoutError(),
    ],
)
def test_changed_group_stops(api: Wire, capsys: pytest.CaptureFixture[str], reply: object) -> None:
    login()
    book = {OID: member('oto', 'primary'), OTHER_TX: member('oto', 'template')}
    api.reply(SPEC, good({'open': book}), reply)
    assert run(GROUP_CANCEL + 'oto') == 6
    outcome = json.loads(capsys.readouterr().out)
    assert outcome['status'] == 'unknown'
    assert 'get-open-orders' in outcome['lookup']
    assert len(outcome['events'][0]['current']['groupLookups']) == 2
    assert len(api.calls) == 3


@pytest.mark.parametrize(
    'ref', ['ref-01', 'A' * 32, '6d1b345e-2821-40e2-ad83-4ecb18a06876', "desk'one"]
)
def test_cash_client_reference(api: Wire, capsys: pytest.CaptureFixture[str], ref: str) -> None:
    login()
    api.reply(SPEC, TimeoutError(), SPEC, good({'open': {OID: ORDER | {'cl_ord_id': ref}}}))
    assert run(BUY + ' --client-id ' + ref) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['clOrdId'] == ref
    assert api.body()['cl_ord_id'] == ref
    assert shlex.split(result['lookup'])[-1] == ref
    assert run(' '.join(shlex.split(result['lookup'])[1:]), '') == 0
    assert api.body()['cl_ord_id'] == ref
    assert len(api.calls) == 4
    verify(api)


@pytest.mark.parametrize('value', ['G' * 19, 'G' * 32, 'a' * 35, '非ASCII'])
def test_invalid_spot_reference(api: Wire, value: str) -> None:
    with pytest.raises(SystemExit):
        run(BUY + ' --client-id ' + value)
    assert not api.calls


@pytest.mark.parametrize(('cmd', 'key'), [(FILL_HISTORY, 'trades'), (CLOSED_HISTORY, 'closed')])
def test_explicit_history_dates(api: Wire, cmd: str, key: str) -> None:
    login()
    api.reply(SPEC, good({key: {}, 'count': 0}))
    assert run(cmd + ' --start-time 1767225601012 --end-time 1767225601013', '') == 0
    assert api.body(1)['start'] == 1767225600
    assert api.body(1)['end'] == 1767225602


def test_retained_range(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    start = 1704067200000
    hour = 3600000
    data = [[(start + i * hour) // 1000, *BAR[1:]] for i in range(4)]
    cmd = (
        P + f'market get-candles --symbol XBTUSD --start-time {start} --end-time {start + 2 * hour}'
    )
    api.reply(SPEC, good({KEY: data, 'last': data[-2][0]}))
    assert run(cmd, '') == 0
    out = json.loads(capsys.readouterr().out)
    assert api.params()['since'] == [str(start // 1000)]
    assert out['retentionLimit'] == 720
    assert not out['includesOpenCandle']
    assert [i['closed'] for i in out['data']] == [True, True]
    for invalid in [[*data, data[-1]], [data[0], data[0][:-1] + [33]], data[::-1]]:
        api.reply(SPEC, good({KEY: invalid}))
        assert run(cmd, '') == 1


def test_same_current_twice(
    api: Wire, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    start = 1704067200000
    monkeypatch.setattr('time.time_ns', lambda: (start + 123) * 1000000)
    live = [start // 1000, *BAR[1:]]
    api.reply(SPEC, good({KEY: [live, live], 'last': start // 1000}))
    cmd = (
        P + f'market get-candles --symbol XBTUSD --start-time {start} --end-time {start + 86400000}'
    )
    assert run(cmd, '') == 0
    out = json.loads(capsys.readouterr().out)
    assert out['count'] == 1
    assert out['includesOpenCandle']
    assert not out['data'][0]['closed']
    assert out['missingIntervals'] == 0
    assert not out['remainingWindows']


@pytest.mark.parametrize(
    ('flags', 'expect'),
    [
        (['query-open-trades', 'query-funds'], False),
        (['query-open-trades', 'query-funds', 'modify-trades'], True),
    ],
)
def test_key_permissions(
    api: Wire, capsys: pytest.CaptureFixture[str], flags: list[str], expect: bool
) -> None:
    login()
    api.reply(
        good(
            {
                'api_key': 'offline-key',
                'api_key_name': 'private-label',
                'ip_allowlist': ['private-address'],
                'iban': 'private-iban',
                'permissions': [*flags, 'private-unknown'],
            }
        )
    )
    assert run(P + 'account get-permissions', '') == 0
    streams = capsys.readouterr()
    assert 'private-' not in streams.out + streams.err
    assert 'offline-key' not in streams.out + streams.err
    result = json.loads(streams.out)
    expected_flags = {
        'authenticated': True,
        'scope': 'api_key',
        'tradeScope': 'spot_and_margin',
        'productEligibilityVerified': False,
        'canTrade': expect,
        'canReadOpenOrders': True,
        'canReadFunds': True,
        'canWithdraw': False,
    }
    assert expected_flags.items() <= result.items()
    assert 'canCancel' not in result
    assert len(api.calls) == 1
    verify(api)
    assert api.calls[0][1] == 'https://api.kraken.com/0/private/GetApiKeyInfo'
    assert set(json.loads(api.calls[0][3])) == {'nonce'}


def test_missing_key_permissions(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    login()
    api.reply(good({'api_key': 'offline-key'}))
    assert run(P + 'account get-permissions', '') == 0
    assert json.loads(capsys.readouterr().out)['canTrade'] is None


@pytest.mark.parametrize(
    'data', [{'api_key': 'other-key'}, {'permissions': 'modify-trades'}, {'permissions': [False]}]
)
def test_invalid_key_metadata(api: Wire, data: dict[str, object]) -> None:
    login()
    api.reply(good(data))
    assert run(P + 'account get-permissions', '') == 1


ICE = (
    P
    + 'trade place-order --symbol XBTUSD --side sell --unit base --quantity 1.5 --order-type limit --price 100 --display-quantity 0.1'
)


def test_iceberg(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    login()
    assert run(ICE, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['displayQuantity'] == '0.1'
    assert result['quantity'] == '1.5'
    assert result['order']['ordertype'] == 'iceberg'
    assert not api.calls
    api.reply(SPEC, good({'txid': [OID]}))
    assert run(ICE) == 0
    assert api.body()['displayvol'] == '0.1'
    assert api.body()['volume'] == '1.5'
    assert api.calls[-1][1].endswith('/AddOrder')
    assert len(api.calls) == 2
    verify(api)


def test_iceberg_guard(api: Wire) -> None:
    assert run(ICE + ' --post-only', '') == 3
    assert run(ICE + ' --sl 110', '') == 3
    assert not api.calls
    for cmd in (
        ICE.replace('1.5', '1.50000001'),
        ICE.replace('1.5', '0.0006').replace('0.1', '0.00004'),
        ICE.replace('0.1', '0.100000001'),
    ):
        api.reply(SPEC)
        assert run(cmd, '--check') == 1
    assert not api.queue


def test_iceberg_python(api: Wire) -> None:
    async def invoke() -> None:
        async with KrakenSpot() as ex:
            result = await ex.trade.place_order(
                symbol=SYM,
                side='buy',
                order_type='limit',
                price='100',
                quantity='1',
                unit='base',
                display_quantity='0.2',
                check=True,
            )
            assert result.final['displayQuantity'] == '0.2'

    api.reply(SPEC)
    asyncio.run(invoke())
