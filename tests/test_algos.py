"""Intercept all exchange requests, including both price references."""

import json
import time
from typing import TYPE_CHECKING

import pytest

from votli.exchanges.okx import algos
from votli.exchanges.okx import client as okx

from tests.helpers import CLIENT_ID, FAKES, ID, PRODUCT, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


BASE = 'ANTUSDT --position-side short --margin-mode cross --quantity 2'
OCO = f'trade place-algo-order --symbol {BASE} --tp 90 --sl 110 --sl-type mark'
EDIT = f'trade amend-algo-order --symbol {BASE} --tp 90 --tp-type last --sl 110 --sl-type mark --algo-id 456'
CANCEL = 'trade cancel-algo-order --symbol ANTUSDT --algo-id 456'
ACK = {'sCode': '0', 'algoId': '456', 'algoClOrdId': CLIENT_ID}
POS = {'instId': ID, 'posSide': 'short', 'mgnMode': 'cross', 'pos': '5', 'availPos': '5'}
CURRENT = {
    'instId': ID,
    'ordType': 'oco',
    'side': 'buy',
    'posSide': 'short',
    'tdMode': 'cross',
    'tpTriggerPx': '95',
    'slTriggerPx': '112',
    'tpOrdPx': '-1',
    'slOrdPx': '-1',
    'tpTriggerPxType': 'last',
    'slTriggerPxType': 'mark',
    'sz': '3',
    'algoId': '456',
    'state': 'live',
    'reduceOnly': 'true',
}
SL = {k: v for k, v in CURRENT.items() if not k.startswith('tp')} | {
    'ordType': 'conditional',
    'algoId': '457',
}


def posts(wire: Mock) -> list:
    return [c for c in wire.http.request.call_args_list if c.args[0] == 'POST']


