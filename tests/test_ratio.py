"""Synthetic orders only. conftest intercepts HTTPS and all credential input."""

import json
import time
from typing import TYPE_CHECKING

import pytest

from tests.helpers import CLIENT_ID, ID, PRODUCT, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


BASE = 'trade place-order --side sell --symbol ANTUSDT --order-type market --position-side short --margin-mode cross --quantity 3 --trigger-type last'
SPLIT = BASE + ' --tp-pct 2.25 8 --tp-quantities 1 2 --sl-pct 3'
SINGLE = BASE.replace('short', 'long').replace('sell', 'buy') + ' --tp-pct 6 --sl-pct 1.5'
ACCEPT = {'ordId': '123', 'sCode': '0', 'clOrdId': CLIENT_ID}
FILLED = {
    'instId': ID,
    'ordId': '123',
    'clOrdId': CLIENT_ID,
    'state': 'filled',
    'sz': '3',
    'accFillSz': '3',
    'avgPx': '100',
    'side': 'sell',
    'ordType': 'market',
    'posSide': 'short',
    'tdMode': 'cross',
}
LIVE = {
    'instId': ID,
    'tdMode': 'cross',
    'side': 'buy',
    'posSide': 'short',
    'ordType': 'conditional',
    'state': 'live',
    'reduceOnly': 'true',
    'tpTriggerPxType': 'last',
    'tpOrdPx': '-1',
}
FIRST = LIVE | {
    'algoId': '71',
    'algoClOrdId': CLIENT_ID[:29] + 'S00',
    'sz': '1',
    'tpTriggerPx': '97.75',
}
SECOND = LIVE | {
    'algoId': '72',
    'algoClOrdId': CLIENT_ID[:29] + 'S01',
    'sz': '2',
    'tpTriggerPx': '92',
}
STOP = {
    'instId': ID,
    'tdMode': 'cross',
    'side': 'buy',
    'posSide': 'short',
    'ordType': 'conditional',
    'state': 'live',
    'reduceOnly': 'true',
    'algoId': '73',
    'algoClOrdId': CLIENT_ID[:29] + 'S02',
    'sz': '3',
    'slTriggerPxType': 'last',
    'slOrdPx': '-1',
    'slTriggerPx': '103',
}


