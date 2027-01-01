"""OKX strategies, child orders and execution evidence remain distinct."""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from votli import OKX
from votli.exchanges.okx import order_history as history
from votli.products import order_history

from tests.helpers import ID, run
from tests.public import HOSTS
from tests.rest_helpers import Wire


END = 1_802_000_000_000
START = END - 7 * 86_400_000
COMMAND = 'trade get-algo-order-history --symbol ANTUSDT'
OCO = {
    'instType': 'SWAP',
    'instId': ID,
    'algoId': '123',
    'state': 'effective',
    'ordType': 'oco',
    'cTime': str(START),
    'uTime': str(END - 1),
    'triggerTime': str(START + 1),
    'actualSide': 'sl',
    'actualSz': '2',
    'ordId': '35',
    'ordIdList': ['34', '35'],
    'tag': 'private-label',
}


def page(*items: object) -> dict[str, object]:
    return {'code': '0', 'data': list(items)}


@pytest.fixture
def okx(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'okx', HOSTS['okx'])
    api.login()
    monkeypatch.setattr(order_history.time, 'time_ns', lambda: END * 1_000_000)
    monkeypatch.setattr(history, 'sleep', AsyncMock())
    monkeypatch.setattr(history, 'PAGE', 2)
    return api


def test_scopes(okx: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    no_child = {**OCO, 'ordIdList': [], 'ordId': '', 'triggerTime': ''}
    canceled = no_child | {'algoId': '121', 'state': 'canceled', 'ordType': 'conditional'}
    failed = no_child | {'algoId': '120', 'state': 'order_failed', 'failCode': '51234'}
    trigger = no_child | {'algoId': '119', 'ordType': 'trigger', 'subAlgoIdList': ['10']}
    okx.reply(
        page(OCO, OCO | {'algoId': '122', 'cTime': str(START - 1)}),
        page(),
        page(canceled),
        page(failed),
        page(trigger),
        page(),
        page(),
        page(),
        page(),
        page(),
    )
    assert run(COMMAND + ' --export-dir .', '') == 0
    header = json.loads(capsys.readouterr().out)
    assert 'data' not in header
    report = Path(header['file']).read_text()
    assert 'private-label' not in report
    data = json.loads(report)
    assert data['count'] == 4
    assert data['kind'] == 'algo_orders'
    assert data['scope'] == 'completed'
    assert data['action'] == 'get_algo_order_history'
    assert data['quantityUnit'] == 'contract'
    assert (data['startMs'], data['endMs']) == (START, END)
    assert data['source'] == '/api/v5/trade/orders-algo-history'
    first, second, third, fourth = data['data']
    assert first['algoId'] == '123'
    assert first['ordIdList'] == ['34', '35']
    assert first['actualSide'] == 'sl'
    assert first['triggerTime'] == str(START + 1)
    assert first['orderLookups'] == [
        f'vt --venue okx trade get-order --symbol {ID} --order-id {oid}' for oid in ('34', '35')
    ]
    assert 'accFillSz' not in first
    assert second['state'] == 'canceled'
    assert second['orderLookups'] == []
    assert third['failCode'] == '51234'
    assert fourth['subAlgoIdList'] == ['10']
    assert fourth['orderLookups'] == []
    assert len(okx.calls) == 10
    assert okx.params(1) == okx.params(0) | {'after': ['122']}
    assert 'after' not in okx.params(2)
    assert {(okx.params(i)['ordType'][0], okx.params(i)['state'][0]) for i in range(10)} == {
        (g, s)
        for g in ('conditional,oco', 'trigger', 'move_order_stop')
        for s in ('effective', 'canceled', 'order_failed')
    }
    for i, (method, url, *_) in enumerate(okx.calls):
        assert method == 'GET'
        assert data['source'] + '?' in url
        assert okx.params(i)['instId'] == [ID]
        assert okx.params(i)['instType'] == ['SWAP']
        assert 'begin' not in okx.params(i)


def test_absent_children_and_latest_id(okx: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    okx.reply(page(OCO | {'ordIdList': []}), *(page() for _ in range(8)))

    async def query() -> None:
        async with OKX() as ex:
            result = await ex.trade.get_algo_order_history(symbol=ID)
        assert result.code == 0
        rows = result.final['data']
        assert isinstance(rows, list)
        assert rows[0]['ordIdList'] == ['35']

    asyncio.run(query())


@pytest.mark.parametrize(
    'change',
    [
        {'instId': 'ETH-USDT-SWAP'},
        {'instType': 'FUTURES'},
        {'ordType': 'trigger'},
        {'state': 'live'},
        {'ordIdList': ['13']},
        {'ordIdList': '35'},
        {'ordIdList': ['35', '35']},
        {'subAlgoIdList': ['0']},
        {'algoId': '0'},
        {'triggerTime': 'invalid'},
        {'uTime': str(START - 1)},
        {'cTime': 'invalid'},
    ],
)
def test_reject_bad_record(okx: Wire, change: dict[str, object]) -> None:
    okx.reply(page(OCO | change), *(page() for _ in range(8)))
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


@pytest.mark.parametrize('tail', [page(OCO), page(OCO | {'algoId': '124'}), TimeoutError()])
def test_incomplete(okx: Wire, tail: object) -> None:
    okx.reply(page(OCO, OCO | {'algoId': '122'}), tail)
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_unavailable_before_auth(okx: Wire) -> None:
    assert run('--product spot trade get-algo-order-history --symbol BTC-USDT', '') == 3
    with pytest.raises(SystemExit):
        run(COMMAND, '--submit')
    assert not okx.calls


def test_partial_and_upper_bound(okx: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    okx.reply(
        page(OCO | {'cTime': str(END), 'uTime': str(END)}),
        page(),
        page(OCO | {'algoId': '121', 'state': 'partially_failed'}),
        *(page() for _ in range(6)),
    )
    assert run(COMMAND, '') == 0
    (entry,) = json.loads(capsys.readouterr().out)['data']
    assert entry['state'] == 'partially_failed'
    assert entry['algoId'] == '121'


def test_state_changed_between_filters(okx: Wire) -> None:
    okx.reply(page(OCO), page(OCO | {'state': 'canceled'}))
    assert run(COMMAND, '') == 1
    assert len(okx.calls) == 2
