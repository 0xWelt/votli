"""The Python API and Typer bind the same validated operations without exchange access."""

import asyncio
import inspect
import json
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

import pytest
from pydantic import ValidationError
from pydantic.alias_generators import to_snake

from votli import OKX, PRODUCTS, Binance, Exchange, UnsupportedError, create_exchange
from votli.core import models as m
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import OPERATIONS, Derivative

from tests.fixtures.binance import product
from tests.helpers import PERPETUAL_ADAPTERS, PRODUCT, reply, run, success


if TYPE_CHECKING:
    from unittest.mock import Mock

    from tests.fixtures.binance import Exchange as Fake


def test_three_modules() -> None:
    assert inspect.isabstract(Derivative)
    assert set(OPERATIONS) == {'market', 'account', 'trade'}
    for name, adapter in PERPETUAL_ADAPTERS.items():
        venue = create_exchange(name)
        assert isinstance(venue, adapter)
        assert isinstance(venue, Derivative)
        assert venue.name == name
        assert not hasattr(venue, 'algo')
        assert not hasattr(venue, 'history')
        for group, operations in OPERATIONS.items():
            module = getattr(venue, group)
            assert {n for n in dir(module) if not n.startswith('_')} == set(operations)
            for method, model in operations.items():
                assert to_snake(model.__name__) == method
                func = getattr(module, method)
                if issubclass(model, m.Watch):
                    assert inspect.isasyncgenfunction(func)
                else:
                    assert inspect.iscoroutinefunction(func)
                assert set(inspect.signature(func).parameters) == set(model.model_fields)
    with pytest.raises(UnsupportedError):
        create_exchange('unknown')


