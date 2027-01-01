"""No real credentials or requests. The HTTPS boundary is replaced in conftest."""

import base64
import hmac
import json
import time
from typing import TYPE_CHECKING

import pytest

from votli.exchanges.okx import client as okx

from tests.helpers import CLIENT_ID, FAKES, ID, LONG, PRODUCT, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


LADDER = 'trade place-ladder --side buy --symbol ANTUSDT --start 98 --end 100 --quantity 0.005 --count 3 --position-side long --margin-mode isolated --tp 110 --sl 90'
BATCH = 'trade place-batch-orders --side sell --symbol ANTUSDT --position-side short --margin-mode cross --order 100 1 90 110 --order 102 2 88 115'
CLOSE = 'trade place-order --side buy --symbol ANTUSDT --position-side short --quantity 2 --margin-mode isolated --order-type market'
AMEND = 'trade amend-order --symbol ANTUSDT --order-id 123 --price 99 --quantity 3'
IDS = [CLIENT_ID[:30] + f'{i:02d}' for i in range(1, 4)]
ALGO = {
    'tpTriggerPx': '110',
    'slTriggerPx': '90',
    'tpTriggerPxType': 'last',
    'slTriggerPxType': 'last',
    'tpOrdPx': '-1',
    'slOrdPx': '-1',
}
EXISTING = {
    'instId': ID,
    'ordId': '123',
    'posSide': 'long',
    'tdMode': 'isolated',
    'side': 'buy',
    'ordType': 'limit',
    'px': '100',
    'sz': '5',
    'accFillSz': '2',
    'state': 'partially_filled',
    'attachAlgoOrds': [ALGO],
}
POS = {'instId': ID, 'posSide': 'short', 'mgnMode': 'isolated', 'pos': '5', 'availPos': ''}
CLOSING = EXISTING | {'posSide': 'short'}
ACCEPT = {'ordId': '123', 'sCode': '0', 'clOrdId': CLIENT_ID}


@pytest.fixture
def ready(wire: Mock) -> Mock:
    wire.credentials.side_effect = FAKES * 4
    return wire


def posts(wire: Mock) -> list:
    return [c for c in wire.http.request.call_args_list if c.args[0] == 'POST']


