"""All credential paths and secrets belong to conftest's temporary checkout."""

import base64
import getpass
import hmac
import json
import os
import stat
import sys
import warnings
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from votli import ALL_VENUES, PRODUCTS
from votli.auth import profiles
from votli.cli.credentials import LOGIN_VENUES
from votli.exchanges.okx import client as okx

from tests.helpers import CLIENT_ID, FAKES, LONG, PRODUCT, reply, run, success


if TYPE_CHECKING:
    from pathlib import Path

SPECIAL = ('fake#key!=+', r"fake$secret'\\==", 'fake#pass$' + '{LITERAL}="!~')


def test_login_and_check_account(
    checkout: Path, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.credentials.side_effect = SPECIAL
    assert run('--venue okx login', '') == 0
    output = capsys.readouterr()
    assert '明文' in output.err
    assert all(v not in output.out + output.err for v in SPECIAL)
    wire.connect.assert_not_called()
    path = checkout.parent / '.votli/config.toml'
    info = path.stat()
    assert stat.S_IMODE(info.st_mode) == 0o600
    assert info.st_nlink == 1
    assert info.st_uid == os.geteuid()
    assert profiles.selected('okx') == SPECIAL
    assert not (checkout / '.env').exists()
    assert list(checkout.glob('.env.*')) == []
    wire.http.getresponse.return_value = wire.config
    assert run('account get-permissions', '') == 0
    assert wire.credentials.call_count == 3
    assert wire.http.request.call_count == 1
    call = wire.http.request.call_args
    assert call.args == ('GET', okx.CONFIG)
    headers = call.kwargs['headers']
    assert headers['OK-ACCESS-KEY'] == SPECIAL[0]
    assert headers['OK-ACCESS-PASSPHRASE'] == SPECIAL[2]
    message = (headers['OK-ACCESS-TIMESTAMP'] + 'GET' + okx.CONFIG).encode()
    assert (
        headers['OK-ACCESS-SIGN']
        == base64.b64encode(hmac.digest(SPECIAL[1].encode(), message, 'sha256')).decode()
    )
    output = capsys.readouterr()
    assert not output.err
    assert json.loads(output.out) == {
        **success('get_permissions', 'okx'),
        'authenticated': True,
        'perm': 'unknown',
        'posMode': 'long_short_mode',
        'supported': True,
    }
    assert wire.http.request.call_count == 1
    assert path.stat().st_ino == info.st_ino
    assert path.stat().st_mtime_ns == info.st_mtime_ns


def test_help_and_argument_redaction(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as err:
        run('login', '--help')
    assert err.value.code == 0
    assert 'vt login' in capsys.readouterr().out
    for extra in (
        '--submit',
        'account get-permissions',
        '--key ' + FAKES[0],
        FAKES[1],
        '--secret=' + FAKES[2],
    ):
        with pytest.raises(SystemExit) as err:
            run('login', extra)
        assert err.value.code == 2
        output = capsys.readouterr()
        assert all(v not in output.out + output.err for v in FAKES)
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    'action',
    [
        'account get-positions --symbol ANTUSDT',
        'trade get-open-orders --symbol ANTUSDT',
        'trade get-fills --symbol ANTUSDT',
        'trade get-order --symbol ANTUSDT --order-id 1',
        'account get-balance',
    ],
)
def test_queries_reuse_credentials(action: str, wire: Mock) -> None:
    assert run('--venue okx login', '') == 0
    wire.http.getresponse.return_value = reply(code='50113')
    assert run(action, '') == 1
    assert wire.credentials.call_count == 3
    assert wire.http.request.call_args.args[0] == 'GET'
    assert wire.http.request.call_args.kwargs['headers']['OK-ACCESS-KEY'] == FAKES[0]


def test_submit_reuses_config_without_confirmation(
    wire: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run('--venue okx login', '') == 0
    load = Mock(wraps=profiles.selected)
    monkeypatch.setattr(profiles, 'selected', load)
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply({'clOrdId': CLIENT_ID, 'ordId': '123', 'sCode': '0'}),
    ]
    assert run() == 0
    load.assert_called_once_with('okx')
    wire.confirm.assert_not_called()
    assert wire.credentials.call_count == 3
    assert wire.http.request.call_args.args == ('POST', okx.ORDER)


@pytest.mark.parametrize(
    ('command', 'mode'), [(LONG, ''), (LONG, '--check'), ('market get-ticker --symbol ANTUSDT', '')]
)
def test_public_never_touches_config(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, command: str, mode: str
) -> None:
    monkeypatch.setattr(profiles, 'selected', Mock(side_effect=AssertionError))
    wire.http.getresponse.return_value = reply(PRODUCT | {'last': '100'})
    assert run(command, mode) == 0
    wire.credentials.assert_not_called()


@pytest.mark.parametrize('venue', ['okx', 'binance'])
def test_unsaved_input_requires_an_explicit_prompt(
    venue: str, wire: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    with pytest.raises(ValueError, match='login'):
        profiles.credential(venue)
    wire.credentials.assert_not_called()
    assert profiles.credential(venue, label='test') == FAKES[: len(profiles.FIELDS[venue])]
    assert profiles.selected(venue) is None
    assert [call.args[0] for call in wire.credentials.call_args_list] == [
        f'test {venue.upper()}_{name.upper()}: ' for name in profiles.FIELDS[venue]
    ]
    wire.connect.assert_not_called()


def test_no_parent_search(checkout: Path, wire: Mock) -> None:
    (checkout.parent / '.env').write_text('bad-parent')
    wire.http.getresponse.return_value = wire.config
    assert run('account get-permissions', '') == 0
    assert wire.credentials.call_count == 3


def test_non_tty(checkout: Path, wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run('--venue okx login', '') == 1
    wire.credentials.assert_not_called()
    assert not (checkout / '.env').exists()


def test_redirected_private_commands_use_saved_credentials(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profiles.save('okx', lambda: FAKES)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    wire.http.getresponse.side_effect = [
        wire.config,
        reply(PRODUCT),
        wire.config,
        reply({'clOrdId': CLIENT_ID, 'ordId': '123', 'sCode': '0'}),
    ]
    assert run('account get-permissions', '') == 0
    assert json.loads(capsys.readouterr().out)['authenticated']
    assert run() == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result['status'] == 'accepted'
    assert result['events'] == [json.loads(output.err)]
    assert all(value not in output.out + output.err for value in FAKES)
    assert [c.args[0] for c in wire.http.request.call_args_list] == ['GET', 'GET', 'GET', 'POST']
    headers = wire.http.request.call_args.kwargs['headers']
    assert headers['OK-ACCESS-KEY'] == FAKES[0]
    assert headers['OK-ACCESS-SIGN']
    wire.credentials.assert_not_called()
    wire.confirm.assert_not_called()


@pytest.mark.parametrize('flags', ['--submit --check', '--submit --precheck', '--check --precheck'])
def test_redirected_invalid_flags_do_not_load_credentials(
    flags: str, wire: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr(profiles, 'selected', Mock(side_effect=AssertionError))
    with pytest.raises(SystemExit) as error:
        run(LONG, flags)
    assert error.value.code == 2
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_redirected_submit_cannot_switch_profiles(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    selected = Mock(side_effect=[FAKES, ('new-key', *FAKES[1:])])
    monkeypatch.setattr(profiles, 'selected', selected)
    assert run() == 1
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'not_sent'
    assert selected.call_count == 2
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize('redirected', ['stdin', 'stdout', 'stderr'])
def test_redirected_streams_never_prompt_or_manage_profiles(
    redirected: str, monkeypatch: pytest.MonkeyPatch, wire: Mock
) -> None:
    from votli import cli
    from votli.auth.terminal import hidden_input

    for name in ('stdin', 'stdout', 'stderr'):
        monkeypatch.setattr(getattr(sys, name), 'isatty', lambda key=name: key != redirected)
    with pytest.raises(ValueError, match='login'):
        profiles.credential('okx', label='test')
    with pytest.raises(ValueError, match='交互终端'):
        hidden_input('external signature', ('signature',))
    profiles.save('okx', lambda: FAKES)
    for action in ('login', 'logout'):
        monkeypatch.setattr(sys, 'argv', ['vt', '--venue', 'okx', action])
        assert cli.main() == 1
    assert profiles.credential('okx') == FAKES
    wire.confirm.assert_not_called()
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_no_echo_fallback(checkout: Path, wire: Mock) -> None:
    def fallback(prompt: str) -> None:
        warnings.warn(prompt, getpass.GetPassWarning, stacklevel=2)
        pytest.fail('plain-text input reached')

    wire.credentials.side_effect = fallback
    assert run('--venue okx login', '') == 1
    assert not (checkout / '.env').exists()


@pytest.mark.parametrize('failure', [EOFError(), KeyboardInterrupt(), OSError('sensitive')])
def test_interrupted_inputs(
    checkout: Path, wire: Mock, failure: BaseException, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.credentials.side_effect = [FAKES[0], failure]
    assert run('--venue okx login', '') == (1 if isinstance(failure, OSError) else 130)
    assert not list(checkout.glob('.env*'))
    output = capsys.readouterr()
    assert 'sensitive' not in output.err
    assert FAKES[0] not in output.out + output.err


def test_destination_created_during_input(checkout: Path) -> None:
    path = checkout.parent / '.votli/config.toml'

    def concurrent_create() -> tuple[str, ...]:
        path.write_bytes(b'leave-this-alone')
        path.chmod(0o600)
        return FAKES

    with pytest.raises(ValueError, match='未覆盖'):
        profiles.save('okx', concurrent_create)
    assert path.read_bytes() == b'leave-this-alone'
    assert not list((checkout.parent / '.votli').glob('.config-*'))


def test_permissions_changed_during_input(checkout: Path) -> None:
    def relax_permissions() -> tuple[str, ...]:
        (checkout.parent / '.votli').chmod(0o777)
        return FAKES

    with pytest.raises(ValueError, match='权限'):
        profiles.save('okx', relax_permissions)
    assert not list((checkout.parent / '.votli').glob('*'))


def test_private_from_creation_and_failed_write(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupt(fd: int) -> None:
        assert stat.S_IMODE(os.fstat(fd).st_mode) == 0o600
        assert not (checkout.parent / '.votli/config.toml').exists()
        raise OSError(FAKES[1])

    monkeypatch.setattr(os, 'fsync', interrupt)
    assert run('--venue okx login', '') == 1
    assert not list((checkout.parent / '.votli').glob('*'))
    output = capsys.readouterr()
    assert all(v not in output.out + output.err for v in FAKES)


def test_global_lifecycle(
    checkout: Path, wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = checkout.parent / '.votli/config.toml'
    assert run('status', '') == 0
    assert not path.exists()
    wire.credentials.side_effect = (*SPECIAL, 'bin-key', 'bin-secret', *FAKES)
    assert run('--venue okx login', '') == 0
    assert profiles.selected('okx') == SPECIAL
    assert run('--venue binance login', '') == 0
    monkeypatch.chdir(checkout.parent)
    assert run('--venue okx login', '') == 0
    assert profiles.selected('okx') == FAKES
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert run('status', '') == 0
    assert run('--venue okx logout', '') == 0
    assert profiles.selected('okx') is None
    assert profiles.selected('binance') == ('bin-key', 'bin-secret')
    assert run('--venue binance logout', '') == 0
    assert run('--venue okx logout', '') == 0
    assert not path.exists()
    wire.connect.assert_not_called()
    out = capsys.readouterr()
    assert all(v not in out.out + out.err for v in (*FAKES, *SPECIAL, 'bin-secret'))


@pytest.mark.parametrize('venue', ['okx', 'binance'])
def test_login_only_uses_global_config(venue: str, checkout: Path, wire: Mock) -> None:
    local = checkout / ('.env' if venue == 'okx' else '.env.binance')
    local.write_text('ignored')
    prefix = f'--venue {venue} '
    with pytest.raises(SystemExit) as result:
        run(prefix + 'login --migrate', '')
    assert result.value.code == 2
    wire.credentials.assert_not_called()
    assert profiles.selected(venue) is None
    assert run(prefix + 'login', '') == 0
    assert profiles.selected(venue) == (FAKES if venue == 'okx' else FAKES[:2])
    assert local.read_text() == 'ignored'
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    'kind', ['dirlink', 'symlink', 'hardlink', 'wide', 'malformed', 'duplicate']
)
def test_global_fail_closed(
    kind: str, checkout: Path, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    root = checkout.parent / '.votli'
    path = root / 'config.toml'
    if kind == 'dirlink':
        root.symlink_to(checkout)
    else:
        root.mkdir(mode=0o700)
    path.write_text('[okx]\napi_key="SENSITIVE"\n')
    path.chmod(0o600)
    if kind == 'wide':
        path.chmod(0o644)
    if kind == 'symlink':
        path.rename(root / 'old')
        path.symlink_to('old')
    if kind == 'hardlink':
        (root / 'other').hardlink_to(path)
    if kind == 'duplicate':
        path.write_text(path.read_text() * 2)
    before = path.read_bytes()
    for action in ('--venue okx login', '--venue okx logout', 'status', 'account get-permissions'):
        assert run(action, '') == 1
    assert path.read_bytes() == before
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()
    out = capsys.readouterr()
    assert 'SENSITIVE' not in out.out + out.err


def test_interactive_venue(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    wire.confirm.side_effect = ['2', 'OKX', 'binance']
    wire.credentials.side_effect = ('test-key', 'test-secret', *SPECIAL)
    assert run('login', '') == 0
    captured = capsys.readouterr()
    assert 'OKX' in captured.err
    assert 'Binance' in captured.err
    assert json.loads(captured.out)['venue'] == 'binance'
    assert run('login', '') == 0
    assert run('logout', '') == 0
    capsys.readouterr()
    assert run('status', '') == 0
    assert json.loads(capsys.readouterr().out) == {
        **success('status', None),
        'verified': False,
        'venues': {
            name: 'configured' if name == 'okx' else 'not_configured' for name in profiles.FIELDS
        },
    }
    assert run('--venue=okx status', '') == 0
    assert json.loads(capsys.readouterr().out) == {
        **success('status', 'okx', 'configured'),
        'verified': False,
    }
    assert wire.confirm.call_count == 3
    wire.connect.assert_not_called()


@pytest.mark.parametrize('action', ['login', 'logout'])
def test_cancel_choice(
    action: str, wire: Mock, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run('--venue okx login', '') == 0
    path = checkout.parent / '.votli/config.toml'
    before = path.read_bytes()
    wire.confirm.side_effect = ['', EOFError, KeyboardInterrupt, 'SENSITIVE']
    for expected in (1, 130, 130):
        assert run(action, '') == expected
    with pytest.raises(SystemExit) as error:
        run(action, '')
    assert error.value.code == 2
    assert path.read_bytes() == before
    assert wire.credentials.call_count == 3
    assert 'SENSITIVE' not in capsys.readouterr().err
    wire.connect.assert_not_called()


def test_all_venues_choose_and_remove_independently(
    wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    assert set(LOGIN_VENUES) == profiles.FIELDS.keys()
    assert set(LOGIN_VENUES) <= set(ALL_VENUES)
    assert {a.network().account for group in PRODUCTS.values() for a in group.values()} - {
        None
    } == set(LOGIN_VENUES)
    configured = {}
    for index, venue in enumerate(LOGIN_VENUES, 1):
        expected = ('fake-' + venue, 'fake-secret-' + venue, 'fake-pass-' + venue, '2')[
            : len(profiles.FIELDS[venue])
        ]
        wire.confirm.side_effect = [str(index)]
        wire.credentials.side_effect = expected
        assert run('login', '') == 0
        output = capsys.readouterr()
        assert json.loads(output.out)['venue'] == venue
        assert not any(value in output.out + output.err for value in expected[:3])
        configured[venue] = expected
        assert {name: profiles.selected(name) for name in profiles.configured()} == configured
    for venue in LOGIN_VENUES:
        assert run(f'--venue {venue} logout', '') == 0
        configured.pop(venue)
        assert {name: profiles.selected(name) for name in profiles.configured()} == configured
    wire.connect.assert_not_called()


@pytest.mark.parametrize('action', ['login', 'logout', 'status'])
def test_without_local_account(
    action: str, monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr('votli.cli.credentials.LOGIN_VENUES', ('binance',))
    opened = Mock(side_effect=AssertionError('No local account'))
    monkeypatch.setattr(profiles, 'directory', opened)
    assert run(f'--venue okx {action}', '') == 3
    assert json.loads(capsys.readouterr().out)['error']['capability'] == 'credentials'
    wire.credentials.assert_not_called()
    opened.assert_not_called()
