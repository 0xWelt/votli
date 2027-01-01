"""Exchange selection, private file isolation, and native Binance read operations."""

import hmac
import json
import stat
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli.auth import profiles

from tests.fixtures.binance import product, quote
from tests.helpers import FAKES, LONG, PERPETUAL_ADAPTERS, run, success


if TYPE_CHECKING:
    from pathlib import Path
    from unittest.mock import Mock

from tests.fixtures.binance import Exchange


BIN = '--venue binance '


def test_default_and_explicit_okx(capsys: pytest.CaptureFixture[str], wire: Mock) -> None:
    for cmd in (LONG, '--venue okx ' + LONG, '--venue=okx ' + LONG):
        assert run(cmd, '') == 0
        assert json.loads(capsys.readouterr().out)['order']['instId'] == 'ANTHROPIC-USDT-SWAP'
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'cmd',
    [
        '--venue',
        '--venue unsupported market get-ticker --symbol BTCUSDT',
        '--venue= account get-permissions',
        'market get-ticker --symbol BTCUSDT --venue binance',
        '--venue okx --venue=binance account get-balance',
        BIN + 'login --key=' + FAKES[0],
        BIN + 'account get-permissions --submit',
        BIN + 'market get-ticker --symbol BTC-USDT-SWAP',
        BIN + 'market get-ticker --symbol ANTHROPICUSDT',
        BIN + 'market get-ticker --symbol XANTUSDT',
        BIN + 'market get-ticker --symbol btcusdt',
        'market get-ticker --symbol BTCUSDT',
    ],
)
def test_no_fallback(cmd: str, wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as e:
        run(cmd, '')
    assert e.value.code == 2
    assert FAKES[0] not in capsys.readouterr().err
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_config_sections_independent(
    wire: Mock, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.credentials.side_effect = (*FAKES, 'bin-key', 'bin-secret')
    assert run('--venue okx login', '') == 0
    old = profiles.selected('okx')
    assert run(BIN + 'login', '') == 0
    assert profiles.selected('binance') == ('bin-key', 'bin-secret')
    assert stat.S_IMODE((checkout.parent / '.votli/config.toml').stat().st_mode) == 0o600
    assert profiles.selected('okx') == old
    assert wire.credentials.call_count == 5
    wire.connect.assert_not_called()
    output = capsys.readouterr()
    assert 'bin-secret' not in output.out + output.err


def test_public_ticker(exchange: Exchange, wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    p = product('ANTUSDT', underlyingType='EQUITY', contractType='TRADIFI_PERPETUAL')
    exchange.respond(
        {'symbols': [p]},
        quote('ANTUSDT', price='150.456'),
        quote('ANTUSDT', bidPrice='150', askPrice='151'),
    )
    assert run(BIN + 'market get-ticker --symbol ANTUSDT', '') == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['venue'] == 'binance'
    assert payload['instId'] == 'ANTUSDT'
    assert payload['data'][0]['last'] == '150.456'
    assert exchange.keys == [None] * 3
    assert all(
        url.startswith('https://fapi.binance.com/fapi/') and 'signature' not in url
        for url in exchange.urls
    )
    assert exchange.calls[1][2] == {'symbol': 'ANTUSDT'}
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'overrides',
    [
        {'status': 'SETTLING'},
        {'underlyingType': 'UNKNOWN'},
        {'marginAsset': 'USDC'},
        {'baseAsset': 'ETH'},
        {'contractType': 'CURRENT_QUARTER'},
        {'deliveryDate': 1610000000000},
        {'onboardDate': 4133404800000},
    ],
)
def test_wrong_market(exchange: Exchange, overrides: dict[str, object]) -> None:
    exchange.respond({'symbols': [product('BTCUSDT', **overrides)]})
    assert run(BIN + 'market get-ticker --symbol BTCUSDT', '') == 3
    assert len(exchange.calls) == 1


@pytest.mark.parametrize(
    'result',
    [
        b'{"price":"5","price":"1","symbol":"BTCUSDT"}',
        b'{"error":NaN}',
        OSError('sensitive'),
        {'symbol': 'ETHUSDT'},
        {'time': 1610000000000, 'price': '1', 'symbol': 'BTCUSDT'},
    ],
)
def test_malformed_no_retry(
    exchange: Exchange, result: object, capsys: pytest.CaptureFixture[str]
) -> None:
    exchange.respond({'symbols': [product()]}, result)
    assert run(BIN + 'market get-ticker --symbol BTCUSDT', '') == 1
    assert len(exchange.calls) == 2
    assert 'sensitive' not in capsys.readouterr().err


def test_key_permissions(
    exchange: Exchange, wire: Mock, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / '.env').write_text('should not open OKX file')
    assert run(BIN + 'login', '') == 0
    capsys.readouterr()
    exchange.respond(
        {'dualSidePosition': True, 'canTrade': False, 'uid': 'hidden'},
        {
            'enableReading': True,
            'enableFutures': True,
            'enableWithdrawals': False,
            'other': 'hidden',
        },
    )
    assert run(BIN + 'account get-permissions', '') == 0
    output = capsys.readouterr()
    assert not output.err
    assert json.loads(output.out) == {
        **success('get_permissions', 'binance'),
        'authenticated': True,
        'posMode': 'long_short_mode',
        'supported': True,
        'perm': 'read_only,trade',
        'canTrade': False,
    }
    assert exchange.keys == [FAKES[0]] * 2
    assert wire.credentials.call_count == 2
    assert [urlsplit(url).hostname for url in exchange.urls] == [
        'fapi.binance.com',
        'api.binance.com',
    ]
    for url in exchange.urls:
        query, signature = urlsplit(url).query.split('&signature=')
        assert hmac.digest(FAKES[1].encode(), query.encode(), 'sha256').hex() == signature
    wire.connect.assert_not_called()


@pytest.mark.parametrize('status', [200, 401, 503])
def test_permission_unknown(
    exchange: Exchange, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    exchange.respond({'dualSidePosition': False})
    exchange.respond({'enableFutures': 'true', 'msg': 'private'}, status=status)
    assert run(BIN + 'account get-permissions', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['perm'] == 'unknown'
    assert data['posMode'] == 'net_mode'
    assert data['supported']
    assert data['canTrade'] is None


def test_no_unsupported_fallback(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            BIN
            + 'trade place-order --side buy --order-type limit --symbol BTCUSDT --position-side long --margin-mode cross --unit base --quantity 1 --price 100 --tp 110 --sl 95'
        )
        == 3
    )
    data = json.loads(capsys.readouterr().out)
    assert not data['supported']
    assert '不支持' in data['warning']
    assert data['status'] == 'not_sent'
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    'data', [{'uid': 'secret'}, {'dualSidePosition': 'false'}, {'code': -1000}]
)
def test_invalid_config(
    data: object, exchange: Exchange, capsys: pytest.CaptureFixture[str]
) -> None:
    exchange.respond(data)
    assert run(BIN + 'account get-permissions', '') == 1
    assert len(exchange.calls) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)['error']['code'] == 'failed'
    assert 'secret' not in output.err + output.out


@pytest.mark.parametrize('status', [302, 403, 429, 503])
def test_no_redirect_retry_or_error_echo(
    exchange: Exchange, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    exchange.respond({'msg': 'private', 'code': -1000}, status=status)
    assert run(BIN + 'account get-permissions', '') == 1
    assert len(exchange.calls) == 1
    output = capsys.readouterr()
    assert 'private' not in output.err
    assert all(v not in output.err for v in FAKES)


@pytest.mark.parametrize(
    'command',
    [
        BIN + 'market get-ticker --symbol BTCUSDT --api-key=' + FAKES[0],
        BIN + 'account get-balance --secret ' + FAKES[0],
        BIN + 'trade cancel-order --symbol BTCUSDT --order-ids 1 --submit=' + FAKES[0],
        BIN + 'trade get-open-orders --symbol BTCUSDT --limit ' + FAKES[0],
        BIN
        + 'trade place-order --side sell --symbol BTCUSDT --position-side '
        + FAKES[0]
        + ' --margin-mode cross --unit base --quantity 1 --order-type market',
        '--venue okx market get-ticker --symbol ANTUSDT --secret-key=' + FAKES[0],
        'account get-balance --' + FAKES[0] + ' --' + FAKES[0],
        '--venue=' + FAKES[0] + ' account get-balance',
    ],
)
def test_invalid_arguments_never_echo(
    command: str, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        run(command, '')
    assert error.value.code == 2
    output = capsys.readouterr()
    assert FAKES[0] not in output.err + output.out
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize('unit', ['', '--unit contract', '--unit quote', '--unit base --unit base'])
@pytest.mark.parametrize(
    'command',
    [
        'trade place-order --side buy --symbol BTCUSDT --quantity 1 --order-type market --position-side short --margin-mode cross',
        'trade amend-order --symbol BTCUSDT --order-id 1 --quantity 1',
        'trade place-batch-orders --side sell --symbol BTCUSDT --order 90 1 --position-side short --margin-mode cross',
    ],
)
def test_units_before_io(command: str, unit: str, exchange: Exchange, wire: Mock) -> None:
    with pytest.raises(SystemExit) as exc:
        run(BIN + command + ' ' + unit)
    assert exc.value.code == 2
    assert not exchange.calls
    wire.credentials.assert_not_called()


def test_native_units(capsys: pytest.CaptureFixture[str]) -> None:
    for venue, symbol, flag, expected in [
        ('okx', 'BTC-USDT-SWAP', '', 'contract'),
        ('okx', 'BTC-USDT-SWAP', '--unit contract', 'contract'),
        ('binance', 'BTCUSDT', '--unit base', 'base'),
    ]:
        assert (
            run(
                f'--venue {venue} trade place-order --side buy --symbol {symbol} --position-side short --margin-mode cross --order-type market --quantity 1 {flag}',
                '',
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out)['quantityUnit'] == expected


@pytest.mark.parametrize('prefix', ['', '--venue binance '])
@pytest.mark.parametrize(
    'flag',
    [
        '--submit=false',
        '--submit=DO_NOT_ECHO',
        '--submit --check',
        '--submit --submit',
        '--price --submit',
        '--sub',
    ],
)
def test_invalid_write_switches(
    prefix: str, flag: str, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    symbol = 'BTCUSDT --unit base' if prefix else 'BTC-USDT-SWAP'
    with pytest.raises(SystemExit) as exc:
        run(
            prefix
            + f'trade place-order --side buy --symbol {symbol} --position-side short --margin-mode cross --quantity 1 --order-type market '
            + flag,
            '',
        )
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert 'DO_NOT_ECHO' not in output.err + output.out
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize('venue', list(PERPETUAL_ADAPTERS))
def test_help_for_all_operations(venue: str, capsys: pytest.CaptureFixture[str]) -> None:
    from votli.products.derivatives.base import OPERATIONS

    for module, group in OPERATIONS.items():
        for action in group:
            command = action.replace('_', '-')
            with pytest.raises(SystemExit) as exc:
                run(f'--venue {venue} {module} {command} --help', '')
            assert exc.value.code == 0
            output = capsys.readouterr().out
            assert command in output
            caps = PERPETUAL_ADAPTERS[venue].capabilities
            supported = caps.supports(group[action])
            assert ('不支持此操作' in output) == (not supported)
            if not supported:
                assert '--submit' not in output
            elif action == 'place_order':
                assert ('--tp ' in output) == caps.attached_protection
                assert ('--tp-pct ' in output) == caps.dynamic_protection
                assert ('--tp-quantities ' in output) == caps.split_take_profit
            elif action == 'place_batch_orders':
                assert ('TP SL' in output) == caps.batch_protection
            elif action == 'place_algo_order':
                assert ('OCO' in output) == caps.oco
            elif action == 'amend_algo_order':
                assert ('OCO' in output) == caps.amend_oco
            elif action == 'get_algo_order':
                assert ('--algo-client-id' in output) == caps.algo_client_lookup
            elif action == 'amend_order':
                assert ('异步重建' in output) == caps.amend_replaces_order


@pytest.mark.parametrize(
    'command',
    [
        'configure',
        '--venue binance configure',
        BIN
        + 'trade place-order --symbol BTCUSDT --side sell --position-side short --margin-mode cross --unit base --quantity 1 --order-type market --no-protection',
    ],
)
def test_removed_commands_fail_before_io(command: str, wire: Mock) -> None:
    with pytest.raises(SystemExit) as result:
        run(command, '')
    assert result.value.code == 2
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()