def test_ladder_preview(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(LADDER + ' --lot 0.001', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['totalSz'] == '0.005'
    assert [(o['px'], o['sz']) for o in data['orders']] == [
        ('98', '0.002'),
        ('99', '0.002'),
        ('100', '0.001'),
    ]
    assert [o['clOrdId'] for o in data['orders']] == IDS
    assert all(o['attachAlgoOrds'] == [ALGO] for o in data['orders'])
    assert all(o['stpMode'] == 'cancel_taker' for o in data['orders'])
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


UNCERTAIN_CODES = ('50004', '51054', '51149', '51412', '50026', '50042')
OK1 = {'clOrdId': IDS[0], 'ordId': '101', 'sCode': '0'}
OK2 = {'clOrdId': IDS[1], 'ordId': '102', 'sCode': '0'}
FAIL1 = {'clOrdId': IDS[0], 'sCode': '51008'}
FAIL2 = {'clOrdId': IDS[1], 'sCode': '51008'}


def receipt(capsys: pytest.CaptureFixture[str]) -> dict:
    text = capsys.readouterr().out
    return json.loads(text)


@pytest.mark.parametrize('error', UNCERTAIN_CODES)
@pytest.mark.parametrize('top_level', [True, False])
@pytest.mark.parametrize('cancel', [True, False])
def test_uncertain_receipt(
    ready: Mock, capsys: pytest.CaptureFixture[str], error: str, top_level: bool, cancel: bool
) -> None:
    command = 'trade cancel-order --symbol ANTUSDT --order-ids 101' if cancel else LONG
    target = {'ordId': '101'} if cancel else {'clOrdId': CLIENT_ID}
    response = reply(code=error) if top_level else reply(target | {'sCode': error}, code='1')
    ready.http.getresponse.side_effect = [reply(PRODUCT), ready.config, response]
    assert run(command) == 6
    result = receipt(capsys)
    assert result['status'] == 'unknown'
    assert result['code' if top_level else 'sCode'] == error
    flag = '--order-id 101' if cancel else f'--client-id {CLIENT_ID}'
    assert result['lookup'] == f'vt --venue okx trade get-order --symbol {ID} {flag}'
    assert 'cancelPreview' not in result
    assert len(posts(ready)) == 1
    ready.http.getresponse.side_effect = [reply(EXISTING | target)]
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    assert json.loads(capsys.readouterr().out)['action'] == 'get_order'
    assert ready.http.request.call_args.args[0] == 'GET'
    assert len(posts(ready)) == 1


@pytest.mark.parametrize('error', UNCERTAIN_CODES)
def test_batch_timeout_takes_priority(
    ready: Mock, capsys: pytest.CaptureFixture[str], error: str
) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply({'clOrdId': IDS[1], 'sCode': error}, OK1, code='2'),
    ]
    assert run(BATCH) == 6
    result = receipt(capsys)
    assert result['status'] == 'unknown'
    assert 'cancelPreview' not in result
    success, unknown = result['results']
    assert success['status'] == 'accepted'
    assert success['ordId'] == '101'
    assert unknown['status'] == 'unknown'
    assert unknown['lookup'].endswith('--client-id ' + IDS[1])
    assert len(posts(ready)) == 1


@pytest.mark.parametrize(
    ('code', 'rows'),
    [
        ('2', [OK1, OK2]),
        ('2', [FAIL1, FAIL2]),
        ('0', [FAIL1, FAIL2]),
        ('0', [OK1, FAIL2]),
        ('1', [OK1, FAIL2]),
        ('1', [OK1, OK2]),
        ('0', [OK1, OK2, {'clOrdId': 'foreign', 'sCode': '0', 'ordId': '201'}]),
        ('1', [FAIL1, FAIL2, FAIL1]),
        ('2', [OK1, FAIL2, {}]),
        ('0', [OK1]),
        ('1', [FAIL1]),
        ('2', [OK1, FAIL1]),
        ('0', [OK1, OK2 | {'clOrdId': 'foreign'}]),
        ('0', [OK1, OK2 | {'ordId': '101'}]),
        ('51149', [OK1, OK2]),
        ('51054', [FAIL1, FAIL2]),
        ('51008', []),
    ],
)
def test_invalid_batch_receipts(
    ready: Mock, capsys: pytest.CaptureFixture[str], code: str, rows: list
) -> None:
    ready.http.getresponse.side_effect = [reply(PRODUCT), ready.config, reply(*rows, code=code)]
    assert run(BATCH) == 6
    result = receipt(capsys)
    assert result['status'] == 'unknown'
    assert [r['clOrdId'] for r in result['results']] == IDS[:2]
    assert any(r['status'] == 'unknown' for r in result['results'])
    assert 'cancelPreview' not in result
    assert 'foreign' not in str(result)
    if any(r.get('clOrdId') == 'foreign' for r in rows):
        assert result['rawResponse']['data'][-1] == '[REDACTED]'
    assert len(posts(ready)) == 1


@pytest.mark.parametrize(('code', 'first'), [('1', FAIL1), ('2', OK1)])
def test_consistent_rejections(
    ready: Mock, capsys: pytest.CaptureFixture[str], code: str, first: dict
) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply(FAIL2, first, code=code),
    ]
    assert run(BATCH) == (5 if code == '2' else 4)
    result = receipt(capsys)
    assert result['rawResponse'] == {'code': code, 'data': [FAIL2, first]}
    assert result['status'] == ('partial' if code == '2' else 'rejected')
    if code == '2':
        assert result['cancelPreview'].endswith('--order-ids 101')
    else:
        assert 'cancelPreview' not in result


def test_cancel_batch_uncertain_target(ready: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply({'ordId': '222', 'sCode': '51412'}, {'ordId': '111', 'sCode': '0'}, code='2'),
    ]
    assert run('trade cancel-order --symbol ANTUSDT --order-ids 111 222') == 6
    result = receipt(capsys)
    assert result['status'] == 'unknown'
    success, timeout = result['results']
    assert success['status'] == 'accepted'
    assert success['ordId'] == '111'
    assert timeout['status'] == 'unknown'
    assert timeout['lookup'] == f'vt --venue okx trade get-order --symbol {ID} --order-id 222'
    assert len(posts(ready)) == 1


