"""Exercise the CLI and HTTPS wire format with fake credentials and no network."""

import base64
import getpass
import hmac
import json
import re
import sys
import warnings
from unittest.mock import Mock

import pytest

from votli.exchanges.okx import client as okx

from tests.helpers import CLIENT_ID, FAKES, ID, LONG, PRODUCT, reply, run, success


@pytest.mark.parametrize('check', [False, True])
def test_preview(wire: Mock, capsys: pytest.CaptureFixture[str], check: bool) -> None:
    wire.http.getresponse.return_value = reply(PRODUCT)
    assert run(mode='--check' if check else '') == 0
    output = json.loads(capsys.readouterr().out)
    assert output['productChecked'] is check
    assert output['order']['instId'] == ID
    assert '完全成交' in output['warning']
    wire.credentials.assert_not_called()
    wire.confirm.assert_not_called()
    if check:
        wire.http.request.assert_called_once_with(
            'GET', okx.PRODUCT, body=b'', headers={'Content-Type': 'application/json'}
        )
    else:
        wire.connect.assert_not_called()


@pytest.mark.parametrize('alias', ['ANTUSDT', 'ANTHROPICUSDT', ID])
@pytest.mark.parametrize(
    ('direction', 'side', 'margin', 'tp', 'sl'),
    [
        ('long', 'buy', 'isolated', '110', '90'),
        ('short', 'sell', 'cross', '90', '110'),
    ],
)
def test_submission(
    *,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
    alias: str,
    direction: str,
    side: str,
    margin: str,
    tp: str,
    sl: str,
) -> None:
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply({'ordId': '123', 'sCode': '0', 'clOrdId': CLIENT_ID}),
    ]
    command = f'trade place-order --symbol {alias} --side {side} --order-type limit --position-side {direction} --margin-mode {margin} --quantity 0.001 --price 100 --tp {tp} --sl {sl}'
    assert run(command) == 0
    captured = capsys.readouterr()
    assert '"status": "accepted"' in captured.out
    assert '"ordId": "123"' in captured.out
    assert '受理不代表成交' in captured.out
    assert all(value not in captured.out + captured.err for value in FAKES)
    wire.confirm.assert_not_called()
    assert wire.credentials.call_count == 3
    calls = wire.http.request.call_args_list
    assert [c.args for c in calls] == [
        ('GET', f'/api/v5/public/instruments?instType=SWAP&instId={ID}'),
        ('GET', '/api/v5/account/config'),
        ('POST', '/api/v5/trade/order'),
    ]
    for call in calls:
        headers = call.kwargs['headers']
        method, path = call.args
        if path == okx.PRODUCT:
            assert not any(key.startswith('OK-ACCESS') for key in headers)
            continue
        timestamp = headers['OK-ACCESS-TIMESTAMP']
        assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z', timestamp)
        message = (timestamp + method + path).encode() + call.kwargs['body']
        signature = hmac.new(FAKES[1].encode(), message, 'sha256').digest()
        assert headers['OK-ACCESS-SIGN'] == base64.b64encode(signature).decode()
        assert headers['OK-ACCESS-KEY'] == FAKES[0]
        assert headers['OK-ACCESS-PASSPHRASE'] == FAKES[2]
    assert json.loads(calls[-1].kwargs['body']) == {
        'clOrdId': CLIENT_ID,
        'instId': ID,
        'side': side,
        'posSide': direction,
        'tdMode': margin,
        'px': '100',
        'sz': '0.001',
        'ordType': 'limit',
        'stpMode': 'cancel_taker',
        'attachAlgoOrds': [
            {
                'tpTriggerPx': tp,
                'tpOrdPx': '-1',
                'tpTriggerPxType': 'last',
                'slTriggerPx': sl,
                'slOrdPx': '-1',
                'slTriggerPxType': 'last',
            }
        ],
    }


@pytest.mark.parametrize(
    'symbol', ['ANT-USDT-SWAP', 'XANT-USDT', 'ANTHROPIC-USD_UM_XPERP-31310912', 'BTC-USDT']
)
def test_other_instruments(wire: Mock, symbol: str) -> None:
    with pytest.raises(SystemExit):
        run(LONG.replace('ANTUSDT', symbol))
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize('bad', ['0', '1e3'])
def test_invalid_quantity(wire: Mock, bad: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(LONG.replace('0.001', bad), '--check')
    assert exc.value.code == 2
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    ('field', 'bad'),
    [
        ('0.001', '0.0009'),
        ('0.001', '0.0011'),
        ('100', 'NaN'),
        ('110', 'Infinity'),
        ('90', '0'),
        ('100', '100.001'),
        ('110', '110.001'),
        ('90', '90.001'),
        ('110', '100'),
        ('90', '101'),
        ('--side buy --position-side long', '--side sell --position-side short'),
    ],
)
def test_invalid_order(wire: Mock, field: str, bad: str) -> None:
    wire.http.getresponse.return_value = reply(PRODUCT)
    assert run(LONG.replace(field, bad), '--check') == 1
    assert all(c.args[0] == 'GET' for c in wire.http.request.call_args_list)
    wire.credentials.assert_not_called()


