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

from votli import envfile
from votli.cex.okx import client as okx

from tests.helpers import CLIENT_ID, FAKES, LONG, PRODUCT, reply, run, success


if TYPE_CHECKING:
    from pathlib import Path

SPECIAL = ('fake#key!=+', r"fake$secret'\\==", 'fake#pass$' + '{LITERAL}="!~')


def test_configure_and_check_account(
    checkout: Path, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.credentials.side_effect = SPECIAL
    assert run('configure', '') == 0
    output = capsys.readouterr()
    assert '明文' in output.err
    assert all(v not in output.out + output.err for v in SPECIAL)
    wire.connect.assert_not_called()
    path = checkout.parent / '.votli/config.toml'
    info = path.stat()
    assert stat.S_IMODE(info.st_mode) == 0o600
    assert info.st_nlink == 1
    assert info.st_uid == os.geteuid()
    assert envfile.load() == okx.Auth(*SPECIAL)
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
    assert run('configure', '') == 1
    assert wire.credentials.call_count == 3
    assert wire.http.request.call_count == 1
    assert path.stat().st_ino == info.st_ino
    assert path.stat().st_mtime_ns == info.st_mtime_ns


def test_help_and_argument_redaction(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as err:
        run('configure', '--help')
    assert err.value.code == 0
    assert 'vt configure' in capsys.readouterr().out
    for extra in (
        '--submit',
        'account get-permissions',
        '--key ' + FAKES[0],
        FAKES[1],
        '--secret=' + FAKES[2],
    ):
        with pytest.raises(SystemExit) as err:
            run('configure', extra)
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
    assert run('configure', '') == 0
    wire.http.getresponse.return_value = reply(code='50113')
    assert run(action, '') == 1
    assert wire.credentials.call_count == 3
    assert wire.http.request.call_args.args[0] == 'GET'
    assert wire.http.request.call_args.kwargs['headers']['OK-ACCESS-KEY'] == FAKES[0]


def test_submit_reuses_config_without_confirmation(
    wire: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run('configure', '') == 0
    load = Mock(wraps=envfile.load)
    monkeypatch.setattr(envfile, 'load', load)
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply({'clOrdId': CLIENT_ID, 'ordId': '123', 'sCode': '0'}),
    ]
    assert run() == 0
    load.assert_called_once_with()
    wire.confirm.assert_not_called()
    assert wire.credentials.call_count == 3
    assert wire.http.request.call_args.args == ('POST', okx.ORDER)


@pytest.mark.parametrize(
    ('command', 'mode'), [(LONG, ''), (LONG, '--check'), ('market get-ticker --symbol ANTUSDT', '')]
)
def test_public_never_touches_config(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, command: str, mode: str
) -> None:
    monkeypatch.setattr(envfile, 'load', Mock(side_effect=AssertionError))
    wire.http.getresponse.return_value = reply(PRODUCT | {'last': '100'})
    assert run(command, mode) == 0
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'kind', ['empty', 'partial', 'unknown', 'duplicate', 'control', 'invalid', 'oversize']
)
def test_reject_bad_file(
    checkout: Path, wire: Mock, kind: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = checkout / '.env'
    payload = b'OKX_API_KEY=fake-key\nOKX_SECRET_KEY=fake-secret\nOKX_PASSPHRASE=fake-pass\n'
    samples = {
        'empty': b'',
        'partial': b'OKX_API_KEY=fake-key\n',
        'unknown': payload + b'EXTRA=fake-extra\n',
        'duplicate': payload + b'OKX_SECRET_KEY=fake-second\n',
        'control': payload.replace(b'fake-key', b'fake-key\r'),
        'invalid': payload + b'\xff',
        'oversize': b'x' * (envfile.LIMIT + 1),
    }
    path.write_bytes(samples[kind])
    path.chmod(0o600)
    assert run('--venue okx login --migrate', '') == 1
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()
    output = capsys.readouterr()
    assert 'fake-' not in output.out + output.err


@pytest.mark.parametrize(
    'kind',
    [
        'wide',
        'hardlink',
        'symlink',
        'dangling',
        'fifo',
        'directory',
        'unsafe-root',
        'unsafe-manifest',
    ],
)
def test_unsafe_paths(checkout: Path, wire: Mock, kind: str) -> None:
    path = checkout / '.env'
    target = checkout / 'target'
    target.write_bytes(b'original')
    target.chmod(0o600)
    if kind == 'wide':
        path.write_bytes(b'bad')
        path.chmod(0o644)
    elif kind == 'hardlink':
        path.hardlink_to(target)
    elif kind in ('symlink', 'dangling'):
        path.symlink_to(target if kind == 'symlink' else checkout / 'missing')
    elif kind == 'fifo':
        os.mkfifo(path, 0o600)
    elif kind == 'directory':
        path.mkdir()
    elif kind == 'unsafe-root':
        checkout.chmod(0o777)
    else:
        (checkout / 'pyproject.toml').chmod(0o666)
    assert run('--venue okx login --migrate', '') == 1
    assert target.read_bytes() == b'original'
    assert not (checkout / 'missing').exists()
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


def test_unrelated_directory(checkout: Path, wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    other = checkout / 'unrelated'
    other.mkdir()
    (other / 'pyproject.toml').touch()
    monkeypatch.chdir(other)
    assert run('--venue okx login --migrate', '') == 1
    wire.credentials.assert_not_called()
    assert not (other / '.env').exists()
    assert not (checkout / '.env').exists()


def test_no_parent_search(checkout: Path, wire: Mock) -> None:
    (checkout.parent / '.env').write_text('bad-parent')
    wire.http.getresponse.return_value = wire.config
    assert run('account get-permissions', '') == 0
    assert wire.credentials.call_count == 3


def test_non_tty(checkout: Path, wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run('configure', '') == 1
    wire.credentials.assert_not_called()
    assert not (checkout / '.env').exists()


def test_saved_credentials_still_require_terminal(
    wire: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run('configure', '') == 0
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr(envfile, 'load', Mock(side_effect=AssertionError))
    assert run('account get-permissions', '') == 1
    assert run('account get-balance', '') == 1
    assert run() == 1
    wire.connect.assert_not_called()


def test_no_echo_fallback(checkout: Path, wire: Mock) -> None:
    def fallback(prompt: str) -> None:
        warnings.warn(prompt, getpass.GetPassWarning, stacklevel=2)
        pytest.fail('plain-text input reached')

    wire.credentials.side_effect = fallback
    assert run('configure', '') == 1
    assert not (checkout / '.env').exists()


@pytest.mark.parametrize('failure', [EOFError(), KeyboardInterrupt(), OSError('sensitive')])
def test_interrupted_inputs(
    checkout: Path, wire: Mock, failure: BaseException, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.credentials.side_effect = [FAKES[0], failure]
    assert run('configure', '') == (1 if isinstance(failure, OSError) else 130)
    assert not list(checkout.glob('.env*'))
    output = capsys.readouterr()
    assert 'sensitive' not in output.err
    assert FAKES[0] not in output.out + output.err


def test_destination_created_during_input(checkout: Path) -> None:
    path = checkout.parent / '.votli/config.toml'

    def concurrent_create() -> okx.Auth:
        path.write_bytes(b'leave-this-alone')
        path.chmod(0o600)
        return okx.Auth(*FAKES)

    with pytest.raises(ValueError, match='未覆盖'):
        envfile.create(concurrent_create)
    assert path.read_bytes() == b'leave-this-alone'
    assert not list((checkout.parent / '.votli').glob('.config-*'))


def test_permissions_changed_during_input(checkout: Path) -> None:
    def relax_permissions() -> okx.Auth:
        (checkout.parent / '.votli').chmod(0o777)
        return okx.Auth(*FAKES)

    with pytest.raises(ValueError, match='权限'):
        envfile.create(relax_permissions)
    assert not list((checkout.parent / '.votli').glob('*'))


def test_private_from_creation_and_failed_write(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupt(fd: int) -> None:
        assert stat.S_IMODE(os.fstat(fd).st_mode) == 0o600
        assert not (checkout.parent / '.votli/config.toml').exists()
        raise OSError(FAKES[1])

    monkeypatch.setattr(os, 'fsync', interrupt)
    assert run('configure', '') == 1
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
    assert envfile.load() == okx.Auth(*SPECIAL)
    assert run('--venue binance login', '') == 0
    monkeypatch.chdir(checkout.parent)
    assert run('--venue okx login', '') == 0
    assert envfile.load() == okx.Auth(*FAKES)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert run('status', '') == 0
    assert run('--venue okx logout', '') == 0
    assert envfile.load() is None
    assert envfile.load_binance() == envfile.BinanceAuth('bin-key', 'bin-secret')
    assert run('--venue binance logout', '') == 0
    assert run('--venue okx logout', '') == 0
    assert not path.exists()
    wire.connect.assert_not_called()
    out = capsys.readouterr()
    assert all(v not in out.out + out.err for v in (*FAKES, *SPECIAL, 'bin-secret'))


@pytest.mark.parametrize('venue', ['okx', 'binance'])
def test_migrate(venue: str, checkout: Path, wire: Mock) -> None:
    ok = venue == 'okx'
    file = checkout / ('.env' if ok else '.env.binance')
    keys = envfile.KEYS if ok else envfile.BINANCE_KEYS
    file.write_text(''.join(f'{k}={v}\n' for k, v in zip(keys, SPECIAL[: len(keys)], strict=True)))
    file.chmod(0o600)
    assert envfile.selected(venue) is None
    prefix = f'--venue {venue} '
    assert run(prefix + 'login --migrate', '') == 0
    assert envfile.selected(venue) == SPECIAL[: len(keys)]
    assert run(prefix + 'login --migrate', '') == 1
    assert run(prefix + 'logout', '') == 0
    assert envfile.selected(venue) is None
    assert file.exists()
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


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
        'venues': {'okx': 'configured', 'binance': 'not_configured'},
    }
    assert run('--venue=okx status', '') == 0
    assert json.loads(capsys.readouterr().out) == {
        **success('status', 'okx', 'configured'),
        'verified': False,
    }
    assert wire.confirm.call_count == 3
    wire.connect.assert_not_called()


@pytest.mark.parametrize('action', ['login', 'logout', 'login --migrate'])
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