@pytest.mark.parametrize(
    ('command', 'warning'),
    [(CLOSE, '不保证完成平仓'), (AMEND, '无法指定自成交保护模式'), (LONG, 'cancel_taker')],
)
def test_preview_stp_notice(
    wire: Mock, capsys: pytest.CaptureFixture[str], command: str, warning: str
) -> None:
    assert run(command, '') == 0
    assert warning in json.loads(capsys.readouterr().out)['warning']
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    'command',
    [
        'trade cancel-order --symbol ANTUSDT --order-ids 1 --order-ids 2',
        'trade cancel-order --symbol ANTUSDT --order-ids=1 --order-ids 2',
        AMEND + ' --id=321',
        LONG + ' --quantity=1',
        LONG + ' --position-side short',
        LONG + ' --price 100',
        CLOSE + ' --order-type market',
        BATCH + ' --margin-mode cross',
        LADDER + ' --count 4',
        LONG + ' --submit --submit',
        'trade get-open-orders --symbol ANTUSDT --limit=2 --limit=4',
        'trade get-order --symbol ANTUSDT --client-id x --client-id y',
    ],
)
def test_duplicate_options_fail_before_input(wire: Mock, command: str) -> None:
    with pytest.raises(SystemExit) as error:
        run(command, '')
    assert error.value.code == 2
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()
    wire.confirm.assert_not_called()


FUTURE = PRODUCT | {'expTime': '4102444800000'}


@pytest.mark.parametrize(
    'command',
    [
        LONG,
        LADDER,
        BATCH,
        AMEND,
        LONG.replace('--order-type limit --price 100', '--order-type market'),
    ],
)
def test_no_new_exposure_on_delisting(ready: Mock, command: str) -> None:
    ready.http.getresponse.return_value = reply(FUTURE)
    assert run(command) == 1
    assert not posts(ready)