def test_unattended_submit_requires_profile(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run() == 1
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_no_echo_fallback(wire: Mock) -> None:
    def fallback(prompt: str) -> None:
        warnings.warn(prompt, getpass.GetPassWarning, stacklevel=2)
        pytest.fail('plaintext fallback reached')

    wire.credentials.side_effect = fallback
    assert run() == 1
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    'product',
    [
        reply(code='51001'),
        reply(),
        reply(PRODUCT, PRODUCT),
        *[
            reply(PRODUCT | {key: value})
            for key, value in [
                ('instId', 'ANT-USDT-SWAP'),
                ('state', 'suspend'),
                ('instCategory', ''),
                ('ctVal', ''),
                ('ctValCcy', 'ANT'),
                ('ctType', 'inverse'),
                ('tickSz', ''),
                ('lotSz', '0'),
                ('maxStopSz', '0.0001'),
                ('minSz', '1'),
                ('expTime', '12345'),
            ]
        ],
    ],
)
def test_product_must_match(wire: Mock, product: Mock) -> None:
    wire.http.getresponse.return_value = product
    assert run() == 1
    assert wire.http.request.call_count == 1


@pytest.mark.parametrize('mode', ['net_mode', '', 'long_short'])
def test_no_mode_change(wire: Mock, mode: str) -> None:
    wire.http.getresponse.side_effect = [reply(PRODUCT), reply({'posMode': mode})]
    assert run() == 1
    assert wire.http.request.call_count == 2


@pytest.mark.parametrize('status', ['1', '0'])
def test_rejected(wire: Mock, capsys: pytest.CaptureFixture[str], status: str) -> None:
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply({'sCode': '54092', 'sMsg': FAKES[0]}, code=status),
    ]
    assert run() == 4
    out = capsys.readouterr().out
    assert 'rejected' in out
    assert '54092' in out
    assert '免责声明' not in out
    assert '"reason"' not in out
    assert '"sMsg": "[REDACTED]"' in out
    assert FAKES[0] not in out


@pytest.mark.parametrize(
    'result',
    [
        TimeoutError(FAKES[1]),
        Mock(status=503),
        reply(code='50004'),
        reply({'sCode': '50004'}, code='1'),
        reply(),
        reply({'ordId': '1'}),
        reply({'sCode': '0', 'clOrdId': CLIENT_ID}),
        reply({'sCode': '0', 'ordId': '1', 'clOrdId': 'other'}),
    ],
)
def test_unknown_never_retries(
    wire: Mock, capsys: pytest.CaptureFixture[str], result: object
) -> None:
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, result]
    assert run() == 6
    captured = capsys.readouterr()
    assert FAKES[1] not in captured.out + captured.err
    assert 'unknown' in captured.out
    assert CLIENT_ID in captured.out
    assert '勿重复' in captured.out
    assert wire.http.request.call_count == 3


@pytest.mark.parametrize('mode', ['long_short_mode', 'net_mode', 'private-value'])
def test_read_only_account(wire: Mock, capsys: pytest.CaptureFixture[str], mode: str) -> None:
    wire.http.getresponse.return_value = reply(
        {'posMode': mode, 'uid': 'private-id', 'label': FAKES[0]}
    )
    assert run('account get-permissions', '') == 0
    wire.confirm.assert_not_called()
    assert wire.credentials.call_count == 3
    assert wire.http.request.call_count == 1
    call = wire.http.request.call_args
    assert call.args == ('GET', '/api/v5/account/config')
    assert not call.kwargs['body']
    assert 'OK-ACCESS-SIGN' in call.kwargs['headers']
    captured = capsys.readouterr()
    assert not captured.err
    assert json.loads(captured.out) == {
        **success('get_permissions', 'okx'),
        'authenticated': True,
        'perm': 'unknown',
        'posMode': mode if mode != 'private-value' else 'unknown',
        'supported': mode in ('net_mode', 'long_short_mode'),
    }


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('read_only', 'read_only'),
        ('read_only,trade', 'read_only,trade'),
        ('read_only, trade,withdraw', 'read_only,trade,withdraw'),
        ('trade,trade', 'trade'),
        (None, 'unknown'),
        ('', 'unknown'),
        (['trade'], 'unknown'),
        ('read_only,,trade', 'unknown'),
        ('trade,' + FAKES[0], 'unknown'),
    ],
)
def test_account_permissions(
    wire: Mock, capsys: pytest.CaptureFixture[str], raw: object, expected: str
) -> None:
    wire.http.getresponse.return_value = reply(
        {'posMode': 'net_mode', 'perm': raw, 'uid': 'private-id', 'label': FAKES[1]}
    )
    assert run('account get-permissions', '') == 0
    wire.confirm.assert_not_called()
    assert wire.http.request.call_count == 1
    assert wire.http.request.call_args.args == ('GET', okx.CONFIG)
    captured = capsys.readouterr()
    assert not captured.err
    assert json.loads(captured.out) == {
        **success('get_permissions', 'okx'),
        'authenticated': True,
        'perm': expected,
        'posMode': 'net_mode',
        'supported': True,
    }


