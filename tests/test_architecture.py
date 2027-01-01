"""Keep reusable modules independent of the installed platforms and CLI."""

import ast
from pathlib import Path

import pytest


SOURCE = Path(__file__).resolve().parents[1] / 'src' / 'votli'


def dependencies(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding='utf-8'))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return {name for name in modules if name.split('.')[0] == 'votli'}


@pytest.mark.parametrize(
    ('layer', 'allowed'),
    [
        ('core', {'core'}),
        ('auth', {'core', 'auth'}),
        ('products', {'core', 'auth', 'products'}),
    ],
)
def test_layer_imports(layer: str, allowed: set[str]) -> None:
    sources = list((SOURCE / layer).rglob('*.py'))
    assert sources
    for path in sources:
        for module in dependencies(path):
            assert module.partition('.')[2].partition('.')[0] in allowed, (path, module)