@pytest.mark.parametrize(
    'command',
    [
        CLOSE,
        'trade cancel-order --symbol ANTUSDT --order-ids 123',
        'trade cancel-order --symbol ANTUSDT --order-ids 123 456',
    ],
)
def test_future_delisting_can_reduce(
    ready: Mock, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    ready.http.getresponse.return_value = reply(FUTURE)
    assert run(command, '--check') == 0
    assert json.loads(capsys.readouterr().out)['terms']['expTime'] == FUTURE['expTime']
    ready.credentials.assert_not_called()
    if command == CLOSE:
        tail = [reply(POS), reply(), reply(ACCEPT)]
    elif command.endswith('456'):
        tail = [reply({'ordId': '456', 'sCode': '0'}, ACCEPT)]
    else:
        tail = [reply(ACCEPT)]
    ready.http.getresponse.side_effect = [reply(FUTURE), ready.config, *tail]
    assert run(command) == 0
    assert len(posts(ready)) == 1


@pytest.mark.parametrize(
    'change',
    [
        {'expTime': '1234567890000'},
        {'expTime': 'invalid'},
        {'state': 'suspend'},
        {'instId': 'ANT-USDT-SWAP'},
    ],
)
def test_delisting_does_not_bypass_other_checks(ready: Mock, change: dict) -> None:
    ready.http.getresponse.return_value = reply(FUTURE | change)
    assert run(CLOSE) == 1
    assert not posts(ready)


@pytest.mark.parametrize(
    'command',
    [
        LADDER.replace('100', '100.01'),
        LADDER.replace('100', '98'),
        LADDER.replace('0.005', '0.002'),
        LADDER.replace('count 3', 'count 4'),
        LADDER.replace('count 3', 'count 21'),
        BATCH.replace('88', '103'),
        'trade cancel-order --symbol ANTUSDT --order-ids 1 1',
        'trade amend-order --symbol ANTUSDT --order-id 123',
        LADDER.replace('ANTUSDT', 'ETH-USDT-SWAP'),
    ],
)
def test_invalid_before_auth(wire: Mock, command: str) -> None:
    assert run(command, '') == 1
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'command',
    [
        CLOSE.replace('2', '0'),
        'trade cancel-order --symbol ANTUSDT',
        'trade cancel-order --symbol ANTUSDT --order-ids all',
        'trade get-order --symbol ANTUSDT --client-id a&b',
        'trade get-order --symbol ANTUSDT --order-id 1 --client-id b',
        'trade place-order --side buy --symbol ANTUSDT --order-type market',
        'account get-balance --submit',
        'market get-ticker --symbol ANTUSDT --submit',
    ],
)
def test_required_identifiers_and_modes(wire: Mock, command: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(command, '')
    assert exc.value.code == 2
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


def test_batch_lookup_cancel_roundtrip(ready: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply(
            {'clOrdId': IDS[1], 'sCode': '0', 'ordId': '456'},
            {'clOrdId': IDS[0], 'sCode': '0', 'ordId': '123'},
        ),
        reply(
            EXISTING
            | ALGO
            | {'clOrdId': IDS[0], 'uid': FAKES[0], 'attachAlgoOrds': [ALGO | {'private': FAKES[2]}]}
        ),
        reply(PRODUCT),
        ready.config,
        reply({'ordId': '456', 'sCode': '51400'}, {'ordId': '123', 'sCode': '0'}, code='2'),
    ]
    assert run(BATCH) == 0
    out = capsys.readouterr().out
    assert (
        '"cancelPreview": "vt --venue okx trade cancel-order --symbol '
        + ID
        + ' --order-ids 123 456"'
        in out
    )
    post = posts(ready)[0]
    assert post.args == ('POST', '/api/v5/trade/batch-orders')
    orders = json.loads(post.kwargs['body'])
    assert all(o['stpMode'] == 'cancel_taker' for o in orders)
    assert [item['attachAlgoOrds'][0]['slTriggerPx'] for item in orders] == ['110', '115']
    assert [item['clOrdId'] for item in orders] == IDS[:2]
    assert run(f'trade get-order --symbol ANTUSDT --client-id {IDS[0]}', '') == 0
    lookup = ready.http.request.call_args
    assert lookup.args == ('GET', f'/api/v5/trade/order?instId={ID}&clOrdId={IDS[0]}')
    headers = lookup.kwargs['headers']
    expected = hmac.digest(
        FAKES[1].encode(),
        (headers['OK-ACCESS-TIMESTAMP'] + 'GET' + lookup.args[1]).encode(),
        'sha256',
    )
    assert headers['OK-ACCESS-SIGN'] == base64.b64encode(expected).decode()
    text = capsys.readouterr().out
    assert all(value not in text for value in FAKES)
    data = json.loads(text)['data'][0]
    assert data['ordId'] == '123'
    assert data['attachAlgoOrds'] == [ALGO]
    assert all(data[key] == value for key, value in ALGO.items())
    command = out.split('"cancelPreview": "vt ')[1].split('"')[0]
    assert run(command) == 5
    out = capsys.readouterr().out
    assert '"status": "partial"' in out
    assert '51400' in out
    cancel = posts(ready)[1]
    assert cancel.args == ('POST', '/api/v5/trade/cancel-batch-orders')
    assert json.loads(cancel.kwargs['body']) == [{'instId': ID, 'ordId': v} for v in ['123', '456']]


def test_partial_and_unknown(ready: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        reply(PRODUCT),
        ready.config,
        reply(
            {'clOrdId': IDS[1], 'sCode': '51008', 'sMsg': FAKES[1]},
            {'clOrdId': IDS[0], 'ordId': '123', 'sCode': '0'},
            code='2',
        ),
    ]
    assert run(LADDER) == 6
    out = capsys.readouterr().out
    assert FAKES[1] not in out
    for status in ('unknown', 'rejected', 'accepted'):
        assert f'"status": "{status}"' in out
    assert 'cancelPreview' not in out
    assert f'--client-id {IDS[2]}' in out
    assert '"status": "partial"' not in out
    assert len(posts(ready)) == 1


@pytest.mark.parametrize(
    'response',
    [
        TimeoutError(),
        reply(
            {'clOrdId': IDS[0], 'ordId': '1', 'sCode': '0'},
            {'clOrdId': IDS[0], 'ordId': '2', 'sCode': '0'},
        ),
        reply(
            {'clOrdId': IDS[0], 'ordId': '1', 'sCode': '0'},
            {'clOrdId': IDS[1], 'ordId': '1', 'sCode': '0'},
        ),
    ],
)
def test_batch_ambiguous(ready: Mock, response: object, capsys: pytest.CaptureFixture[str]) -> None:
    ready.http.getresponse.side_effect = [reply(PRODUCT), ready.config, response]
    assert run(BATCH) == 6
    text = capsys.readouterr().out
    assert 'cancelPreview' not in text
    assert text.count('"status": "unknown"') == 3
    assert len(posts(ready)) == 1


@pytest.mark.parametrize('side', ['long', 'short'])
@pytest.mark.parametrize('kind', ['--order-type limit --price 101', '--order-type market'])
def test_close_never_opens(ready: Mock, side: str, kind: str) -> None:
    closing = 'buy' if side == 'short' else 'sell'
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply(POS | {'posSide': side}),
        reply(CLOSING | {'posSide': side, 'side': closing}, CLOSING | {'tdMode': 'cross'}),
        reply(ACCEPT),
    ]
    assert (
        run(
            CLOSE.replace('short', side)
            .replace('buy', closing)
            .replace('--order-type market', kind)
        )
        == 0
    )
    payload = json.loads(posts(ready)[0].kwargs['body'])
    assert payload['side'] == closing
    assert payload['posSide'] == side
    assert payload['sz'] == '2'
    assert payload['stpMode'] == 'cancel_taker'
    assert ('px' in payload) == (kind != '--order-type market')
    assert 'attachAlgoOrds' not in payload
    assert 'reduceOnly' not in payload