@pytest.mark.parametrize(
    'extra', [LONG, '--submit', '--check', '--quantity 1', 'account get-permissions']
)
def test_account_conflict(wire: Mock, extra: str) -> None:
    with pytest.raises(SystemExit) as error:
        run('account get-permissions', extra)
    assert error.value.code == 2
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_account_error_is_sanitized(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    wire.http.getresponse.return_value = reply({'uid': FAKES[1]}, code='50113')
    assert run('account get-permissions', '') == 1
    captured = capsys.readouterr()
    assert not captured.err
    assert json.loads(captured.out)['error']['message'] == 'OKX code=50113'
    assert FAKES[1] not in captured.out
    assert wire.http.request.call_count == 1


def test_account_http_failure(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    wire.http.getresponse.return_value = Mock(status=401, reason=FAKES[1])
    assert run('account get-permissions', '') == 1
    assert json.loads(capsys.readouterr().out)['error']['message'] == 'HTTP 401'
    assert wire.http.request.call_count == 1


@pytest.mark.parametrize('flags', ['--check --submit', '--submit extra', '--sub'])
def test_invalid_flags_never_submit(wire: Mock, flags: str) -> None:
    with pytest.raises(SystemExit) as error:
        run(LONG, flags)
    assert error.value.code == 2
    wire.confirm.assert_not_called()
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize('bad', ['', 'secret\r\nheader', 'non-ascii密码'])
def test_invalid_credentials(wire: Mock, bad: str, capsys: pytest.CaptureFixture[str]) -> None:
    wire.credentials.side_effect = [FAKES[0], bad, FAKES[2]]
    assert run('account get-permissions', '') == 1
    wire.connect.assert_not_called()
    assert json.loads(capsys.readouterr().out)['error']['message'] == '凭据为空或含不支持的字符'


@pytest.mark.parametrize(('status', 'expected'), [(200, 'rejected'), (503, 'unknown')])
def test_raw_trade_response(
    wire: Mock, capsys: pytest.CaptureFixture[str], status: int, expected: str
) -> None:
    payload = {
        'code': '1',
        'msg': 'Order failed',
        'inTime': '12345',
        'outTime': '23456',
        'data': [
            {
                'clOrdId': CLIENT_ID,
                'sCode': '54079',
                'sMsg': '模拟消息 / reason A',
                'subCode': '987',
                'extra': {'nested': [True, None, 'keep']},
            }
        ],
    }
    response = Mock(status=status)
    response.read.return_value = json.dumps(payload).encode()
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, response]
    assert run() == (4 if status == 200 else 6)
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result['status'] == expected
    assert result['rawResponse'] == payload
    assert 'reason' not in result
    assert wire.http.request.call_count == 3


def test_filter_reflected_credentials(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    response = Mock(status=200)

    def echo() -> bytes:
        headers = wire.http.request.call_args.kwargs['headers']
        return json.dumps(
            {
                'code': '1',
                'msg': f'error: {FAKES[0]} {headers["OK-ACCESS-SIGN"]}',
                'data': [
                    {
                        'sCode': '51234',
                        'sMsg': 'reflected ' + FAKES[2],
                        'details': [
                            {
                                FAKES[1]: FAKES[0],
                                'OK-ACCESS-KEY': 'unexpected',
                                'OKX_SECRET_KEY': 'unexpected',
                                'OKX_PASSPHRASE': 'unexpected',
                                'secretKey': 'unexpected',
                            }
                        ],
                    }
                ],
                'headers': headers,
            }
        ).encode()

    response.read.side_effect = echo
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, response]
    assert run() == 4
    captured = capsys.readouterr()
    text = captured.out + captured.err
    signature = wire.http.request.call_args.kwargs['headers']['OK-ACCESS-SIGN']
    assert all(secret not in text for secret in (*FAKES, signature, 'unexpected', 'OK-ACCESS-'))
    assert 'reflected [REDACTED]' in text


@pytest.mark.parametrize('broken', [b'not JSON', b'{"code":"1","msg":NaN}', b'{}'])
def test_no_fabricated_receipt(
    wire: Mock, capsys: pytest.CaptureFixture[str], broken: bytes
) -> None:
    response = Mock(status=200)
    response.read.return_value = broken
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, response]
    assert run() == 6
    captured = capsys.readouterr()
    assert 'rawResponse' not in captured.out
    assert 'unknown' in captured.out
    assert wire.http.request.call_count == 3
