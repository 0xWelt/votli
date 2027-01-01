"""The same platform can route different products through independent APIs."""

import asyncio
import json
from decimal import getcontext
from importlib import import_module
from typing import TYPE_CHECKING, ClassVar, get_args

import pytest
import typer
from typer.main import get_command

from votli import ALL_VENUES, OKX, PRODUCTS, REGISTRY, Exchange, UnsupportedError, create_exchange
from votli import registry as installed
from votli.cli.arguments import register
from votli.cli.capabilities import describe
from votli.core import models as m
from votli.core.capabilities import Features
from votli.core.events import capture, emit
from votli.core.registry import Action, ExchangeRegistry
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Derivative
from votli.products.spot import models as spot
from votli.products.spot.base import Spot
from votli.registry import CashVenue, DerivativeVenue

from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.exchange import Registry
    from votli.core.values import Row


class Example(Exchange):
    name = 'sample'
    product = 'spot'
    operations: ClassVar[Registry] = {}
    capabilities = Features()

    async def _dispatch(self, request: m.Request) -> int:
        raise AssertionError(f'Unexpected registry dispatch of {request.operation}')


class Outcomes(Example):
    product = 'prediction'


def test_concurrent_results_are_isolated(capsys: pytest.CaptureFixture[str]) -> None:
    class Probe(Example):
        operations: ClassVar[Registry] = {'market': {'get_ticker': m.GetTicker}}
        capabilities = Features(operations=frozenset({m.GetTicker}))

        async def _dispatch(self, request: m.Request) -> int:
            assert isinstance(request, m.GetTicker)
            assert getcontext().prec == 80
            payload = {'symbol': request.symbol}
            emit(snapshot=payload)
            payload.clear()
            await asyncio.sleep(0)
            if request.symbol == 'cancel':
                raise asyncio.CancelledError
            emit(complete=True)
            return 0

    def mutate(data: Row) -> None:
        if 'snapshot' in data:
            assert isinstance(data['snapshot'], dict)
            data['snapshot'].clear()
        data.clear()

    async def verify() -> None:
        outer: list[Row] = []
        prec = getcontext().prec
        async with Probe(sink=mutate) as session:
            with capture.set(outer.append):
                a, b = await asyncio.gather(
                    session.execute(m.GetTicker(symbol='A')),
                    session.execute(m.GetTicker(symbol='B')),
                )
                for key, result in [('A', a), ('B', b)]:
                    first, last = result.events
                    assert first['snapshot'] == {'symbol': key}
                    assert last['complete'] is True
                    assert first['product'] == 'spot'
                with pytest.raises(asyncio.CancelledError):
                    await session.execute(m.GetTicker(symbol='cancel'))
                emit(outer=True)
        assert outer == [{'outer': True}]
        assert getcontext().prec == prec
        assert capture.get(None) is None

    asyncio.run(verify())
    assert capsys.readouterr().out == ''


def test_protection_rules_belong_to_the_request() -> None:
    cash = spot.PlaceAlgoOrder(
        symbol='BTC-USDT', side='sell', quantity='1', unit='base', tp='20', sl_type='last'
    )
    attached = dm.PlaceOrder(
        symbol='BTC-USDT-SWAP',
        side='buy',
        position_side='long',
        margin_mode='cross',
        quantity='1',
        order_type='market',
        tp='20',
        sl_type='last',
    )
    for req in (cash, attached):
        with pytest.raises(ValueError, match='corresponding trigger'):
            req.validate_legs()
    standalone = dm.PlaceAlgoOrder(
        symbol=attached.symbol,
        position_side='long',
        margin_mode='cross',
        quantity='1',
        tp='20',
        sl_type='last',
    )
    standalone.validate_legs()
    with pytest.raises(ValueError, match='corresponding trigger'):
        standalone.model_copy(update={'sl_limit': '10'}).validate_legs()


def test_multimarket_platform() -> None:
    demo = ExchangeRegistry(Example, Outcomes)
    assert demo.routes('sample') == ('spot', 'prediction')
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


