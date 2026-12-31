"""One exchange write per batch. Reconcile IDs, never assume all rows succeeded."""

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli import create_exchange
from votli.cex.okx.spot import OKXSpot

from tests import spot_fixtures as fx
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.cex.common import Row


def batch(v: str, op: str = 'place') -> str:
    command, args = {
        'place': ('place-batch-orders', '--unit base --side buy --order 99 0.2 --order 98 0.3'),
        'amend': ('amend-batch-orders', '--unit base --order 123 99 - --order 456 - 0.4'),
        'cancel': ('cancel-order', '--order-ids 123 456'),
    }[op]
    return fx.prefix(v) + f'trade {command} --symbol {fx.SYMBOLS[v]} ' + args


@pytest.fixture
def okx(monkeypatch: pytest.MonkeyPatch) -> Wire:
    ids = iter(['cid1', 'cid2'])
    monkeypatch.setattr(OKXSpot, 'new_id', staticmethod(lambda: next(ids)))
    return Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])


def test_preview(okx: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(batch('okx') + ' --post-only', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['quantityUnit'] == 'base'
    assert result['status'] == 'preview'
    assert [i['clOrdId'] for i in result['orders']] == ['cid1', 'cid2']
    assert all(i['ordType'] == 'post_only' for i in result['orders'])
    assert not okx.calls


def test_batch_sdk(okx: Wire) -> None:
    async def preview() -> None:
        async with create_exchange('okx', product='spot') as ex:
            result = await ex.trade.place_batch_orders(
                symbol='BTC-USDT', order=(('99', '0.1'), ('98', '0.2')), unit='base', side='sell'
            )
            assert result.final['status'] == 'preview'

    asyncio.run(preview())
    assert not okx.calls


def ok_row(client: str, oid: str, code: str = '0') -> Row:
    return {'clOrdId': client, 'ordId': oid, 'sCode': code, 'sMsg': 'sensitive'}


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (fx.okx(ok_row('cid2', '456'), ok_row('cid1', '123')), 0),
        (fx.okx(ok_row('cid1', '123'), ok_row('cid2', '', '51000')) | {'code': '2'}, 5),
        (fx.okx(ok_row('cid1', '', '51000'), ok_row('cid2', '', '51000')) | {'code': '1'}, 4),
        (fx.okx(ok_row('cid1', '123')), 6),
        (fx.okx(ok_row('cid1', '123'), ok_row('cid2', '123')), 6),
        (fx.okx(ok_row('other', '123'), ok_row('cid2', '456')), 6),
        (TimeoutError(), 6),
    ],
)
def test_one_write(okx: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]) -> None:
    okx.login()
    okx.reply(fx.product('okx'), reply)
    assert run(batch('okx')) == code
    raw = capsys.readouterr().out
    assert 'sensitive' not in raw
    data = json.loads(raw)
    assert len(data['results']) == 2
    assert data['results'][0]['clOrdId'] == 'cid1'
    assert [method for method, *_ in okx.calls] == ['GET', 'POST']
    assert urlsplit(okx.calls[-1][1]).path == '/api/v5/trade/batch-orders'
    bodies = json.loads(okx.calls[-1][3])
    assert [b['sz'] for b in bodies] == ['0.2', '0.3']
    assert all(b['tdMode'] == 'cash' for b in bodies)
    if code in (0, 5):
        assert data['results'][0]['lookup'].endswith('--order-id 123')
    if code == 6:
        assert data['results'][1]['lookup'].endswith('--client-id cid2')


@pytest.mark.parametrize('op', ['amend', 'cancel'])
def test_batch_by_id(okx: Wire, op: str, capsys: pytest.CaptureFixture[str]) -> None:
    okx.login()
    item = fx.record('okx') | {'side': 'buy'}
    okx.reply(
        fx.product('okx'),
        fx.okx(item),
        fx.okx(item | {'ordId': '456'}),
        fx.okx(ok_row('', '456'), ok_row('', '123')),
    )
    assert run(batch('okx', op)) == 0
    paths = [urlsplit(u).path for _, u, *_ in okx.calls]
    assert len(paths) == 4
    assert paths[-1] == f'/api/v5/trade/{op}-batch-orders'
    assert [r['ordId'] for r in json.loads(capsys.readouterr().out)['results']] == ['123', '456']
    bodies = json.loads(okx.calls[-1][3])
    if op == 'amend':
        assert bodies[0]['newPx'] == '99'
        assert 'newSz' not in bodies[0]
        assert bodies[1]['newSz'] == '0.4'
        assert 'newPx' not in bodies[1]
        assert bodies[1]['cxlOnFail'] is False


def test_stop_before_batch(okx: Wire) -> None:
    okx.login()
    item = fx.record('okx') | {'side': 'buy'}
    okx.reply(fx.product('okx'), fx.okx(item), fx.okx(item | {'ordId': '456', 'state': 'filled'}))
    assert run(batch('okx', 'amend')) == 1
    assert all(m == 'GET' for m, *_ in okx.calls)


@pytest.mark.parametrize(
    'cmd',
    [
        batch('okx').replace('99 0.2', '99'),
        batch('okx', 'cancel').replace('456', '123'),
        batch('okx', 'amend').replace('456', '123'),
        batch('okx', 'amend').replace('99 -', '- -'),
        batch('okx', 'amend').replace('--unit base', ''),
        batch('okx').replace('0.3', '0'),
    ],
)
def test_bad_batch(okx: Wire, cmd: str) -> None:
    with pytest.raises(SystemExit):
        run(cmd)
    assert not okx.calls


def test_no_split(okx: Wire) -> None:
    assert run(batch('okx') + ' --order 97 0.1' * 19) == 3
    assert not okx.calls