def test_concurrent_preview(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    async def preview() -> None:
        async with OKX() as okx, Binance() as bn:
            assert okx.capabilities.dynamic_protection
            assert not bn.capabilities.attached_protection
            a, b = await asyncio.gather(
                okx.trade.place_order(
                    symbol='BTC-USDT-SWAP',
                    side='buy',
                    position_side='short',
                    margin_mode='cross',
                    order_type='market',
                    quantity='1',
                ),
                bn.trade.place_order(
                    symbol='BTCUSDT',
                    side='buy',
                    position_side='short',
                    margin_mode='cross',
                    order_type='market',
                    quantity='0.01',
                    unit='base',
                ),
            )
            assert a.final['quantityUnit'] == 'contract'
            assert b.final['quantityUnit'] == 'base'
            assert a.venue == 'okx'
            assert b.venue == 'binance'
            assert a.action == b.action == 'place_order'
            assert a.final['effect'] == b.final['effect'] == 'close'
            assert a.code == b.code == 0
            with pytest.raises(ValueError, match='unit base'):
                await bn.trade.place_order(
                    symbol='BTCUSDT',
                    side='buy',
                    position_side='short',
                    margin_mode='cross',
                    order_type='market',
                    quantity='0.01',
                )
        with pytest.raises(RuntimeError):
            await bn.account.get_balance()

    asyncio.run(preview())
    assert not capsys.readouterr().out
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_product_okx(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    wire.http.getresponse.return_value = reply(PRODUCT)

    async def spec() -> dm.Instrument:
        async with OKX() as ex:
            return await ex.market.get_instrument(symbol='ANTUSDT')

    item = asyncio.run(spec())
    assert item.base == 'ANTHROPIC'
    assert item.contract_size == Decimal(1)
    assert item.quantity_unit == m.QuantityUnit.CONTRACT
    assert run('market get-instrument --symbol ANTUSDT', '') == 0
    assert json.loads(capsys.readouterr().out) == item.model_dump(mode='json') | success(
        'get_instrument', item.venue
    )
    wire.credentials.assert_not_called()


def test_product_binance(exchange: Fake, capsys: pytest.CaptureFixture[str], wire: Mock) -> None:
    exchange.respond({'symbols': [product()]}, {'symbols': [product()]})

    async def spec() -> dm.Instrument:
        async with Binance() as ex:
            return await ex.market.get_instrument(symbol='BTCUSDT')

    item = asyncio.run(spec())
    assert item.base == 'BTC'
    assert item.contract_size is None
    assert item.quantity_unit == m.QuantityUnit.BASE
    assert item.market_max == Decimal(120)
    assert run('--venue binance market get-instrument --symbol BTCUSDT', '') == 0
    assert json.loads(capsys.readouterr().out) == item.model_dump(mode='json') | success(
        'get_instrument', item.venue
    )
    wire.credentials.assert_not_called()


ORDER = {
    'symbol': 'BTC-USDT-SWAP',
    'quantity': '1',
    'side': 'buy',
    'position_side': 'long',
    'margin_mode': 'cross',
    'order_type': 'market',
}


@pytest.mark.parametrize(
    'fields',
    [
        {'submit': 'false'},
        {'unknown': True},
        {'quantity': 1.2},
        {'quantity': Decimal('NaN')},
        {'quantity': Decimal('1e900000')},
        {'side': 'short'},
        {'order_type': 'stop'},
    ],
)
def test_strict_request(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        dm.PlaceOrder.model_validate(ORDER | fields)


@pytest.mark.parametrize(
    ('venue', 'symbol', 'unit'),
    [
        ('okx', 'BTC-USDT-SWAP', 'contract'),
        ('binance', 'BTCUSDT', 'base'),
        ('bybit', 'BTCUSDT', 'base'),
        ('gate', 'BTC_USDT', 'contract'),
        ('bitget', 'BTCUSDT', 'base'),
    ],
)
@pytest.mark.parametrize(
    ('side', 'position', 'effect'),
    [
        ('buy', 'long', 'open'),
        ('sell', 'long', 'close'),
        ('sell', 'short', 'open'),
        ('buy', 'short', 'close'),
    ],
)
def test_preview_parity(
    *,
    venue: str,
    symbol: str,
    unit: Literal['contract', 'base'],
    side: Literal['buy', 'sell'],
    position: Literal['long', 'short'],
    effect: str,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def preview() -> m.Result:
        async with create_exchange(venue) as ex:
            assert isinstance(ex, Derivative)
            return await ex.trade.place_order(
                symbol=symbol,
                side=side,
                position_side=position,
                order_type='limit',
                margin_mode='isolated',
                quantity=Decimal('0.003'),
                unit=unit,
                price=Decimal(99000),
            )

    result = asyncio.run(preview())
    assert (
        run(
            f'--venue {venue} trade place-order --symbol {symbol} --position-side {position} --side {side} --order-type limit --price 99000 --margin-mode isolated --quantity 0.003 --unit {unit}',
            '',
        )
        == 0
    )
    cli = json.loads(capsys.readouterr().out)
    api = result.final
    order = api['order']
    assert isinstance(order, dict)
    for item in (order, cli['order']):
        assert item.pop('clOrdId')
        assert (item['side'], item['posSide']) == (side, position)
    assert api | success('place_order', venue, 'preview') == cli
    assert api['effect'] == effect
    assert api['quantityUnit'] == unit
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'old',
    [
        'open ANTUSDT --direction short --margin cross --size 1 --market',
        'ANTUSDT --direction short --margin cross --size 1 --market',
        'close ANTUSDT --direction long --size 1 --margin cross --market',
        'balance',
        '--check-account',
        'pending ANTUSDT',
        'history ANTUSDT',
        'positions ANTUSDT',
        'detail ANTUSDT --id 1',
        'algo-detail ANTUSDT --algo-id 1',
        'algos ANTUSDT',
        'fills ANTUSDT',
        'cancel ANTUSDT --ids 1',
        'cancel-algo ANTUSDT --algo-id 1',
        'amend ANTUSDT --id 1 --price 25',
        'amend-algo ANTUSDT',
        'protect ANTUSDT',
        'batch ANTUSDT',
        'ladder ANTUSDT',
        'ticker ANTUSDT',
        'trade open',
        'trade close',
        'algo protect',
        'history fills',
        'trade get_order',
        'trade place-order --symbol BTCUSDT --direction short --size 1',
        'trade place-order --symbol BTCUSDT --side sell --position-side long --quantity 1 --margin-mode cross --order-type market --unit base --tp 100',
    ],
)
@pytest.mark.parametrize('prefix', ['', '--venue binance '])
@pytest.mark.parametrize('mode', ['', '--submit'])
def test_removed_or_ambiguous_commands_never_dispatch(
    mode: str, old: str, prefix: str, wire: Mock, exchange: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        run(prefix + old, mode)
    assert exc.value.code == 2
    out = capsys.readouterr()
    assert json.loads(out.out)['error']['code'] == 'invalid_arguments'
    assert 'place-order' not in out.err + out.out
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()
    assert not exchange.calls


def test_unsafe_copy_is_revalidated(wire: Mock) -> None:
    request = dm.PlaceOrder.model_validate(ORDER).model_copy(update={'submit': 'false'})

    async def execute() -> None:
        async with OKX() as ex:
            with pytest.raises(ValidationError):
                await ex.execute(request)

    asyncio.run(execute())
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    ('venue', 'symbol', 'unit'),
    [
        ('okx', 'BTC-USDT-SWAP', 'contract'),
        ('binance', 'BTCUSDT', 'base'),
        ('bybit', 'BTCUSDT', 'base'),
        ('gate', 'BTC_USDT', 'contract'),
        ('bitget', 'BTCUSDT', 'base'),
    ],
)
@pytest.mark.parametrize(
    'tail',
    [
        'place-order --order-type market --quantity 1 --tp 150',
        'place-order --order-type limit --price 80 --quantity 1 --sl 90',
        'place-order --order-type market --quantity 1 --trigger-type last --tp-pct 5',
        'place-batch-orders --order 90 1 --order 100 2',
        'place-ladder --start 90 --end 100 --quantity 3 --count 2 --lot 1',
    ],
)
def test_closing_side_cannot_drop_protection_or_open(
    venue: str, symbol: str, unit: str, tail: str, exchange: Fake, wire: Mock
) -> None:
    command = f'--venue {venue} trade {tail} --side buy --position-side short --margin-mode cross --symbol {symbol} --unit {unit}'
    action = tail.split(maxsplit=1)[0].replace('-', '_')
    if not PERPETUAL_ADAPTERS[venue].capabilities.supports(OPERATIONS['trade'][action]):
        assert run(command) == 3
    else:
        with pytest.raises(SystemExit) as exc:
            run(command)
        assert exc.value.code == 2
    assert not exchange.calls
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_shared_lifecycle_and_independent_operations() -> None:
    async def verify() -> None:
        for product_key, venues in PRODUCTS.items():
            for name, cls in venues.items():
                assert issubclass(cls, Exchange)
                assert cls.execute is Exchange.execute
                assert (cls.name, cls.product) == (name, product_key)
                assert not hasattr(cls, 'kind')
                session = cls()
                with pytest.raises(RuntimeError, match='async with'):
                    session.scope()
                async with session as opened:
                    assert opened is session
                    assert session.pool is not None
                    pool = session.pool
                    with pytest.raises(RuntimeError, match='Already open'):
                        await session.__aenter__()
                    for group in ('market', 'account', 'trade'):
                        assert getattr(session, group)._registry is session.operations
                assert pool.session.closed
                assert session.pool is None
        assert (
            PRODUCTS['spot']['okx'].operations is not PRODUCTS['usdt_perpetual']['okx'].operations
        )

    assert inspect.isabstract(Exchange)
    asyncio.run(verify())


def test_native_account_signatures() -> None:
    clients = [
        (OKX().account.get_bills, m.GetBills),
        (Binance().account.get_bills, m.GetBills),
        (create_exchange('okx', product='option').account.get_bills, m.GetBills),
        (create_exchange('bybit', product='option').account.get_bills, m.GetBills),
        (create_exchange('binance', product='option').account.get_bills, m.GetBills),
    ]
    for method, model in clients:
        assert inspect.signature(method).parameters.keys() == model.model_fields.keys()
    gate = create_exchange('gate', product='option')
    assert inspect.signature(gate.account.get_bills).parameters.keys() == {
        'export_dir',
        'from_ts',
        'to_ts',
        'bill_type',
        'limit',
        'offset',
    }
    for group in PRODUCTS.values():
        for adapter in group.values():
            if issubclass(adapter, Derivative):
                venue = adapter()
                model = venue.operations['account']['get_bills']
                assert (
                    inspect.signature(venue.account.get_bills).parameters.keys()
                    == model.model_fields.keys()
                )