@pytest.mark.parametrize(
    ('position', 'pending'),
    [
        (POS | {'availPos': '1'}, []),
        (POS | {'posSide': 'long'}, []),
        (POS | {'pos': '-5'}, []),
        (POS, [CLOSING | {'sz': '5.001'}]),
        (POS, [{'instId': ID}]),
        (POS, [CLOSING | {'tdMode': 'cross'}] * 100),
        (POS, [CLOSING | {'accFillSz': ''}]),
    ],
)
def test_refuse_unavailable(
    ready: Mock, position: dict, pending: list, capsys: pytest.CaptureFixture[str]
) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply(position),
        reply(*pending),
    ]
    assert run(CLOSE) == 1
    assert 'not_sent' in capsys.readouterr().out
    assert not posts(ready)


@pytest.mark.parametrize(
    'legs',
    [
        [],
        [ALGO],
        [{k: v for k, v in ALGO.items() if k.startswith('sl')}],
        [{k: v for k, v in ALGO.items() if k.startswith('tp')}],
    ],
)
def test_amend_total_preserves_protection(ready: Mock, legs: list) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply(EXISTING | {'attachAlgoOrds': legs}),
        reply(EXISTING | {'attachAlgoOrds': legs}),
        reply(ACCEPT),
    ]
    assert run(AMEND) == 0
    ready.confirm.assert_not_called()
    post = posts(ready)[0]
    assert post.args == ('POST', '/api/v5/trade/amend-order')
    assert json.loads(post.kwargs['body']) == {
        'instId': ID,
        'ordId': '123',
        'newSz': '3',
        'newPx': '99',
        'cxlOnFail': False,
    }


@pytest.mark.parametrize(
    'change',
    [
        {'state': 'filled'},
        {'ordId': '234'},
        {'accFillSz': '3'},
        {'accFillSz': '4'},
        {'side': 'sell'},
        {'attachAlgoOrds': [None]},
        {'attachAlgoOrds': [{}]},
        {'attachAlgoOrds': [ALGO | {'tpTriggerRatio': 0}]},
        {'attachAlgoOrds': [ALGO | {'slTriggerPx': '99'}]},
        {'attachAlgoOrds': [ALGO | {'tpTriggerPx': '98'}]},
        {'tpTriggerPx': '200'},
    ],
)
def test_refuse_amend(ready: Mock, change: dict) -> None:
    ready.http.getresponse.side_effect = [reply(PRODUCT), ready.config, reply(EXISTING | change)]
    assert run(AMEND) == 1
    assert not posts(ready)


def test_amend_fill_between_snapshots(ready: Mock) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply(EXISTING),
        reply(EXISTING | {'accFillSz': '2.5'}),
    ]
    assert run(AMEND) == 1
    assert not posts(ready)


