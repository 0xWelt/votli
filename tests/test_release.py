"""Offline release scenarios. No registry or repository writes."""

import hashlib
import importlib.util
import io
import json
import subprocess
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, call
from urllib.error import HTTPError

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / '.github/release.py'
spec = importlib.util.spec_from_file_location('votli_release', SCRIPT)
assert spec
assert spec.loader
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

BASE = 'a' * 40
COMMIT = 'b' * 40
VERSION = '0.10.0'
TAG = f'v{VERSION}'
WHEEL = f'votli-{VERSION}-py3-none-any.whl'
SDIST = f'votli-{VERSION}.tar.gz'
HASHES = {name: hashlib.sha256(name.encode()).hexdigest() for name in (WHEEL, SDIST)}


@pytest.fixture(autouse=True)
def commands(monkeypatch: pytest.MonkeyPatch) -> Mock:
    for key, value in {
        'GITHUB_REF': 'refs/heads/main',
        'GITHUB_EVENT_NAME': 'push',
        'GITHUB_SHA': COMMIT,
        'GITHUB_OUTPUT': 'outputs',
        'BEFORE': BASE,
        'HASHES': ','.join(HASHES.values()),
    }.items():
        monkeypatch.setenv(key, value)
    process = Mock(return_value='')
    monkeypatch.setattr(release, 'run', process)
    monkeypatch.setattr(release, 'time', Mock())
    monkeypatch.setattr(release, 'urlopen', Mock(side_effect=AssertionError('Unexpected read')))
    return process


def test_push_compares_original_base_without_importing_code(commands: Mock) -> None:
    new = f"__version__ = '{VERSION}'\nraise RuntimeError()"
    commands.side_effect = ['commit', '', "__version__ = '0.9.9'", new]
    release.plan(COMMIT)
    assert call('git', 'show', f'{BASE}:src/votli/__init__.py') in commands.call_args_list
    assert Path('outputs').read_text() == f'version={VERSION}\ncommit={COMMIT}\n'


def test_registry_only_edit_has_no_release_outputs(commands: Mock) -> None:
    same = "__version__ = '0.1.0'"
    commands.side_effect = ['commit', '', same, same + '\nVENUES = {}']
    release.plan(COMMIT)
    assert not Path('outputs').exists()


@pytest.mark.parametrize('new', ['0.8.0', '01.0.0', '0.9.1rc1', '1.0', '1.0.0+local'])
def test_reject_downgrades_and_unstable_versions(commands: Mock, new: str) -> None:
    commands.side_effect = ['commit', '', "__version__ = '0.9.0'", f"__version__ = '{new}'"]
    with pytest.raises(ValueError, match=r'downgrade|stable'):
        release.plan(COMMIT)
    assert not Path('outputs').exists()


def test_recovery_checks_ancestry_and_original_parent(
    commands: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'workflow_dispatch')
    previous = 'c' * 40
    commands.side_effect = [
        'commit',
        '',
        previous,
        "__version__ = '0.9.9'",
        f"__version__ = '{VERSION}'",
    ]
    release.plan(BASE)
    assert commands.call_args_list[1:3] == [
        call('git', 'merge-base', '--is-ancestor', BASE, COMMIT),
        call('git', 'rev-parse', f'{BASE}^'),
    ]
    assert f'commit={BASE}' in Path('outputs').read_text()


def test_recovery_refuses_unrelated_or_untrusted_input(
    commands: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'workflow_dispatch')
    with pytest.raises(ValueError, match='full commit SHA'):
        release.plan('HEAD')
    commands.side_effect = ['commit', subprocess.CalledProcessError(1, 'git')]
    with pytest.raises(subprocess.CalledProcessError):
        release.plan(BASE)
    monkeypatch.setenv('GITHUB_REF', 'refs/tags/v0.10.0')
    with pytest.raises(ValueError, match='main'):
        release.plan(COMMIT)
    assert not Path('outputs').exists()


def registry(*names: str, yanked: bool = False, digest: str = '') -> io.BytesIO:
    data = {
        'info': {'name': 'votli', 'version': VERSION},
        'urls': [
            {'filename': name, 'yanked': yanked, 'digests': {'sha256': digest or HASHES[name]}}
            for name in names
        ],
    }
    return io.BytesIO(json.dumps(data).encode())


def unavailable(code: int) -> HTTPError:
    return HTTPError('https://pypi.org/', code, 'fixture', Message(), None)


@pytest.fixture
def index(monkeypatch: pytest.MonkeyPatch) -> Mock:
    Path('dist').mkdir()
    for name in HASHES:
        (Path('dist') / name).write_text(name)
    mock = Mock()
    monkeypatch.setattr(release, 'urlopen', mock)
    return mock


