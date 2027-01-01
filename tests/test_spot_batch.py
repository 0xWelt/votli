"""One exchange write per batch. Reconcile IDs, never assume all rows succeeded."""

import asyncio
import hmac
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli import create_exchange
from votli.exchanges.okx.spot import OKXSpot

from tests.fixtures import htx as ht
from tests.fixtures import kucoin as ku
from tests.fixtures import mexc as mx
from tests.fixtures import spot as fx
from tests.helpers import SPOT_ADAPTERS, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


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


@pytest.fixture(params=['bybit', 'gate'])
def desk(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Wire:
    v = request.param
    ids = iter(['t-cid1', 't-cid2'])
    monkeypatch.setattr(SPOT_ADAPTERS[v], 'new_id', staticmethod(lambda: next(ids)))
    return Wire(monkeypatch, v, fx.ORIGINS[v])


def batch_item(venue: str, op: str, i: int) -> Row:
    oid = ['123', '456'][i]
    if venue == 'bybit':
        return {
            'symbol': 'BTCUSDT',
            'category': 'spot',
            'orderLinkId': 't-cid' + str(i + 1),
            'orderId': oid,
        }
    item: Row = {'id': oid, 'currency_pair': 'BTC_USDT', 'succeeded': True}
    if op != 'cancel':
        item.update(
            account='spot',
            price=['99', '98'][i],
            amount=['0.2', '0.4' if op == 'amend' else '0.3'][i],
            text='t-cid' + str(i + 1),
            side='buy',
        )
    return item


def batch_answer(v: str, op: str, case: str) -> object:
    if case == 'timeout':
        return TimeoutError()
    data = [batch_item(v, op, i) for i in range(2)]
    if case == 'duplicate':
        data[1] = data[0]
    if case == 'mismatch':
        data[1].update(account='unified', category='linear')
    if v == 'bybit':
        extra = [{'code': 0}, {'code': 10001 if case == 'partial' else 0}]
        return fx.bybit({'list': data}) | {'retExtInfo': {'list': extra}}
    if case == 'partial':
        data[1].update(succeeded=False, label='INVALID_ARGUMENT')
    return data[::-1]


@pytest.mark.parametrize('op', ['place', 'amend', 'cancel'])
@pytest.mark.parametrize('case', ['ok', 'duplicate', 'timeout', 'mismatch', 'partial'])
def test_cash_batch_identity(
    desk: Wire, op: str, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    v = desk.venue
    desk.login()
    desk.reply(fx.product(v))
    if op != 'place':
        for oid in ('123', '456'):
            item = fx.record(v) | {'orderId': oid, 'id': oid, 'timeInForce': 'GTC'}
            desk.reply(fx.listing(v, item, detail=True))
    desk.reply(batch_answer(v, op, case))
    assert run(batch(v, op)) == {'ok': 0, 'partial': 5}.get(case, 6)
    result = json.loads(capsys.readouterr().out)
    assert len(result['results']) == 2
    assert len([m for m, *_ in desk.calls if m != 'GET']) == 1
    if case == 'ok':
        assert [i['ordId'] for i in result['results']] == ['123', '456']
    path = urlsplit(desk.calls[-1][1]).path
    if v == 'bybit':
        assert path == '/v5/order/' + ('create' if op == 'place' else op) + '-batch'
        payload = desk.body()
        assert payload['category'] == 'spot'
        assert all('category' not in i for i in json.loads(desk.calls[-1][3])['request'])
    else:
        assert path == '/api/v4/spot/' + ('' if op == 'place' else op + '_') + 'batch_orders'
        body = json.loads(desk.calls[-1][3])
        assert all(i['account'] == 'spot' and i['currency_pair'] == 'BTC_USDT' for i in body)
        if op == 'amend':
            assert body[0]['order_id'] == '123'
            assert body[1]['amount'] == '0.4'
        if op == 'cancel':
            assert [i['id'] for i in body] == ['123', '456']


def test_batch_caps(desk: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = desk.venue
    assert run(fx.prefix(v) + 'capabilities', '') == 0
    data = json.loads(capsys.readouterr().out)['venues'][v]
    assert data['batchLimit'] == 10
    assert data['amendBatchLimit'] == (5 if v == 'gate' else 10)
    assert data['cancelLimit'] == (20 if v == 'gate' else 10)
    assert run(batch(v) + ' --order 97 0.5' * 9) == 3
    assert not desk.calls


@pytest.mark.parametrize('venue', ['kucoin', 'htx', 'mexc'])
@pytest.mark.parametrize('case', ['ok', 'partial', 'missing', 'duplicate', 'timeout'])
def test_entry_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], venue: str, case: str
) -> None:
    ids = iter(['cid1', 'cid2'])
    monkeypatch.setattr(SPOT_ADAPTERS[venue], 'new_id', staticmethod(lambda: next(ids)))
    host = {'kucoin': 'api.kucoin.com', 'mexc': 'api.mexc.com', 'htx': 'api.huobi.pro'}[venue]
    api = Wire(monkeypatch, venue, host)
    api.login()
    symbol = 'BTC-USDT' if venue == 'kucoin' else 'BTCUSDT'
    cmd = (
        fx.prefix(venue)
        + f'trade place-batch-orders --symbol {symbol} --side buy --unit base --order 98 0.3 --order 99 0.4'
    )
    first: Row
    second: Row
    if venue == 'kucoin':
        api.reply(ku.good(ku.SPOT))
        first = {'success': True, 'clientOid': 'cid1', 'orderId': 'k1'}
        second = {'success': True, 'clientOid': 'cid2', 'orderId': 'k2'}
        failure = {'success': False, 'failMsg': 'sensitive'}
    elif venue == 'htx':
        api.reply(ht.ok([ht.PAIR]), ht.ok([ht.ACCOUNT]))
        first = {'client-order-id': 'cid1', 'order-id': 101}
        second = {'client-order-id': 'cid2', 'order-id': 102}
        failure = {
            'client-order-id': 'cid2',
            'err-code': 'order-value-min-error',
            'err-msg': 'sensitive',
        }
    else:
        api.reply(mx.CASH)
        first = {'newClientOrderId': 'cid1', 'symbol': symbol, 'orderId': 'mx1'}
        second = {'newClientOrderId': 'cid2', 'symbol': symbol, 'orderId': 'mx2'}
        failure = {'newClientOrderId': 'cid2', 'code': 30002, 'msg': 'sensitive'}
    entries = (
        [first]
        if case == 'missing'
        else [first if case == 'duplicate' else failure if case == 'partial' else second, first]
    )
    reply = ht.ok(entries) if venue == 'htx' else ku.good(entries) if venue == 'kucoin' else entries
    api.reply(TimeoutError() if case == 'timeout' else reply)
    assert run(cmd) == {'ok': 0, 'partial': 5}.get(case, 6)
    output = capsys.readouterr().out
    assert 'sensitive' not in output
    assert 'account-id' not in output
    report = json.loads(output)
    assert [i['clOrdId'] for i in report['results']] == ['cid1', 'cid2']
    assert len([m for m, *_ in api.calls if m == 'POST']) == 1
    path = urlsplit(api.calls[-1][1]).path
    if venue == 'kucoin':
        assert path == '/api/v1/hf/orders/multi'
        assert [r['size'] for r in json.loads(api.calls[-1][3])['orderList']] == ['0.3', '0.4']
    elif venue == 'mexc':
        assert path == '/api/v3/batchOrders'
        assert [r['quantity'] for r in json.loads(api.params()['batchOrders'][0])] == ['0.3', '0.4']
        head, signature = urlsplit(api.calls[-1][1]).query.rsplit('&signature=', 1)
        assert signature == hmac.digest(b'fake-secret', head.encode(), 'sha256').hex()
    else:
        assert path == '/v1/order/batch-orders'
        assert [r['account-id'] for r in json.loads(api.calls[-1][3])] == ['404', '404']


@pytest.mark.parametrize(
    ('success', 'failed', 'code'),
    [
        (['123', '456'], [], 0),
        (['123'], [{'order-id': '456', 'err-code': 'order-orderstate-error'}], 5),
        (['123', '123'], [], 6),
        (['123'], [], 6),
        (['123', '888'], [], 6),
    ],
)
def test_htx_id_cancel(
    monkeypatch: pytest.MonkeyPatch, success: list[str], failed: list[Row], code: int
) -> None:
    api = Wire(monkeypatch, 'htx', 'api.huobi.pro')
    api.login()
    api.reply(
        ht.ok([ht.PAIR]),
        ht.ok([ht.ACCOUNT]),
        ht.ok(ht.SO | {'id': 123}),
        ht.ok(ht.SO | {'id': 456}),
        ht.ok({'success': success, 'failed': failed}),
    )
    assert run(ht.S + 'trade cancel-order --symbol BTCUSDT --order-ids 123 456') == code
    assert len([m for m, *_ in api.calls if m == 'POST']) == 1
    assert urlsplit(api.calls[-1][1]).path == '/v1/order/orders/batchcancel'
    assert api.body() == {'order-ids': ['123', '456']}


@pytest.fixture
def bitget(monkeypatch: pytest.MonkeyPatch) -> Wire:
    ids = iter(('fresh1', 'fresh2'))
    monkeypatch.setattr(SPOT_ADAPTERS['bitget'], 'new_id', staticmethod(lambda: next(ids)))
    monkeypatch.setattr(SPOT_ADAPTERS['bitget'], 'batch_read_delay', 0)
    api = Wire(monkeypatch, 'bitget', fx.ORIGINS['bitget'])
    api.login()
    api.reply(fx.product('bitget'))
    return api


def working(api: Wire) -> None:
    for oid in ('123', '456'):
        api.reply(fx.listing('bitget', fx.record('bitget') | {'orderId': oid, 'force': 'gtc'}))


@pytest.mark.parametrize('op', ['place', 'cancel'])
@pytest.mark.parametrize('case', ['ok', 'partial', 'timeout', 'duplicate'])
def test_bitget_batch_lists(
    bitget: Wire, op: str, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if op == 'cancel':
        working(bitget)
    a = {'orderId': '123', 'clientOid': 'fresh1'}
    b = {'orderId': '456', 'clientOid': 'fresh2'}
    data = {
        'successList': [a] if case == 'partial' else [b if case == 'ok' else a, a],
        'failureList': [b | {'errorCode': '40017', 'errorMsg': 'sensitive'}]
        if case == 'partial'
        else [],
    }
    bitget.reply(TimeoutError() if case == 'timeout' else fx.bitget(data))
    assert run(batch('bitget', op)) == {'ok': 0, 'partial': 5}.get(case, 6)
    output = capsys.readouterr().out
    assert 'sensitive' not in output
    if case == 'ok':
        assert [i['ordId'] for i in json.loads(output)['results']] == ['123', '456']
    assert bitget.body()['batchMode'] == 'single'
    assert bitget.body()['symbol'] == 'BTCUSDT'
    assert len([m for m, *_ in bitget.calls if m == 'POST']) == 1
    assert urlsplit(bitget.calls[-1][1]).path.endswith(
        '/batch-orders' if op == 'place' else '/batch-cancel-order'
    )


def replace_batch() -> str:
    return batch('bitget', 'amend').replace('99 -', '99 0.2').replace('456 -', '456 98')


@pytest.mark.parametrize('case', ['ok', 'wrong', 'old', 'duplicate', 'failed', 'timeout'])
def test_bitget_new_references(bitget: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    working(bitget)
    a = {'orderId': '777', 'clientOid': 'fresh1', 'success': 'success'}
    b = {
        'orderId': '123' if case == 'old' else '888',
        'clientOid': 'other' if case == 'wrong' else 'fresh2',
        'success': 'failure' if case == 'failed' else 'success',
    }
    bitget.reply(
        TimeoutError() if case == 'timeout' else fx.bitget([b if case != 'duplicate' else a, a])
    )
    assert run(replace_batch()) == (0 if case == 'ok' else 6)
    result = json.loads(capsys.readouterr().out)
    assert result['events'][0]['amendReplacesOrder']
    first, second = result['results']
    assert first['originalLookup'].endswith('--order-id 123')
    assert second['originalLookup'].endswith('--order-id 456')
    if case == 'ok':
        assert first['lookup'].endswith('--order-id 777')
    else:
        assert second['lookup'].endswith('--client-id fresh2')
    assert len([m for m, *_ in bitget.calls if m == 'POST']) == 1
    assert urlsplit(bitget.calls[-1][1]).path.endswith('/batch-cancel-replace-order')
    body = json.loads(bitget.calls[-1][3])
    assert body['orderList'][0] == {
        'symbol': 'BTCUSDT',
        'orderId': '123',
        'newClientOid': 'fresh1',
        'price': '99',
        'size': '0.2',
    }


def test_replacement_needs_full_terms(bitget: Wire) -> None:
    assert run(batch('bitget', 'amend')) == 3
    assert not bitget.calls


@pytest.mark.parametrize('partial', [False, True])
def test_protection_stays_on_each_parent(
    okx: Wire, partial: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = batch('okx').replace('99 0.2', '99 0.2 112 88') + ' - 91 - 90'
    okx.login()
    answer = fx.okx(
        ok_row('cid1', '123'), ok_row('cid2', '', '51000') if partial else ok_row('cid2', '456')
    )
    if partial:
        answer['code'] = '2'
    okx.reply(fx.product('okx'), answer)
    assert run(cmd) == (5 if partial else 0)
    receipt = json.loads(capsys.readouterr().out)
    assert receipt['protectionVerified'] is False
    assert receipt['events'][0]['attachedByRow'] == [True, True]
    first, second = json.loads(okx.calls[-1][3])
    assert first['attachAlgoOrds'][0]['tpOrdPx'] == '-1'
    assert second['attachAlgoOrds'] == [
        {'slTriggerPx': '91', 'slTriggerPxType': 'last', 'slOrdPx': '90'}
    ]
    assert len(okx.calls) == 2


def test_mixed_cash_attachments(desk: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = desk.venue
    desk.login()
    desk.reply(fx.product(v), batch_answer(v, 'place', 'ok'))
    assert run(batch(v) + ' 110 88 109 87') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['events'][0]['attachedByRow'] == [False, True]
    assert len(desk.calls) == 2
    body = json.loads(desk.calls[-1][3])
    if v == 'gate':
        assert 'stop_profit' not in body[0]
        assert body[1]['stop_loss'] == {'trigger_price': '88', 'order_price': '87'}
    else:
        assert 'takeProfit' not in body['request'][0]
        assert body['request'][1]['tpLimitPrice'] == '109'
        assert body['request'][1]['slOrderType'] == 'Limit'


@pytest.mark.parametrize(
    'suffix', ['110', '- -', '110 90 - -', '110 - 110 89', '90 110', '110 90 101']
)
def test_bad_attachment_blocks_whole_batch(okx: Wire, suffix: str) -> None:
    with pytest.raises(SystemExit):
        run(batch('okx') + ' ' + suffix)
    assert not okx.calls


def test_missing_native_terms(okx: Wire) -> None:
    assert run(batch('bitget') + ' 110 90 110 89') == 3
    assert run(batch('gate') + ' 110 90') == 3
    assert not okx.calls
    okx.reply(fx.product('okx'))
    assert run(batch('okx') + ' 110 90 110.001 89') == 1
    assert len(okx.calls) == 1
