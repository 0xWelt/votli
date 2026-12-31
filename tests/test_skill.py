"""The installed tool must expose a self-contained skill outside the checkout."""

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from votli import __version__, cli

from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock


def test_skill_path(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    assert run('--skill-path', '') == 0
    path = Path(capsys.readouterr().out.strip())
    assert path.is_absolute()
    assert path.name == 'votli'
    skill = (path / 'SKILL.md').read_text()
    assert skill.startswith('---\nname: votli\ndescription:')
    assert '../' not in skill
    assert 'uv run' not in skill
    for line in skill.splitlines():
        if line.startswith('vt '):
            assert '--submit' not in line
            assert '--check' not in line
            if '--help' in line:
                with pytest.raises(SystemExit) as result:
                    run(line[3:], '')
                assert result.value.code == 0
            else:
                assert run(line[3:], '') == 0
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_missing_skill(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cli, '__file__', str(tmp_path / 'package' / 'cli.py'))
    assert run('--skill-path', '') == 1


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        run('--version', '')
    assert result.value.code == 0
    assert capsys.readouterr().out.strip() == f'Votli {__version__}'


@pytest.mark.parametrize(
    'extra', ['--submit', 'account get-permissions', 'market get-ticker --symbol BTCUSDT']
)
def test_skill_path_cannot_combine(extra: str) -> None:
    with pytest.raises(SystemExit) as result:
        run('--skill-path', extra)
    assert result.value.code == 2


@pytest.fixture
def global_skill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / 'home'
    home.mkdir(mode=0o700)
    monkeypatch.setenv('HOME', str(home))
    return home / '.agents/skills/votli/SKILL.md'


def test_global_install(global_skill: Path, wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    assert run('skill install', '') == 0
    assert '"installed"' in capsys.readouterr().out
    assert global_skill.read_bytes() == (cli.skill_path() / 'SKILL.md').read_bytes()
    assert global_skill.parent.readlink() == cli.skill_path()
    assert not Path('.agents').exists()
    old = global_skill.parent.lstat().st_ino
    assert run('skill install', '') == 0
    assert '"unchanged"' in capsys.readouterr().out
    assert global_skill.parent.lstat().st_ino == old
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_upgrade_file_link(global_skill: Path, tmp_path: Path) -> None:
    global_skill.parent.mkdir(parents=True)
    global_skill.symlink_to(tmp_path / 'missing' / 'SKILL.md')
    assert run('skill install', '') == 0
    assert global_skill.parent.readlink() == cli.skill_path()
    assert global_skill.samefile(cli.skill_path() / 'SKILL.md')
    assert not global_skill.is_symlink()
    assert run('skill uninstall', '') == 0
    assert not global_skill.parent.is_symlink()
    assert not global_skill.parent.exists()
    assert run('skill uninstall', '') == 0


def test_install_rolls_back_old_link(global_skill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    global_skill.parent.mkdir(parents=True)
    source = cli.skill_path() / 'SKILL.md'
    global_skill.symlink_to(source)

    def deny(*_args: object, **_kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr('os.symlink', deny)
    assert run('skill install', '') == 1
    assert global_skill.readlink() == source
    assert list(global_skill.parent.parent.iterdir()) == [global_skill.parent]


def test_legacy_uninstall_and_empty_upgrade(global_skill: Path) -> None:
    global_skill.parent.mkdir(parents=True)
    global_skill.symlink_to(cli.skill_path() / 'SKILL.md')
    assert run('skill uninstall', '') == 0
    assert not global_skill.is_symlink()
    assert (cli.skill_path() / 'SKILL.md').is_file()
    assert run('skill install', '') == 0
    assert global_skill.parent.is_symlink()


def test_mixed_directory_is_not_deleted(global_skill: Path) -> None:
    global_skill.parent.mkdir(parents=True)
    global_skill.symlink_to(cli.skill_path() / 'SKILL.md')
    other = global_skill.parent / 'notes'
    other.write_text('keep')
    assert run('skill install', '') == 1
    assert global_skill.is_symlink()
    assert run('skill uninstall', '') == 0
    assert not global_skill.is_symlink()
    assert other.read_text() == 'keep'


def test_link_lifecycle(
    global_skill: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run('skill uninstall', '') == 0
    assert not global_skill.parent.exists()
    source = tmp_path / 'bundle'
    source.mkdir()
    (source / 'SKILL.md').write_text('old')
    monkeypatch.setattr(cli, 'skill_path', lambda: source)
    assert run('skill install', '') == 0
    assert global_skill.parent.readlink() == source
    (source / 'SKILL.md').write_text('new')
    (source / 'references').mkdir()
    (source / 'references' / 'commands.md').write_text('example')
    assert global_skill.read_text() == 'new'
    assert (global_skill.parent / 'references' / 'commands.md').read_text() == 'example'
    moved = tmp_path / 'moved'
    source.rename(moved)
    assert global_skill.parent.is_symlink()
    assert not global_skill.exists()
    monkeypatch.setattr(cli, 'skill_path', lambda: moved)
    assert run('skill install', '') == 0
    assert global_skill.parent.readlink() == moved
    assert run('skill uninstall', '') == 0
    assert (moved / 'SKILL.md').read_text() == 'new'
    assert (moved / 'references' / 'commands.md').read_text() == 'example'
    global_skill.parent.symlink_to(source)
    assert run('skill uninstall', '') == 0
    assert not global_skill.parent.is_symlink()


def test_never_follow_external_target(global_skill: Path, tmp_path: Path) -> None:
    external = tmp_path / 'external'
    external.mkdir()
    data = external / 'SKILL.md'
    data.write_text('keep')
    global_skill.parent.parent.mkdir(parents=True)
    global_skill.parent.symlink_to(external)
    assert run('skill install', '') == 0
    assert global_skill.parent.readlink() == cli.skill_path()
    assert data.read_text() == 'keep'
    assert run('skill uninstall', '') == 0
    assert data.read_text() == 'keep'


def test_self_link_rejected(global_skill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    global_skill.parent.mkdir(parents=True)
    global_skill.write_text('source')
    monkeypatch.setattr(cli, 'skill_path', lambda: global_skill.parent)
    assert run('skill install', '') == 1
    assert global_skill.read_text() == 'source'


@pytest.mark.parametrize('kind', ['directory', 'parent', 'unsafe', 'file', 'regular'])
def test_no_clobber(global_skill: Path, kind: str, tmp_path: Path) -> None:
    target = tmp_path / 'external'
    target.mkdir()
    if kind == 'parent':
        global_skill.parents[2].symlink_to(target)
    elif kind == 'file':
        global_skill.parent.parent.mkdir(parents=True)
        global_skill.parent.write_text('keep')
    elif kind == 'regular':
        global_skill.parent.mkdir(parents=True)
        global_skill.write_text('keep')
    elif kind == 'directory':
        global_skill.mkdir(parents=True)
    else:
        global_skill.parent.mkdir(parents=True)
        global_skill.parent.chmod(0o777)
    assert run('skill install', '') == 1
    assert not list(target.iterdir())
    if kind == 'regular':
        assert global_skill.read_text() == 'keep'
    elif kind == 'file':
        assert global_skill.parent.read_text() == 'keep'


@pytest.mark.parametrize('flag', ['--global', '--local', '--submit', '--check', '--path .'])
def test_install_has_no_scope_switch(global_skill: Path, flag: str) -> None:
    with pytest.raises(SystemExit):
        run('skill install', flag)
    assert not global_skill.exists()