@pytest.mark.parametrize('existing', [(), (WHEEL,), (SDIST,), (WHEEL, SDIST)])
def test_upload_only_missing_files(index: Mock, existing: tuple[str, ...]) -> None:
    index.side_effect = [registry(*existing) if existing else unavailable(404)]
    release.publish('check', COMMIT, VERSION)
    missing = set(HASHES).difference(existing)
    assert {p.name for p in Path('pending').glob('*')} == missing
    assert Path('outputs').read_text().strip() == f'upload={str(bool(missing)).lower()}'


def test_local_and_remote_conflicts_block_upload(index: Mock) -> None:
    index.side_effect = [
        registry(WHEEL, yanked=True),
        registry(SDIST, digest='different'),
        unavailable(403),
    ]
    for error in (RuntimeError, RuntimeError, HTTPError):
        with pytest.raises(error):
            release.publish('check', COMMIT, VERSION)
    (Path('dist') / WHEEL).write_text('tampered')
    with pytest.raises(ValueError, match='differ'):
        release.publish('check', COMMIT, VERSION)
    assert not Path('pending').exists()
    assert not Path('outputs').exists()


def test_tag_conflict_or_draft_stops_before_upload(index: Mock, commands: Mock) -> None:
    commands.side_effect = [
        f'{BASE}\trefs/tags/{TAG}',
        f'{COMMIT}\trefs/tags/{TAG}',
        '{"draft":true,"prerelease":false,"target_commitish":"main"}',
        f'{COMMIT}\trefs/tags/{TAG}',
        '{"draft":false,"prerelease":true,"target_commitish":"main"}',
    ]
    for message in ('does not point', 'Conflicting GitHub Release', 'Conflicting GitHub Release'):
        with pytest.raises(RuntimeError, match=message):
            release.publish('check', COMMIT, VERSION)
    index.assert_not_called()


def test_finalize_waits_for_both_digests_and_reuses_release(index: Mock, commands: Mock) -> None:
    index.side_effect = [unavailable(404), registry(WHEEL), registry(*HASHES), registry(*HASHES)]
    tags = f'{BASE}\trefs/tags/{TAG}\n{COMMIT}\trefs/tags/{TAG}^{{}}'
    info = json.dumps({'draft': False, 'prerelease': False, 'target_commitish': COMMIT})
    commands.side_effect = ['', '', 'created', tags, info, tags, info]
    release.publish('finalize', COMMIT, VERSION)
    release.publish('finalize', COMMIT, VERSION)
    writes = [c.args for c in commands.call_args_list if c.args[:3] == ('gh', 'release', 'create')]
    assert len(writes) == 1
    assert writes[0][3] == TAG
    assert writes[0][writes[0].index('--target') + 1] == COMMIT
    assert '--generate-notes' in writes[0]


def test_incomplete_upload_never_creates_a_release(index: Mock, commands: Mock) -> None:
    index.side_effect = lambda *_a, **_k: registry(SDIST)
    with pytest.raises(RuntimeError, match='not confirmed'):
        release.publish('finalize', COMMIT, VERSION)
    commands.assert_not_called()


TAG_ROW = f'{COMMIT}\trefs/tags/{TAG}'
RELEASE_INFO = json.dumps({'draft': False, 'prerelease': False, 'target_commitish': COMMIT})


def test_eventual_visibility_after_creation(index: Mock, commands: Mock) -> None:
    index.return_value = registry(*HASHES)
    commands.side_effect = ['', '', 'created', TAG_ROW, '', '', RELEASE_INFO, TAG_ROW, RELEASE_INFO]
    release.publish('finalize', COMMIT, VERSION)
    assert sum(c.args[:3] == ('gh', 'release', 'create') for c in commands.call_args_list) == 1
    assert commands.call_count == 9


def test_lag_never_repeats_writes(index: Mock, commands: Mock) -> None:
    index.return_value = registry(*HASHES)
    with pytest.raises(RuntimeError, match='Could not confirm'):
        release.publish('finalize', COMMIT, VERSION)
    assert sum(c.args[:3] == ('gh', 'release', 'create') for c in commands.call_args_list) == 1
    assert index.call_count == 1
    assert not Path('pending').exists()


def test_missing_tag_before_publish_is_a_conflict(index: Mock, commands: Mock) -> None:
    commands.side_effect = ['', RELEASE_INFO]
    with pytest.raises(RuntimeError, match='Conflicting'):
        release.publish('check', COMMIT, VERSION)
    index.assert_not_called()


@pytest.mark.parametrize(
    'reply',
    [
        [f'{BASE}\trefs/tags/{TAG}'],
        ['', RELEASE_INFO.replace(COMMIT, BASE)],
        [TAG_ROW, RELEASE_INFO.replace('false', 'true')],
    ],
)
def test_lag_cannot_mask_conflicts(index: Mock, commands: Mock, reply: list[str]) -> None:
    index.return_value = registry(*HASHES)
    commands.side_effect = ['', '', 'created', *reply]
    with pytest.raises(RuntimeError, match=r'Conflicting|does not point'):
        release.publish('finalize', COMMIT, VERSION)
    assert commands.call_count == 3 + len(reply)