@pytest.mark.parametrize(('last', 'status'), [('95', 0), ('90', 1), ('111', 1), ('', 1)])
def test_market_open(ready: Mock, last: str, status: int) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply({'instId': ID, 'last': last, 'ts': str(time.time_ns() // 1_000_000)}),
        reply(ACCEPT),
    ]
    assert run(LONG.replace('--order-type limit --price 100', '--order-type market')) == status
    if status:
        assert not posts(ready)
    else:
        payload = json.loads(posts(ready)[0].kwargs['body'])
        assert payload['ordType'] == 'market'
        assert payload['stpMode'] == 'cancel_taker'
        assert 'px' not in payload
        assert payload['attachAlgoOrds'] == [ALGO]


@pytest.mark.parametrize(
    ('command', 'path', 'expected'),
    [
        ('market get-ticker --symbol ANTUSDT', okx.TICKER, 'last'),
        ('account get-positions --symbol ANTUSDT', okx.POSITIONS, 'pos'),
        ('trade get-open-orders --symbol ANTUSDT --ordinary-only', okx.PENDING, 'ordId'),
        ('trade get-order --symbol ANTUSDT --order-id 123', okx.ORDER, 'ordId'),
        ('trade get-fills --symbol ANTUSDT --limit 4', okx.FILLS, 'fillPx'),
        ('account get-balance', okx.BALANCE, 'availBal'),
    ],
)
def test_read_only_fields(
    wire: Mock, capsys: pytest.CaptureFixture[str], command: str, path: str, expected: str
) -> None:
    row = {'instId': ID, 'uid': FAKES[0], 'label': FAKES[1], 'debug': FAKES[2], expected: '123'}
    wire.http.getresponse.return_value = reply(
        {'details': [row | {'ccy': 'USDT'}]} if path == okx.BALANCE else row
    )
    assert run(command, '') == 0
    out = capsys.readouterr().out
    assert all(value not in out for value in FAKES)
    assert json.loads(out)['data'][0][expected] == '123'
    assert wire.http.request.call_count == 1
    method, url = wire.http.request.call_args.args
    assert method == 'GET'
    assert url.startswith(path + '?')
    if path == okx.TICKER:
        wire.credentials.assert_not_called()
    else:
        assert wire.credentials.call_count == 3


@pytest.mark.parametrize(
    'command',
    [
        'account get-positions --symbol ANTUSDT',
        'trade get-open-orders --symbol ANTUSDT',
        'trade get-order --symbol ANTUSDT --order-id 123',
        'trade get-fills --symbol ANTUSDT',
    ],
)
def test_scope_mismatch(wire: Mock, command: str) -> None:
    wire.http.getresponse.return_value = reply({'instId': 'BTC-USDT-SWAP', 'ordId': '123'})
    assert run(command, '') == 1
    assert not posts(wire)


def test_single_cancel_wrong_ack(ready: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply({'ordId': '124', 'sCode': '0'}),
    ]
    assert run('trade cancel-order --symbol ANTUSDT --order-ids 123') == 6
    post = posts(ready)[0]
    assert post.args == ('POST', '/api/v5/trade/cancel-order')
    assert json.loads(post.kwargs['body']) == {'instId': ID, 'ordId': '123'}
    assert 'unknown' in capsys.readouterr().out


def test_product_snapshot_changed(ready: Mock) -> None:
    eth = PRODUCT | {'instId': 'ETH-USDT-SWAP', 'instCategory': '1', 'ctValCcy': 'ETH'}
    ready.http.getresponse.side_effect = [reply(eth), reply(eth | {'ctVal': '0.01'})]
    assert run(LADDER.replace('ANTUSDT', 'ETH-USDT-SWAP')) == 1
    assert not posts(ready)


@pytest.mark.parametrize(
    'command',
    [
        LONG,
        LADDER + ' --lot 0.001',
        BATCH,
        CLOSE,
        AMEND,
        'trade cancel-order --symbol ANTUSDT --order-ids 123',
    ],
)
def test_without_submit_is_offline(
    wire: Mock, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    assert run(command, '') == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'preview'
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_specific_size_with_available(ready: Mock) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply(POS | {'availPos': '2'}),
        reply(CLOSING),
        reply(ACCEPT),
    ]
    assert run(CLOSE) == 0
    assert len(posts(ready)) == 1
    assert ready.http.request.call_count == 5


def test_top_level_protection(ready: Mock) -> None:
    current = EXISTING | ALGO | {'attachAlgoOrds': []}
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply(current),
        reply(current),
        reply(ACCEPT),
    ]
    assert run('trade amend-order --symbol ANTUSDT --order-id 123 --price 99') == 0
    assert 'newSz' not in json.loads(posts(ready)[0].kwargs['body'])


def test_available_cannot_override_reservations(ready: Mock) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply(POS | {'availPos': '5'}),
        reply(CLOSING | {'sz': '6'}),
    ]
    assert run(CLOSE) == 1
    assert not posts(ready)


