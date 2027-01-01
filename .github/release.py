"""Plan a main-branch release and reconcile its two registries without importing Votli."""

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen


REPO = '0xWelt/votli'
SOURCE = 'src/votli/__init__.py'
SHA = re.compile('[a-f0-9]{40}')
STABLE = re.compile(r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}')


def run(*args: str) -> str:
    return subprocess.check_output(args, text=True).strip()  # noqa: S603


def output(key: str, value: str) -> None:
    with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='utf-8') as stream:
        stream.write(f'{key}={value}\n')


def version_at(commit: str) -> str:
    tree = ast.parse(run('git', 'show', f'{commit}:{SOURCE}'))
    versions = []
    for node in tree.body:
        match node:
            case ast.Assign(targets=[ast.Name(id='__version__')], value=ast.Constant(value=str(v))):
                versions.append(v)
    if len(versions) != 1 or not STABLE.fullmatch(versions[0]):
        raise ValueError(f'Expected one stable X.Y.Z version in {SOURCE} at {commit}')
    return versions[0]


def version_change(before: str, commit: str) -> str | None:
    previous, version = version_at(before), version_at(commit)
    if previous == version:
        return None
    if tuple(map(int, version.split('.'))) < tuple(map(int, previous.split('.'))):
        raise ValueError(f'Cannot downgrade from {previous} to {version}')
    return version


def plan(commit: str) -> None:
    head = os.environ['GITHUB_SHA']
    if os.environ['GITHUB_REF'] != 'refs/heads/main' or not SHA.fullmatch(commit):
        raise ValueError('Expected a full commit SHA on main')
    if run('git', 'cat-file', '-t', commit) != 'commit':
        raise ValueError('Release targets must be commits')
    if os.environ['GITHUB_EVENT_NAME'] == 'workflow_dispatch':
        run('git', 'merge-base', '--is-ancestor', commit, head)
        before = run('git', 'rev-parse', f'{commit}^')
    else:
        before = os.environ['BEFORE']
        if os.environ['GITHUB_EVENT_NAME'] != 'push' or commit != head or not SHA.fullmatch(before):
            raise ValueError('Expected a main push with a previous commit')
        run('git', 'merge-base', '--is-ancestor', before, commit)
    version = version_change(before, commit)
    if not version:
        sys.stdout.write('Package version unchanged. Skipping publication.\n')
        return
    output('version', version)
    output('commit', commit)


def distributions(version: str) -> dict[str, str]:
    directory = Path('dist')
    names = (f'votli-{version}-py3-none-any.whl', f'votli-{version}.tar.gz')
    if {item.name for item in directory.iterdir()} != set(names):
        raise ValueError('Expected exactly the Votli wheel and source archive')
    hashes = {}
    for name in names:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'Expected a regular file for {name}')
        with path.open('rb') as stream:
            hashes[name] = hashlib.file_digest(stream, 'sha256').hexdigest()
    if ','.join(hashes.values()) != os.environ['HASHES']:
        raise ValueError('Distributions differ from the tested build')
    return hashes


def missing_files(version: str, expected: dict[str, str]) -> set[str]:
    """Only a missing release or a verified subset may be uploaded."""
    try:
        with urlopen(f'https://pypi.org/pypi/votli/{version}/json', timeout=20) as response:
            data = json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            return set(expected)
        raise
    if data['info']['name'] != 'votli' or data['info']['version'] != version or not data['urls']:
        raise RuntimeError('Unexpected PyPI release metadata')
    missing = set(expected)
    for item in data['urls']:
        name = item['filename']
        if name not in missing or item['yanked'] or item['digests']['sha256'] != expected[name]:
            raise RuntimeError(f'Conflicting or yanked PyPI file for {version}')
        missing.remove(name)
    return missing


def released(tag: str, commit: str, *, just_created: bool = False) -> bool:
    """Check the actual tag target, including peeled annotated tags, and any draft."""
    ref = f'refs/tags/{tag}'
    tags = run('git', 'ls-remote', '--tags', f'https://github.com/{REPO}.git', ref, f'{ref}^{{}}')
    refs = {name: sha for sha, name in (row.split() for row in tags.splitlines())}
    target = refs.get(f'{ref}^{{}}', refs.get(ref))
    if tags and target != commit:
        raise RuntimeError(f'{tag} does not point to {commit}')
    result = run(
        'gh',
        'api',
        f'repos/{REPO}/releases?per_page=100',
        '--paginate',
        '--jq',
        f'.[] | select(.tag_name == "{tag}") | {{draft, prerelease, target_commitish}}',
    )
    if not result:
        return False
    info = json.loads(result)
    release_target = info['target_commitish']
    if (
        (target is None and not just_created)
        or info['draft']
        or info['prerelease']
        or (SHA.fullmatch(release_target) and release_target != commit)
    ):
        raise RuntimeError(f'Conflicting GitHub Release for {tag}')
    return target == commit


def confirm_created(tag: str, commit: str) -> None:
    # The releases list and Git refs can become visible at different times.
    for delay in (0, 2, 4, 8, 16, 30):
        time.sleep(delay)
        if released(tag, commit, just_created=True):
            return
    raise RuntimeError(f'Could not confirm GitHub Release {tag}')


def publish(stage: str, commit: str, version: str) -> None:
    if not SHA.fullmatch(commit) or not STABLE.fullmatch(version):
        raise ValueError('Invalid release commit or version')
    expected = distributions(version)
    tag = f'v{version}'
    if stage == 'check':
        released(tag, commit)
        missing = missing_files(version, expected)
        if missing:
            Path('pending').mkdir()
            for name in missing:
                shutil.copyfile(Path('dist') / name, Path('pending') / name)
        output('upload', 'true' if missing else 'false')
        return
    if stage != 'finalize':
        raise ValueError('Invalid release stage')
    # A cached 404 can survive the first upload. Retry reads only.
    for delay in (0, 2, 4, 8, 16, 30, 30, 30):
        time.sleep(delay)
        if not missing_files(version, expected):
            break
    else:
        raise RuntimeError(f'PyPI has not confirmed both files for {tag}')
    if not released(tag, commit):
        run(
            'gh',
            'release',
            'create',
            tag,
            '--repo',
            REPO,
            '--target',
            commit,
            '--title',
            f'Votli {version}',
            '--generate-notes',
        )
        confirm_created(tag, commit)


if __name__ == '__main__':
    if sys.argv[1] == 'validate':
        version_change(os.environ['BEFORE'], os.environ['GITHUB_SHA'])
    elif sys.argv[1] == 'plan':
        plan(os.environ['COMMIT'])
    else:
        publish(sys.argv[1], os.environ['COMMIT'], os.environ['VERSION'])