def responses(*after: object, last: str = '101', level: str = '2') -> list:
    return [
        reply(PRODUCT),
        reply({'posMode': 'long_short_mode', 'acctLv': level}),
        reply({'instId': ID, 'last': last, 'ts': str(time.time_ns() // 1_000_000)}),
        *after,
    ]


def receipt(wire: Mock, capsys: pytest.CaptureFixture[str]) -> dict:
    output = capsys.readouterr().out
    assert sum(c.args[0] == 'POST' for c in wire.http.request.call_args_list) == 1
    return json.loads(output)


def test_split_acceptance_and_live_readback(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    wire.http.getresponse.side_effect = responses(
        reply(ACCEPT),
        reply(FILLED),
        reply(STOP, SECOND, FIRST),
        reply(),
        reply(),
    )
    assert run(SPLIT) == 0
    result = receipt(wire, capsys)
    assert result['status'] == 'accepted'
    assert result['rawResponse'] == {'code': '0', 'data': [ACCEPT]}
    assert result['execution']['avgPx'] == '100'
    assert result['protectionStatus'] == 'live'
    assert [p['algoId'] for p in result['protections']] == ['71', '72', '73']
    call = wire.http.request.call_args_list[3]
    assert call.args == ('POST', '/api/v5/trade/order')
    order = json.loads(call.kwargs['body'])
    assert order['stpMode'] == 'cancel_taker'
    assert order['side'] == 'sell'
    assert order['ordType'] == 'market'
    assert 'px' not in order
    a, b, stop = order['attachAlgoOrds']
    tp = {'tpOrdPx': '-1', 'tpTriggerPxType': 'last', 'tpOrdKind': 'condition'}
    assert a == tp | {
        'sz': '1',
        'tpTriggerRatio': '-0.0225',
        'attachAlgoClOrdId': FIRST['algoClOrdId'],
    }
    assert b == tp | {
        'sz': '2',
        'tpTriggerRatio': '-0.08',
        'attachAlgoClOrdId': SECOND['algoClOrdId'],
    }
    assert stop == {
        'slTriggerRatio': '0.03',
        'slTriggerPxType': 'last',
        'slOrdPx': '-1',
        'amendPxOnTriggerType': '0',
        'attachAlgoClOrdId': STOP['algoClOrdId'],
    }


def test_single_long(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(SINGLE, '') == 0
    order = json.loads(capsys.readouterr().out)['order']
    [leg] = order['attachAlgoOrds']
    assert 'sz' not in leg
    assert order['side'] == 'buy'
    assert leg['tpTriggerRatio'] == '0.06'
    assert leg['slTriggerRatio'] == '-0.015'
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()
    parent = FILLED | {'side': 'buy', 'posSide': 'long'}
    algo = FIRST | {
        'ordType': 'oco',
        'posSide': 'long',
        'side': 'sell',
        'sz': '3',
        'tpTriggerPx': '106',
        'slTriggerPx': '98.5',
        'slTriggerPxType': 'last',
        'slOrdPx': '-1',
    }
    wire.http.getresponse.side_effect = responses(
        reply(ACCEPT),
        reply(parent),
        reply(algo),
        reply(),
        reply(),
        level='3',
    )
    assert run(SINGLE) == 0
    assert receipt(wire, capsys)['protectionStatus'] == 'live'


@pytest.mark.parametrize(
    'command',
    [
        SPLIT.replace('ANTUSDT', 'OPENAI-USDT-SWAP').replace('1 2', '0 3'),
        SPLIT.replace('last', 'mark'),
        SPLIT.replace('--trigger-type last', ''),
        SPLIT.replace('--order-type market', '--order-type limit --price 100'),
        SPLIT + ' --tp 90',
        SPLIT.replace('--sl-pct 3', '--sl-pct 0 --sl 1'),
        SPLIT + ' --sl 100',
        SPLIT + ' --sl-pct 6',
        BASE,
        BASE + ' --tp 90 --sl 110',
    ],
)
def test_bad_combinations(wire: Mock, command: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(command)
    assert exc.value.code == 2
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'command',
    [
        SPLIT.replace('2.25', '0'),
        SPLIT.replace('2.25', '-1'),
        SPLIT.replace('2.25', '2.251'),
        SPLIT.replace('2.25', '8'),
        SPLIT.replace('2.25', '9'),
        SPLIT.replace(' 8 ', ' 100 '),
        SPLIT.replace('1 2', '1 1'),
        SPLIT.replace('1 2', '3'),
        SPLIT.replace('1 2', '0.0001 2.9998'),
        SPLIT.replace('--tp-quantities 1 2', ''),
        SINGLE + ' --tp-quantities 3',
        SINGLE.replace('1.5', '100'),
        BASE + ' --tp-pct 1 2 3 4 5 6 7 8 9 10 11 --sl-pct 3',
    ],
)
def test_invalid_ratio(wire: Mock, command: str) -> None:
    assert run(command, '') == 1
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(('level', 'last'), [('4', '100'), ('', '100'), ('2', '0.01'), ('3', '0')])
def test_unsupported_before_post(wire: Mock, level: str, last: str) -> None:
    wire.http.getresponse.side_effect = responses(level=level, last=last)
    assert run(SPLIT) == 1
    assert all(c.args[0] == 'GET' for c in wire.http.request.call_args_list)


@pytest.mark.parametrize(
    'change',
    [
        {'sz': '3'},
        {'state': 'pause'},
        {'tpTriggerPx': '98'},
        {'tpTriggerPxType': 'mark'},
        {'tpTriggerRatio': '-0.03'},
        {'slTriggerPx': '103'},
        {'algoClOrdId': 'old'},
        {'side': 'sell'},
        {'failCode': '12'},
        {'reduceOnly': 'false'},
    ],
)
def test_mismatched_protection(
    wire: Mock, capsys: pytest.CaptureFixture[str], change: dict
) -> None:
    wire.http.getresponse.side_effect = responses(
        reply(ACCEPT),
        reply(FILLED),
        reply(FIRST | change, SECOND, STOP),
        reply(),
        reply(),
    )
    assert run(SPLIT) == 0
    assert receipt(wire, capsys)['protectionStatus'] == 'unverified'


@pytest.mark.parametrize(
    ('detail', 'status'),
    [
        (reply(FILLED | {'state': 'partially_filled', 'accFillSz': '1'}), 'unverified'),
        (reply(FILLED | {'clOrdId': 'other'}), 'unverified'),
        (reply(FILLED | {'failCode': '51008'}), 'failed'),
        (reply(FILLED | {'attachAlgoOrds': [{'failCode': '51008'}]}), 'failed'),
        (TimeoutError(), 'unverified'),
    ],
)
def test_no_repeat_after_acceptance(
    wire: Mock, capsys: pytest.CaptureFixture[str], detail: object, status: str
) -> None:
    wire.http.getresponse.side_effect = responses(reply(ACCEPT), detail)
    assert run(SPLIT) == 0
    result = receipt(wire, capsys)
    assert result['status'] == 'accepted'
    assert result['protectionStatus'] == status
    assert result['lookup'].endswith('--order-id 123')


@pytest.mark.parametrize(
    ('response', 'code'), [(TimeoutError(), 6), (reply({'sCode': '54079'}, code='1'), 4)]
)
def test_no_unprotected_fallback(
    wire: Mock, capsys: pytest.CaptureFixture[str], response: object, code: int
) -> None:
    wire.http.getresponse.side_effect = responses(response)
    assert run(SPLIT) == code
    assert receipt(wire, capsys)['status'] == ('unknown' if code == 6 else 'rejected')


@pytest.mark.parametrize(
    ('average', 'tp', 'sl', 'expected'),
    [
        (
            '100.0000000000000000001',
            '94.000000000000000000094',
            '101.5000000000000000001015',
            'live',
        ),
        ('100.03', '94.0282', '101.53045', 'live'),
        ('100.1234567890123456', '94.1160493816716049', '101.6253086408475308', 'live'),
        ('100.1234567890123459', '94.1160493816716051', '101.6253086408475311', 'live'),
        ('100.1234567890123456', '94.1160493816716048', '101.6253086408475308', 'unverified'),
        ('100.1234567890123456', '94.1160493816716049', '101.6253086408475309', 'unverified'),
        ('100.1234567890123456', '94.11604938167160487', '101.6253086408475308', 'unverified'),
        ('100.03', '94.03', '101.53', 'live'),
        ('100.03', '94.0281', '101.53045', 'unverified'),
        ('100.03', '94.0282', '101.53046', 'unverified'),
        ('100.03', '94.04', '101.53', 'unverified'),
        ('100.03', '94.0282', '0', 'unverified'),
        ('100.03', '94.0282', 'NaN', 'unverified'),
    ],
)
def test_dynamic_trigger_precision(
    wire: Mock, capsys: pytest.CaptureFixture[str], average: str, tp: str, sl: str, expected: str
) -> None:
    # Actual average differs from the ticker. Exact ratio prices can fall between ticks.
    algo = FIRST | {
        'ordType': 'oco',
        'sz': '3',
        'tpTriggerPx': tp,
        'slTriggerPx': sl,
        'slTriggerPxType': 'last',
        'slOrdPx': '-1',
    }
    wire.http.getresponse.side_effect = responses(
        reply(ACCEPT),
        reply(FILLED | {'avgPx': average}),
        reply(algo),
        reply(),
        reply(),
    )
    assert run(BASE + ' --tp-pct 6 --sl-pct 1.5') == 0
    result = receipt(wire, capsys)
    assert result['protectionStatus'] == expected
    if expected == 'live':
        assert result['protections'][0]['tpTriggerPx'] == tp
        assert result['protections'][0]['slTriggerPx'] == sl


@pytest.mark.parametrize(
    'cmd',
    [
        'trade place-order --side sell --symbol ANTUSDT --position-side short --margin-mode cross --quantity 3 --order-type market --tp 94.0282 --sl 101.53',
        SPLIT.replace('1 2', '0.0001 2.9999'),
    ],
)
def test_live_tick_alignment(wire: Mock, cmd: str) -> None:
    wire.http.getresponse.return_value = reply(PRODUCT)
    assert run(cmd, '--check') == 1
    wire.credentials.assert_not_called()


PRE = 'OPENAI-USDT-SWAP'
PRE_CMD = BASE.replace('ANTUSDT', PRE) + ' --tp-pct 6 --sl-pct 3'
PRE_PRODUCT = PRODUCT | {
    'instId': PRE,
    'ctValCcy': 'OPENAI',
    'ruleType': 'pre_market',
    'preMktSwTime': '',
    'upcChg': [],
}


@pytest.mark.parametrize(
    'change',
    [
        {'state': 'post_only'},
        {'ruleType': 'unknown'},
        {'preMktSwTime': '123'},
        {'upcChg': [{}]},
        {'maxStopSz': '2'},
        {'maxMktSz': '2'},
    ],
)
def test_pre_market_product_gate(wire: Mock, change: dict) -> None:
    wire.http.getresponse.return_value = reply(PRE_PRODUCT | change)
    assert run(PRE_CMD, '--check') == 1
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'command',
    [
        PRE_CMD.replace('short', 'long').replace('sell', 'buy'),
        PRE_CMD.replace('cross', 'isolated'),
        f'trade place-order --side sell --symbol {PRE} --order-type market --position-side short --margin-mode cross --quantity 3 --tp 94 --sl 103',
    ],
)
def test_pre_market_shape(wire: Mock, command: str) -> None:
    assert run(command, '') == 0
    wire.connect.assert_not_called()


def test_pre_market_protected_short(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    algo = FIRST | {
        'instId': PRE,
        'ordType': 'oco',
        'sz': '3',
        'tpTriggerPx': '94',
        'slTriggerPx': '103',
        'slTriggerPxType': 'last',
        'slOrdPx': '-1',
    }
    sequence = responses(
        reply(ACCEPT), reply(FILLED | {'instId': PRE}), reply(algo), reply(), reply()
    )
    sequence[0] = reply(PRE_PRODUCT)
    sequence[2] = reply({'instId': PRE, 'last': '101', 'ts': str(time.time_ns() // 1_000_000)})
    wire.http.getresponse.side_effect = [reply(PRE_PRODUCT), *sequence]
    assert run(PRE_CMD) == 0
    assert receipt(wire, capsys)['protectionStatus'] == 'live'
    post = next(c for c in wire.http.request.call_args_list if c.args[0] == 'POST')
    [leg] = json.loads(post.kwargs['body'])['attachAlgoOrds']
    assert leg['tpTriggerRatio'] == '-0.06'
    assert leg['slTriggerRatio'] == '0.03'


@pytest.mark.parametrize(
    ('flags', 'mode'),
    [('--tp-pct 5', 'tp'), ('--sl-pct 3', 'sl'), ('--tp-pct 5 10 --tp-quantities 1 2', 'tp')],
)
def test_one_sided_ratio(flags: str, mode: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BASE + ' ' + flags, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['attachedProtection'] == [mode]
    assert all(
        mode + 'TriggerRatio' in leg and 'attachAlgoClOrdId' in leg
        for leg in data['order']['attachAlgoOrds']
    )


@pytest.mark.parametrize('symbol', ['OPENAI', 'OTHER'])
@pytest.mark.parametrize(('direction', 'margin'), [('long', 'cross'), ('short', 'isolated')])
def test_no_symbol_specific_entry_policy(
    symbol: str, direction: str, margin: str, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    code = f'{symbol}-USDT-SWAP'
    wire.http.getresponse.return_value = reply(
        PRE_PRODUCT | {'instId': code, 'ctValCcy': symbol, 'ctVal': '3', 'tickSz': '0.0001'}
    )
    assert (
        run(
            f'trade place-order --side {"buy" if direction == "long" else "sell"} --order-type limit --symbol {code} --position-side {direction} --margin-mode {margin} --price 100.0001 --quantity 1',
            '--check',
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert data['attachedProtection'] == ['none']
    assert data['terms']['ctVal'] == '3'
    assert '无附带' in data['warning']
    wire.credentials.assert_not_called()
