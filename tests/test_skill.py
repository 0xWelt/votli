"""The installed tool must expose a self-contained skill outside the checkout."""

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from votli import PRODUCTS, REGISTRY, __version__, cli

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
    links = set(re.findall(r'\]\((references/[^)]+)\)', skill))
    references = {doc.relative_to(path).as_posix() for doc in (path / 'references').rglob('*.md')}
    assert references
    assert links == references
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_skill_covers_products_and_commands() -> None:
    references = (cli.skill_path() / 'references').rglob('*.md')
    guides = '\n'.join(path.read_text() for path in references)
    for product in PRODUCTS:
        assert f'`{product}`' in guides
    for module in {a.module for a in REGISTRY.actions.values()}:
        operations = {n for n, a in REGISTRY.actions.items() if a.module == module}
        documented = set(re.findall(rf'`{module} ([a-z-]+)`', guides))
        assert documented == {name.replace('_', '-') for name in operations}


@pytest.mark.parametrize('document', sorted(cli.skill_path().rglob('*.md')), ids=lambda p: p.name)
def test_skill_examples(document: Path, wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    body = document.read_text()
    assert '../' not in body
    assert 'uv run' not in body
    for command in re.findall(r'^vt (.+)$', body, re.MULTILINE):
        assert '--submit' not in command
        assert '--check' not in command
        if '--help' in command:
            with pytest.raises(SystemExit) as result:
                run(command, '')
            assert result.value.code == 0
            capsys.readouterr()
        else:
            assert run(command, '') == 0
            response = json.loads(capsys.readouterr().out)
            assert response['status'] == (
                'ok' if response['action'] == 'capabilities' else 'preview'
            )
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


def test_mixed_directory_is_not_deleted(global_skill: Path) -> None:
    global_skill.parent.mkdir(parents=True)
    global_skill.symlink_to(cli.skill_path() / 'SKILL.md')
    other = global_skill.parent / 'notes'
    other.write_text('keep')
    assert run('skill install', '') == 1
    assert global_skill.is_symlink()
    assert run('skill uninstall', '') == 0
    assert global_skill.is_symlink()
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
