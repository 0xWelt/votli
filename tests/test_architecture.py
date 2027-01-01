"""Keep reusable modules independent of the installed platforms and CLI."""

import ast
from pathlib import Path

import pytest


SOURCE = Path(__file__).resolve().parents[1] / 'src' / 'votli'


def dependencies(path: Path, *, runtime: bool = False, package: str = 'votli') -> set[str]:
    tree = ast.parse(path.read_text(encoding='utf-8'))
    if runtime:
        for branch in ast.walk(tree):
            if isinstance(branch, ast.If) and ast.unparse(branch.test) == 'TYPE_CHECKING':
                branch.body.clear()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = f'{package}.' if node.level else ''
            parent = f'{node.module}.' if node.module else ''
            modules.update(f'{prefix}{parent}{item.name}' for item in node.names)
    return {name for name in modules if name.split('.')[0] == package}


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


@pytest.mark.parametrize('product', ['spot', 'derivatives', 'prediction'])
def test_product_dependencies_are_local(product: str) -> None:
    root = SOURCE / 'products'
    for path in root.rglob('*.py'):
        if path.relative_to(root).with_suffix('').parts[0] == product:
            continue
        for module in dependencies(path, runtime=True):
            assert module.split('.')[:3] != ['votli', 'products', product], (path, module)


def test_exchange_implementations_are_isolated() -> None:
    root = SOURCE / 'exchanges'
    sources = list(root.rglob('*.py'))
    assert sources
    for path in sources:
        venue = path.relative_to(root).parts[0]
        for module in dependencies(path):
            match module.split('.'):
                case ['votli', 'core' | 'products' | 'auth', *_]:
                    continue
                case ['votli', 'exchanges', name, *_] if name == venue:
                    continue
                case _:
                    pytest.fail(f'{path} imports {module}')


def test_suites_do_not_import_other_test_modules() -> None:
    for path in Path(__file__).parent.rglob('*.py'):
        for module in dependencies(path, package='tests'):
            assert not module.partition('.')[2].startswith('test_'), (path, module)