def price_reply(last: str = '100', mark: str = '101') -> Mock:
    return reply(
        {'instId': ID, 'markPx': mark, 'last': last, 'ts': str(time.time_ns() // 1_000_000)}
    )


def checks(wire: Mock, *existing: dict) -> list:
    return [
        reply(PRODUCT),
        wire.config,
        reply(*existing),
        reply(),
        reply(),
        reply(POS),
        reply(),
        price_reply(),
        price_reply(),
    ]


def test_default_pending_separates_four_concurrent_stops(
    wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [SL | {'algoId': str(i + 1), 'uid': FAKES[0], 'tag': FAKES[1]} for i in range(4)]
    wire.http.getresponse.side_effect = [reply(), reply(*rows), reply(), reply()]
    assert run('trade get-open-orders --symbol ANTUSDT', '') == 0
    out = capsys.readouterr().out
    assert all(fake not in out for fake in FAKES)
    result = json.loads(out)
    assert result['ordinaryCount'] == 0
    assert result['algoCounts'] == {'conditional': 4, 'oco': 0, 'trigger': 0, 'move_order_stop': 0}
    assert result['algos'][0]['slTriggerPxType'] == 'mark'
    assert result['algos'][0]['reduceOnly'] == 'true'
    assert len(result['algos']) == 4
    assert not posts(wire)
    assert 'ordType=conditional%2Coco' in wire.http.request.call_args_list[1].args[1]


def test_algo_only(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    wire.http.getresponse.side_effect = [
        reply(CURRENT),
        reply(CURRENT | {'ordType': 'trigger', 'algoId': '2', 'triggerPx': '99'}),
        reply(),
    ]
    assert run('trade get-open-algo-orders --symbol ANTUSDT --limit 1', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['possiblyTruncated'] == ['conditional,oco', 'trigger']
    assert result['data'][1]['triggerPx'] == '99'
    assert not posts(wire)


@pytest.mark.parametrize(
    'bad',
    [
        reply(code='50004'),
        reply(CURRENT | {'instId': 'BTC-USDT-SWAP'}),
        reply(CURRENT, CURRENT),
        reply(CURRENT | {'ordType': 'trigger'}),
        reply(CURRENT | {'algoId': 'not-valid'}),
    ],
)
def test_no_false_empty(wire: Mock, bad: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    wire.http.getresponse.side_effect = [reply(), bad, reply(), reply()]
    assert run('trade get-open-orders --symbol ANTUSDT', '') == 1
    assert json.loads(capsys.readouterr().out)['error']['code'] == 'failed'
    assert not posts(wire)


@pytest.mark.parametrize('match', [True, False])
def test_detail(wire: Mock, match: bool) -> None:
    wire.http.getresponse.return_value = reply(
        CURRENT | {'algoClOrdId': 'safe' if match else 'other'}
    )
    assert run('trade get-algo-order --symbol ANTUSDT --algo-client-id safe', '') == (
        0 if match else 1
    )
    assert wire.http.request.call_args.args == ('GET', okx.ALGO + '?algoClOrdId=safe')


@pytest.mark.parametrize(
    'opts',
    ['', '--tp 120 --sl 95', '--sl 0', '--tp 97.001', '--sl 100 --tp-type mark', '--tp 98 --sl 98'],
)
def test_invalid(wire: Mock, opts: str) -> None:
    wire.http.getresponse.return_value = reply(PRODUCT)
    assert run(f'trade place-algo-order --symbol {BASE} {opts}', '--check') == 1
    wire.credentials.assert_not_called()


@pytest.mark.parametrize('opts', ['--tp 99', '--sl 110', '--tp 99 --sl 110'])
def test_preview(wire: Mock, opts: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(f'trade place-algo-order --symbol {BASE} {opts}', '') == 0
    order = json.loads(capsys.readouterr().out)['order']
    assert order['side'] == 'buy'
    assert order['posSide'] == 'short'
    assert order['reduceOnly'] is True
    assert order['ordType'] == ('oco' if opts.count('--') == 2 else 'conditional')
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize('command', [OCO, CANCEL, EDIT])
def test_no_submit_is_offline(wire: Mock, command: str) -> None:
    assert run(command, '') == 0
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_place(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    wire.http.getresponse.side_effect = [*checks(wire, CURRENT | {'algoId': '888'}), reply(ACK)]
    assert run(OCO) == 0
    output = capsys.readouterr().out
    assert json.loads(output)['rawResponse'] == {'code': '0', 'data': [ACK]}
    (post,) = posts(wire)
    assert post.args == ('POST', okx.ALGO)
    payload = json.loads(post.kwargs['body'])
    assert payload['algoClOrdId'] == CLIENT_ID
    assert payload['ordType'] == 'oco'
    assert payload['slTriggerPxType'] == 'mark'
    assert payload['tpTriggerPxType'] == 'last'
    assert payload['tpOrdPx'] == payload['slOrdPx'] == '-1'
    wire.confirm.assert_not_called()


@pytest.mark.parametrize(
    'problem',
    ['overflow', 'full', 'dynamic', 'stale', 'mark', 'last', 'ordinary', 'mode', 'badside'],
)
def test_preflight_failure(wire: Mock, problem: str) -> None:
    responses = checks(wire)
    errors = {
        'overflow': (2, reply(SL, CURRENT)),
        'full': (2, reply(*(SL | {'algoId': str(i + 1)} for i in range(100)))),
        'dynamic': (2, reply(SL | {'closeFraction': '1'})),
        'stale': (7, reply({'instId': ID, 'ts': '1', 'last': '100'})),
        'mark': (8, price_reply(mark='110')),
        'last': (7, price_reply(last='90')),
        'ordinary': (6, reply(SL | {'sz': '4', 'accFillSz': '0'})),
        'mode': (1, reply({'posMode': 'net_mode'})),
        'badside': (2, reply(SL | {'side': ''})),
    }
    i, bad = errors[problem]
    responses[i] = bad
    wire.http.getresponse.side_effect = responses
    assert run(OCO) == 1
    assert not posts(wire)


def test_both_mark(wire: Mock) -> None:
    wire.http.getresponse.side_effect = [*checks(wire)[:-1], reply(ACK)]
    assert run(OCO + ' --tp-type mark') == 0
    assert sum(c.args[1].startswith(okx.MARK) for c in wire.http.request.call_args_list) == 1
    assert not any(c.args[1].startswith(okx.TICKER) for c in wire.http.request.call_args_list)
    body = json.loads(posts(wire)[0].kwargs['body'])
    assert body['tpTriggerPxType'] == body['slTriggerPxType'] == 'mark'


def test_cancel(wire: Mock) -> None:
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply(CURRENT),
        reply(CURRENT),
        reply(ACK),
    ]
    assert run(CANCEL) == 0
    (post,) = posts(wire)
    assert post.args == ('POST', okx.CANCEL_ALGO)
    assert json.loads(post.kwargs['body']) == [{'instId': ID, 'algoId': '456'}]
    wire.confirm.assert_not_called()


@pytest.mark.parametrize('missing', ['--tp-type last', '--sl-type mark'])
def test_amend_requires_trigger_source(wire: Mock, missing: str) -> None:
    assert run(EDIT.replace(missing, ''), '') == 1
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    'change',
    [
        {'state': 'pause'},
        {'sz': '4'},
        {'slTriggerPx': '140'},
        {'tpTriggerPxType': 'mark'},
        {'reduceOnly': 'false'},
    ],
)
def test_pending_changed_after_snapshot(wire: Mock, change: dict) -> None:
    responses = checks(wire, CURRENT | change)
    responses[2:2] = [reply(CURRENT), reply(CURRENT)]
    wire.http.getresponse.side_effect = [*responses, reply(ACK)]
    assert run(EDIT) == 1
    assert not posts(wire)


def test_edit(wire: Mock) -> None:
    responses = checks(wire, CURRENT)
    responses[2:2] = [reply(CURRENT), reply(CURRENT)]
    wire.http.getresponse.side_effect = [*responses, reply(ACK)]
    assert run(EDIT) == 0
    (post,) = posts(wire)
    assert post.args == ('POST', okx.AMEND_ALGO)
    assert json.loads(post.kwargs['body']) == {
        'instId': ID,
        'algoId': '456',
        'newSz': '2',
        'cxlOnFail': False,
        'newTpTriggerPx': '90',
        'newSlTriggerPx': '110',
        'newTpOrdPx': '-1',
        'newSlOrdPx': '-1',
        'newSlTriggerPxType': 'mark',
        'newTpTriggerPxType': 'last',
    }
    wire.confirm.assert_not_called()


@pytest.mark.parametrize(
    'change',
    [
        {'state': 'effective'},
        {'side': 'sell'},
        {'algoId': '78'},
        {'ordType': 'conditional'},
        {'tpOrdPx': '98'},
        {'sz': '1'},
    ],
)
def test_changed(wire: Mock, change: dict) -> None:
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply(CURRENT),
        reply(CURRENT | change),
    ]
    assert run(EDIT) == 1
    assert not posts(wire)


@pytest.mark.parametrize(
    'ack',
    [
        TimeoutError(),
        reply(ACK | {'algoClOrdId': 'wrong'}),
        reply(ACK | {'sCode': '50004'}, code='1'),
        reply(ACK, ACK),
        reply(ACK, code='1'),
        reply(ACK | {'algoId': ''}),
    ],
)
def test_no_replay(wire: Mock, ack: object, capsys: pytest.CaptureFixture[str]) -> None:
    wire.http.getresponse.side_effect = [*checks(wire), ack]
    assert run(OCO) == 6
    assert len(posts(wire)) == 1
    output = capsys.readouterr().out
    lookup = json.loads(output)['lookup']
    assert (
        lookup == f'vt --venue okx trade get-algo-order --symbol {ID} --algo-client-id {CLIENT_ID}'
    )
    wire.credentials.side_effect = ('fake-key', 'fake-secret', 'fake-passphrase')
    wire.http.getresponse.side_effect = [reply(CURRENT | {'algoClOrdId': CLIENT_ID})]
    assert run(lookup.removeprefix('vt '), '') == 0
    assert wire.http.request.call_args.args == ('GET', okx.ALGO + '?algoClOrdId=' + CLIENT_ID)
    assert len(posts(wire)) == 1


def test_rejected() -> None:
    assert (
        algos.outcome(
            {'algoId': '123'}, {'code': '1', 'data': [{'algoId': '123', 'sCode': '51000'}]}
        )['status']
        == 'rejected'
    )


@pytest.mark.parametrize(
    ('name', 'rule', 'size', 'rc'),
    [
        ('OPENAI', 'pre_market', '38', 0),
        ('OPENAI', 'pre_market', '38.01', 1),
        ('OPENAI', 'normal', '1', 0),
        ('MINIMAX', 'normal', '1', 0),
        ('ZHIPU', 'normal', '1', 0),
        ('MINIMAX', 'pre_market', '1', 0),
        ('OTHER', 'normal', '1', 0),
    ],
)
def test_equity_checks(wire: Mock, name: str, rule: str, size: str, rc: int) -> None:
    symbol = f'{name}-USDT-SWAP'
    wire.http.getresponse.return_value = reply(
        PRODUCT
        | {
            'instId': symbol,
            'ctValCcy': name,
            'ruleType': rule,
            'maxStopSz': '38',
        }
    )
    command = OCO.replace('ANTUSDT', symbol).replace('--quantity 2', f'--quantity {size}')
    assert run(command, '--check') == rc
    wire.credentials.assert_not_called()
    assert wire.http.request.call_count == 1
    assert wire.http.request.call_args.args[0] == 'GET'


@pytest.mark.parametrize('mode', ['', '--check'])
def test_pre_market_missing_transition_metadata(wire: Mock, mode: str) -> None:
    symbol = 'OPENAI-USDT-SWAP'
    wire.http.getresponse.return_value = reply(
        PRODUCT | {'instId': symbol, 'ctValCcy': 'OPENAI', 'ruleType': 'pre_market'}
    )
    assert run(
        f'trade place-order --symbol {symbol} --side sell --order-type limit --position-side short --margin-mode cross --quantity 1 --price 100 --sl 110 --tp 90',
        mode,
    ) == (1 if mode else 0)
    wire.credentials.assert_not_called()


def test_position_limit_stop(wire: Mock) -> None:
    wire.http.getresponse.side_effect = [*checks(wire), reply(ACK)]
    assert run(OCO + ' --tp-limit 91') == 0
    payload = json.loads(posts(wire)[0].kwargs['body'])
    assert payload['tpOrdPx'] == '91'
    assert payload['slOrdPx'] == '-1'
    assert payload['ordType'] == 'oco'


def test_attached_limit_stop(wire: Mock) -> None:
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        price_reply(),
        price_reply(),
        reply({'ordId': '123', 'clOrdId': CLIENT_ID, 'sCode': '0'}),
    ]
    assert (
        run(
            'trade place-order --symbol '
            + BASE
            + ' --side sell --order-type market --tp 90 --tp-type mark --sl 110 --sl-type last --sl-limit 111'
        )
        == 0
    )
    legs = json.loads(posts(wire)[0].kwargs['body'])['attachAlgoOrds']
    assert legs == [
        {
            'tpTriggerPx': '90',
            'tpTriggerPxType': 'mark',
            'tpOrdPx': '-1',
            'slTriggerPx': '110',
            'slTriggerPxType': 'last',
            'slOrdPx': '111',
        }
    ]


def test_limit_only_does_not_use_market_max(wire: Mock) -> None:
    product = PRODUCT | {'maxMktSz': '1'}
    wire.http.getresponse.side_effect = [reply(product), reply(product)]
    assert run(OCO + ' --tp-limit 91 --sl-limit 111', '--check') == 0
    assert run(OCO + ' --tp-limit 91', '--check') == 1
    assert not posts(wire)