def test_factory_never_imports_an_unknown_path(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(module: str) -> None:
        pytest.fail(f'Unexpected import of {module}')

    monkeypatch.setattr(installed, 'import_module', unexpected)
    for venue, product in [('okx.adapter', 'spot'), ('okx', 'prediction'), ('../other', 'swap')]:
        with pytest.raises(UnsupportedError):
            create_exchange(venue, product=product)


def test_registration_must_match_native_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(installed, '_TARGETS', {('sample', 'spot'): 'okx.adapter.OKX'})
    with pytest.raises(ValueError, match='Mismatched exchange route'):
        create_exchange('sample', product='spot')


def test_discovery_and_factory(capsys: pytest.CaptureFixture[str]) -> None:
    assert REGISTRY.venues == ALL_VENUES
    assert tuple(PRODUCTS) == installed.PRODUCT_NAMES
    for product, group in PRODUCTS.items():
        assert installed.venues_for(product) == tuple(group)
    for name in ALL_VENUES:
        assert installed.routes(name) == REGISTRY.routes(name)
        assert run(f'--venue {name} capabilities', '') == 0
        info = json.loads(capsys.readouterr().out)
        metadata = info['venues'][name]
        assert metadata['products'] == list(REGISTRY.routes(name))
        assert 'kind' not in metadata
        assert info['product'] in metadata['products']
        for p in REGISTRY.routes(name):
            cls = PRODUCTS[p][name]
            assert REGISTRY.resolve(name, p) is cls
            session = create_exchange(name, product=p)
            assert type(session) is cls
            assert session.product == p
            assert session.pool is None


def test_validate_actions() -> None:
    class Mismatch(Example):
        operations: ClassVar[Registry] = {'trade': {'get_orders': m.GetTicker}}

    class Reused(Example):
        operations: ClassVar[Registry] = {'trade': {'get_ticker': m.GetTicker}}

    class Unbound(Example):
        capabilities = Example.capabilities.model_copy(
            update={'operations': frozenset({m.GetTicker})}
        )

    class GetTicker(m.Write):
        pass

    class Mutation(Example):
        operations: ClassVar[Registry] = {'market': {'get_ticker': GetTicker}}

    for bad in (Mismatch, Reused, Unbound, Mutation):
        with pytest.raises(ValueError, match=r'Conflicting|Unbound'):
            ExchangeRegistry(OKX, bad)


def test_product_specific_bindings() -> None:
    assert REGISTRY.action('trade', 'place-order') == Action('trade', True)
    assert REGISTRY.action('market', 'get-ticker') == Action('market', False)
    assert REGISTRY.action('market', 'place-order') is None
    assert REGISTRY.action('trade', 'place_order') is None
    assert REGISTRY.action('trade', 'unknown') is None
    assert REGISTRY.resolve('okx', 'spot').operations['trade']['place_order'] is not dm.PlaceOrder
    assert (
        REGISTRY.resolve('okx', 'usdt_perpetual').operations['trade']['place_order']
        is dm.PlaceOrder
    )


def test_read_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    class AddressAPI(Example):
        operations: ClassVar[Registry] = {
            'account': {'get_balance': m.GetBalance},
            'market': {'get_ticker': m.GetTicker},
            'trade': {'cancel_order': dm.CancelOrder},
        }
        capabilities = Features(
            operations=frozenset({m.GetBalance, m.GetTicker}),
            public_reads=frozenset({m.GetBalance}),
        )

    registry = ExchangeRegistry(AddressAPI)
    monkeypatch.setattr(import_module('votli.cli.capabilities'), 'REGISTRY', registry)
    meta = describe(AddressAPI)
    assert set(meta) == {'commands'}
    assert meta['commands'] == {
        'account': {
            'get-balance': {'action': 'get_balance', 'supported': True, 'access': 'public_read'}
        },
        'market': {
            'get-ticker': {'action': 'get_ticker', 'supported': True, 'access': 'private_read'}
        },
    }
    app = typer.Typer(add_completion=False)
    register(app, 'get_balance', m.GetBalance, caps=AddressAPI.capabilities)
    command = get_command(app)
    assert command.main(args=['--asset', 'USD'], standalone_mode=False) == m.GetBalance(asset='USD')

    class Invalid(AddressAPI):
        capabilities = Features(
            operations=frozenset({dm.CancelOrder}),
            public_reads=frozenset({dm.CancelOrder}),
        )

    with pytest.raises(ValueError, match='Invalid public read'):
        ExchangeRegistry(Invalid)


def test_product_identity_has_no_default_market_or_settlement() -> None:
    instrument = m.Pair(venue='sample', product='spot', symbol='@107', base='HYPE', quote='USDC')
    assert instrument.model_dump() == {
        'venue': 'sample',
        'product': 'spot',
        'symbol': '@107',
        'base': 'HYPE',
        'quote': 'USDC',
    }
    assert issubclass(dm.Instrument, m.Pair)
    assert issubclass(spot.Instrument, m.Pair)
    assert m.Product.model_fields['product'].is_required()
    assert m.Pair.model_fields['quote'].is_required()
    assert instrument != instrument.model_copy(update={'product': 'usdc_perpetual'})


def test_factory_product_names() -> None:
    assert set(get_args(CashVenue.__value__)) == {
        a.name for a in PRODUCTS['spot'].values() if issubclass(a, Spot)
    }
    assert set(get_args(DerivativeVenue.__value__)) == {
        a.name for group in PRODUCTS.values() for a in group.values() if issubclass(a, Derivative)
    }


@pytest.mark.parametrize('product', PRODUCTS)
def test_product_catalog(product: str, capsys: pytest.CaptureFixture[str]) -> None:
    routes = PRODUCTS[product]
    expected = {
        (module, name)
        for adapter in routes.values()
        for module, group in adapter.operations.items()
        for name, model in group.items()
        if adapter.capabilities.supports(model)
    }
    assert run(f'--product {product} capabilities', '') == 0
    metadata = json.loads(capsys.readouterr().out)['venues']
    assert metadata.keys() == routes.keys()
    for venue, adapter in routes.items():
        data = metadata[venue]
        catalog = {
            (module, info['action']): info
            for module, group in data['commands'].items()
            for info in group.values()
        }
        assert catalog.keys() == expected
        for (module, name), info in catalog.items():
            model = adapter.operations.get(module, {}).get(name)
            assert info['supported'] == (model in adapter.capabilities.operations)
        if 'defaultPositionMode' in data:
            assert data['defaultPositionMode'] in data['positionModes']


def test_shared_cash_scope(capsys: pytest.CaptureFixture[str]) -> None:
    assert run('--product spot capabilities', '') == 0
    venues = json.loads(capsys.readouterr().out)['venues']
    okx = venues['okx']
    hyperliquid = venues['hyperliquid']
    assert okx['commands']['trade']['amend-order']['supported']
    assert hyperliquid['commands']['trade']['amend-order']['supported']
    assert hyperliquid['commands']['trade']['amend-batch-orders']['supported']
    assert hyperliquid['amendQuantity'] == 'remaining'
    assert hyperliquid['amendTimeInForce'] == ['alo']
    assert hyperliquid['amendRequiresNewClientId']
    assert not hyperliquid['commands']['trade']['cancel-all-orders']['supported']
    assert 'create-swap' not in hyperliquid['commands']['trade']
    assert 'get-quote' not in hyperliquid['commands']['market']
    assert 'defaultPositionMode' not in describe(PRODUCTS['option']['okx'])
