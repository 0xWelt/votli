"""Verify native HTX query bounds and identities on synthetic V5 pages."""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from votli import HTX
from votli.exchanges.htx import history

from tests.fixtures.htx import MS, SYM, v5
from tests.helpers import run
from tests.rest_helpers import Wire


COMMAND = '--venue htx trade get-fill-history --symbol BTC-USDT'
START = MS - 48 * 3_600_000 + 1
MID = (START + MS) // 2


def fill(i: int, stamp: int) -> dict[str, object]:
    return {
        'id': str(i),
        'trade_id': str(i + 20),
        'order_id': '33',
        'created_time': stamp,
        'contract_type': 'swap',
        'contract_code': SYM,
        'side': 'sell',
        'trade_price': '122.12',
        'trade_volume': '2',
        'trade_fee': '-0.11',
        'fee_currency': 'USDT',
    }


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    api.login()
    monkeypatch.setattr(history.time, 'time_ns', lambda: MS * 1_000_000)
    monkeypatch.setattr(history, 'sleep', AsyncMock())
    monkeypatch.setattr(history, 'LIMIT', 3)
    return api


def test_split_and_export(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    left = [fill(1, START), fill(2, MID)]
    right = [fill(3, MID + 1), fill(4, MS)]
    api.reply(v5([*right, left[1]]), v5(left), v5([right[0] | {'private': 'omit'}, right[1]]))
    assert run(COMMAND + ' --export-dir .', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert 'data' not in report
    assert report['source'] == '/v5/trade/order/details'
    assert report['startMs'] == START
    assert report['endMs'] == MS + 1
    assert report['instId'] == SYM
    assert report['quantityUnit'] == 'contract'
    assert report['count'] == 4
    assert json.loads(Path(report['file']).read_text())['data'] == list(reversed(left + right))
    assert len(api.calls) == 3
    for i, (lo, hi) in enumerate([(START, MS), (START, MID), (MID + 1, MS)]):
        assert api.calls[i][0] == 'GET'
        assert api.calls[i][1].split('?')[0] == 'https://api.hbdm.com/v5/trade/order/details'
        assert api.params(i)['contract_code'] == [SYM]
        assert api.params(i)['start_time'] == [str(lo)]
        assert api.params(i)['end_time'] == [str(hi)]
        assert api.params(i)['limit'] == ['3']


@pytest.mark.parametrize(
    'bad',
    [
        [fill(1, MS + 1)],
        [fill(1, START - 1)],
        [fill(1, MS) | {'contract_type': 'quarter'}],
        [fill(1, MS) | {'contract_code': 'ETH-USDT'}],
        [fill(1, MS) | {'trade_fee': None}],
        [fill(1, MS) | {'trade_id': ''}],
        [fill(1, MS), fill(1, MS)],
        [fill(1, MS), fill(2, MS) | {'trade_id': '21'}],
        [fill(i, MS) for i in range(1, 5)],
    ],
)
def test_malformed(api: Wire, bad: object) -> None:
    api.reply(v5(bad))
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


@pytest.mark.parametrize(
    'last', [v5([]), v5([fill(3, MS) | {'trade_price': '42'}]), TimeoutError()]
)
def test_changed_page(api: Wire, last: object) -> None:
    a = [fill(1, START), fill(2, MID)]
    api.reply(v5([*a, fill(3, MS)]), v5(a), last)
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_empty_private_history(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        async with HTX() as venue:
            result = await venue.trade.get_fill_history(symbol=SYM)
        assert result.code == 0
        assert result.final['count'] == 0
        assert result.final['data'] == []

    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(v5([]))
    asyncio.run(check())
    assert len(api.calls) == 1


BILLS = '--venue htx account get-bills --symbol BTC-USDT'
BILL = {
    'id': '30',
    'type': '31',
    'amount': '-5.01',
    'contract_code': SYM,
    'margin_mode': 'cross',
    'created_time': str(START),
    'currency': 'USDT',
    'private': 'omit',
}


def test_bills(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    left = [BILL, BILL | {'id': '31', 'type': '7', 'created_time': str(MID)}]
    right = [BILL | {'id': '32', 'type': '4', 'amount': '7.45', 'created_time': str(MS)}]
    api.reply(v5(left + right), v5(left), v5(right))
    assert run(BILLS + ' --export-dir .', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['kind'] == 'bills'
    assert report['scope'] == 'contract'
    assert report['count'] == 3
    assert (report['startMs'], report['endMs']) == (START, MS + 1)
    contents = Path(report['file']).read_text()
    assert 'private' not in contents
    data = json.loads(contents)['data']
    assert [(r['type'], r['category'], r['amount']) for r in data] == [
        ('4', 'position_close', '7.45'),
        ('7', 'fee', '-5.01'),
        ('31', 'funding', '-5.01'),
    ]
    assert len(api.calls) == 3
    for i, (method, url, *_) in enumerate(api.calls):
        assert method == 'GET'
        assert '/v5/account/bills?' in url
        assert api.params(i)['contract_code'] == [SYM]
        assert 'type' not in api.params(i)


def test_bill_kinds(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(v5([BILL | {'type': '16'}, BILL | {'type': '432', 'id': '45'}]))
    assert run(BILLS, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert [r['category'] for r in result['data']] == ['settlement', 'other']


@pytest.mark.parametrize(
    'change',
    [
        {'type': 'invalid'},
        {'id': ''},
        {'contract_code': ''},
        {'margin_mode': 'invalid'},
        {'amount': 'nan'},
        {'currency': 'BTC'},
    ],
)
def test_bill_mismatch(api: Wire, change: dict[str, object]) -> None:
    api.reply(v5([BILL | change]))
    assert run(BILLS + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


DELIVERY = 'BTC-USDT-991225'
LINEAR = '--venue htx --product usdt_futures '
ORDER = {
    'contract_code': DELIVERY,
    'contract_type': 'quarter',
    'order_id': '23',
    'id': '201',
    'side': 'buy',
    'type': 'limit',
    'margin_mode': 'cross',
    'created_time': MS - 1,
    'updated_time': MS,
    'volume': '4',
    'trade_volume': '4',
    'state': 'filled',
}
STRATEGY = {
    'contract_code': DELIVERY,
    'algo_id': '12',
    'id': '103',
    'side': 'sell',
    'margin_mode': 'cross',
    'created_time': MS - 1,
    'updated_time': MS,
    'state': 'effective',
    'type': 'trigger',
    'relation_order_id': '33',
}
ORDERS = LINEAR + 'trade get-order-history --symbol ' + DELIVERY
HISTORY = LINEAR + 'trade get-algo-order-history --symbol ' + DELIVERY


@pytest.mark.parametrize(
    ('command', 'endpoint', 'item'),
    [
        (
            LINEAR + 'trade get-fill-history --symbol ' + DELIVERY,
            'trade/order/details',
            fill(3, MID) | {'contract_code': DELIVERY, 'contract_type': 'quarter'},
        ),
        (
            LINEAR + 'account get-bills --symbol ' + DELIVERY,
            'account/bills',
            BILL | {'contract_code': DELIVERY},
        ),
        (ORDERS, 'trade/order/history', ORDER),
    ],
)
def test_delivery_archive(
    api: Wire,
    command: str,
    endpoint: str,
    item: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    api.reply(v5([item | {'private': 'omit'}]))
    assert run(command, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['instId'] == DELIVERY
    assert result['product'] == 'usdt_futures'
    assert result['source'] == '/v5/' + endpoint
    assert result['count'] == 1
    assert 'omit' not in str(result)
    assert api.params()['contract_code'] == [DELIVERY]
    if command == ORDERS:
        assert api.params()['margin_mode'] == ['cross']
        assert result['data'][0]['ordId'] == '23'


def test_swap_modes(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    order = ORDER | {'contract_code': SYM, 'contract_type': 'swap'}
    api.reply(v5([order]), v5([order | {'margin_mode': 'isolated', 'id': '202', 'order_id': '24'}]))
    assert run('--venue htx trade get-order-history --symbol ' + SYM, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert {r['ordId'] for r in result['data']} == {'23', '24'}
    assert [api.params(i)['margin_mode'] for i in range(2)] == [['cross'], ['isolated']]


def test_all_families(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(v5([]), v5([]), v5([]), v5([STRATEGY]), v5([]))
    assert run(HISTORY, '') == 0
    result = json.loads(capsys.readouterr().out)
    (item,) = result['data']
    assert item['algoId'] == '12'
    assert item['relation_order_id'] == '33'
    assert item['orderLookups'] == [
        'vt ' + LINEAR + 'trade get-order --symbol ' + DELIVERY + ' --order-id 33'
    ]
    for index, kind in enumerate(['tp', 'sl', 'tpsl', 'trigger', 'trailing_stop']):
        assert api.params(index)['type'] == [kind]
        assert api.params(index)['start_time'] == [str(START)]
        assert api.params(index)['contract_code'] == [DELIVERY]


@pytest.mark.parametrize(
    'bad',
    [
        {'contract_code': SYM},
        {'contract_type': 'swap'},
        {'state': 'new'},
        {'margin_mode': 'isolated'},
        {'updated_time': START},
        {'trade_volume': '1'},
    ],
)
def test_bad_series(api: Wire, bad: dict[str, object]) -> None:
    api.reply(v5([ORDER | bad]))
    assert run(ORDERS + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_cross_family_and_duplicate(api: Wire) -> None:
    api.reply(v5([STRATEGY]))
    assert run(HISTORY, '') == 1
    api.reply(v5([ORDER, ORDER | {'id': '202'}]))
    assert run(ORDERS, '') == 1