def test_market_stale(ready: Mock) -> None:
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply({'instId': ID, 'last': '100', 'ts': '1'}),
    ]
    assert run(LONG.replace('--order-type limit --price 100', '--order-type market')) == 1
    assert not posts(ready)


def test_maximum_batch(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            LADDER.replace('count 3', 'count 20')
            .replace('end 100', 'end 117')
            .replace('0.005', '0.02')
            .replace('110', '120')
            + ' --lot 0.001',
            '',
        )
        == 0
    )
    plan = json.loads(capsys.readouterr().out)
    assert len({item['clOrdId'] for item in plan['orders']}) == 20
    assert plan['totalSz'] == '0.020'
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    'command',
    [
        LADDER + ' --lot 0.0001',
        AMEND.replace('99', '99.001'),
        LONG.replace('ANTUSDT', 'BTC-USDT-SWAP'),
    ],
)
def test_off_grid_uses_public_rules(command: str, wire: Mock) -> None:
    product = PRODUCT
    if 'BTC-USDT-SWAP' in command:
        product = PRODUCT | {
            'instId': 'BTC-USDT-SWAP',
            'ctValCcy': 'BTC',
            'lotSz': '0.01',
            'minSz': '0.01',
        }
    wire.http.getresponse.return_value = reply(product)
    assert run(command, '--check') == 1
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(('direction', 'side'), [('long', 'buy'), ('short', 'sell')])
@pytest.mark.parametrize('mode', ['none', 'sl', 'tp', 'tp_sl'])
def test_open_protection(
    direction: str, side: str, mode: str, ready: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = f'trade place-order --side {"buy" if direction == "long" else "sell"} --order-type limit --symbol ANTUSDT --position-side {direction} --margin-mode isolated --quantity 1 --price 100'
    if 'sl' in mode:
        cmd += ' --sl ' + ('90' if direction == 'long' else '110')
    if 'tp' in mode:
        cmd += ' --tp ' + ('110' if direction == 'long' else '90')
    ready.http.getresponse.side_effect = [
        reply(PRODUCT),
        ready.config,
        reply({'clOrdId': CLIENT_ID, 'ordId': '123', 'sCode': '0'}),
    ]
    assert run(cmd) == 0
    preview = json.loads(capsys.readouterr().out)['events'][0]
    assert preview['attachedProtection'] == [mode]
    payload = json.loads(posts(ready)[0].kwargs['body'])
    assert payload['side'] == side
    assert payload['posSide'] == direction
    assert ('attachAlgoOrds' in payload) == (mode != 'none')
    for leg in ('tp', 'sl'):
        assert (leg + 'TriggerPx' in payload.get('attachAlgoOrds', [{}])[0]) == (leg in mode)


def test_batch_mixed_protection(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BATCH.replace(' 90 110', ''), '') == 0
    assert json.loads(capsys.readouterr().out)['attachedProtection'] == ['none', 'tp_sl']


@pytest.mark.parametrize(
    ('command', 'feature'),
    [
        (BATCH + ' --order 100 1 90 110' * 19, 'batch_limit'),
        (
            'trade cancel-order --symbol ANTUSDT --order-ids ' + ' '.join(map(str, range(1, 22))),
            'cancel_limit',
        ),
    ],
)
def test_exceeding_native_limit_never_splits(
    command: str, feature: str, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(command) == 3
    data = json.loads(capsys.readouterr().out)
    assert data['status'] == 'not_sent'
    assert data['error']['capability'] == feature
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()
