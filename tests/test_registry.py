"""The same platform can route different products through independent APIs."""

import json
from typing import TYPE_CHECKING, ClassVar

import pytest

from votli import ALL_VENUES, PRODUCTS, REGISTRY, Exchange, UnsupportedError, create_exchange
from votli import models as m
from votli.registry import ExchangeRegistry

from tests.helpers import run


if TYPE_CHECKING:
    from votli.exchange import Registry


class Example(Exchange):
    name = 'sample'
    kind = 'dex'
    product = 'spot'
    operations: ClassVar[Registry] = {}
    capabilities = m.Capabilities(native_unit=m.QuantityUnit.BASE)

    async def execute(self, request: m.Request) -> m.Result:
        raise AssertionError(f'Unexpected registry dispatch of {request.operation}')


class Outcomes(Example):
    kind = 'prediction'
    product = 'prediction'


def test_multimarket_platform() -> None:
    demo = ExchangeRegistry(Example, Outcomes)
    assert demo.routes('sample') == {'spot': 'dex', 'prediction': 'prediction'}
    assert demo.venues == ('sample',)
    assert demo.resolve('sample', 'spot') is Example
    assert demo.resolve('sample', 'prediction') is Outcomes
    with pytest.raises(UnsupportedError):
        demo.resolve('sample', 'usdt_perpetual')
    with pytest.raises(ValueError, match='Duplicate'):
        ExchangeRegistry(Example, Outcomes, Example)
    with pytest.raises(TypeError, match='concrete'):
        ExchangeRegistry(Exchange)
    assert 'sample' not in ALL_VENUES


def test_discovery_and_factory(capsys: pytest.CaptureFixture[str]) -> None:
    for name in ALL_VENUES:
        assert run(f'--venue {name} capabilities', '') == 0
        info = json.loads(capsys.readouterr().out)
        metadata = info['venues'][name]
        assert metadata['products'] == REGISTRY.routes(name)
        assert metadata['kind'] == metadata['products'][info['product']]
        for p, kind in REGISTRY.routes(name).items():
            cls = PRODUCTS[p][name]
            assert REGISTRY.resolve(name, p) is cls
            session = create_exchange(name, product=p)
            assert type(session) is cls
            assert session.kind == kind
            assert session.pool is None
