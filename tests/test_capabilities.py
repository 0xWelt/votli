"""The offline command catalog follows the actual operation bindings and venue flags."""

import asyncio
import json
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest
from pydantic.alias_generators import to_camel

from votli import OKX, PRODUCTS, UnsupportedError
from votli.auth import profiles
from votli.core import models as m
from votli.core import transport
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import OPERATIONS
from votli.products.derivatives.capabilities import DerivativeCapabilities

from tests.helpers import PERPETUAL_ADAPTERS, run, success


if TYPE_CHECKING:
    from collections.abc import Iterator


NATIVE_CASH_AND_SWAPS = {
    'get_instrument',
    'get_instruments',
    'get_ticker',
    'get_candles',
    'get_order_book',
    'get_recent_trades',
    'get_balance',
    'get_order',
    'get_open_orders',
    'get_fills',
    'place_order',
    'cancel_order',
}
NATIVE_SWAPS = NATIVE_CASH_AND_SWAPS | {
    'get_open_interest',
    'get_mark_price',
    'get_index_price',
    'get_funding_rate',
    'get_funding_rate_history',
    'get_positions',
}
SUPPORTED = {
    'htx': NATIVE_SWAPS
    | {
        'get_long_short_ratio',
        'adjust_isolated_margin',
        'set_leverage',
        'set_position_mode',
        'get_max_order_size',
        'get_fee_rates',
        'get_permissions',
        'get_margin_mode',
        'cancel_all_orders',
        'close_position',
        'place_batch_orders',
        'place_trailing_stop',
        'place_trigger_order',
        'place_algo_order',
        'cancel_algo_order',
        'get_algo_order',
        'get_bills',
        'get_fill_history',
        'get_order_history',
        'get_algo_order_history',
        'get_open_algo_orders',
        'get_position_mode',
        'get_leverage',
    },
    'kucoin': NATIVE_SWAPS
    | {
        'get_order_history',
        'get_algo_order_history',
        'place_batch_algo_orders',
        'adjust_isolated_margin',
        'set_leverage',
        'set_margin_mode',
        'set_position_mode',
        'get_leverage',
        'close_position',
        'cancel_all_orders',
        'place_batch_orders',
        'place_trigger_order',
        'place_algo_order',
        'cancel_algo_order',
        'get_algo_order',
        'get_position_history',
        'get_bills',
        'get_fill_history',
        'get_open_algo_orders',
        'get_permissions',
        'get_fee_rates',
        'get_max_order_size',
        'get_position_mode',
        'get_margin_mode',
    },
    'mexc': NATIVE_SWAPS
    | {
        'get_order_history',
        'get_algo_order_history',
        'adjust_isolated_margin',
        'set_position_mode',
        'get_margin_mode',
        'cancel_all_orders',
        'place_batch_orders',
        'get_algo_order',
        'cancel_algo_order',
        'place_trigger_order',
        'place_trailing_stop',
        'place_algo_order',
        'amend_algo_order',
        'get_position_history',
        'get_fill_history',
        'get_open_algo_orders',
        'get_fee_rates',
        'get_permissions',
        'get_position_mode',
        'get_leverage',
        'amend_order',
    },
}
CONTRACT_UNITS = {'okx', 'gate', 'mexc', 'kucoin', 'htx'}

STREAMS = {
    'gate': {
        'watch_liquidations',
        'watch_open_interest',
        'watch_candles',
        'watch_order_book',
        'watch_ticker',
        'watch_mark_price',
        'watch_index_price',
        'watch_funding_rate',
        'watch_trades',
    },
    'bitget': {
        'watch_liquidations',
        'watch_candles',
        'watch_order_book',
        'watch_ticker',
        'watch_mark_price',
        'watch_index_price',
        'watch_funding_rate',
        'watch_open_interest',
        'watch_trades',
    },
    'bybit': {
        'watch_liquidations',
        'watch_candles',
        'watch_order_book',
        'watch_ticker',
        'watch_mark_price',
        'watch_index_price',
        'watch_funding_rate',
        'watch_open_interest',
        'watch_trades',
    },
    'binance': {
        'watch_liquidations',
        'watch_candles',
        'watch_order_book',
        'watch_ticker',
        'watch_trades',
        'watch_mark_price',
        'watch_index_price',
        'watch_funding_rate',
    },
}


MISSING = {
    'gate': {
        'place_iceberg_order',
        'get_strategies',
        'place_twap_order',
        'cancel_strategy',
        'get_strategy',
        'place_batch_algo_orders',
        'get_max_order_size',
        'place_ladder',
        'get_leverage_brackets',
    },
    'bitget': {
        'place_iceberg_order',
        'get_strategies',
        'place_twap_order',
        'cancel_strategy',
        'get_strategy',
        'get_algo_order_history',
        'place_batch_algo_orders',
        'amend_batch_orders',
        'place_ladder',
        'get_position_tiers',
        'get_leverage_brackets',
    },
    'okx': {
        'place_iceberg_order',
        'get_strategies',
        'place_twap_order',
        'cancel_strategy',
        'place_batch_algo_orders',
        'set_margin_mode',
        'cancel_all_orders',
        'get_leverage_brackets',
    },
    'binance': {
        'place_iceberg_order',
        'get_strategies',
        'place_batch_algo_orders',
        'get_max_order_size',
        'close_position',
        'get_position_history',
        'amend_algo_order',
        'place_ladder',
        'get_position_tiers',
    },
    'bybit': {'get_max_order_size', 'place_ladder', 'get_leverage_brackets'},
}


@pytest.fixture(autouse=True)
def no_access(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> Iterator[None]:
    forbidden = Mock(side_effect=AssertionError('Unexpected I/O'))
    for name in ('directory', 'selected', 'configured'):
        monkeypatch.setattr(profiles, name, forbidden)
    monkeypatch.setattr(transport, 'Pool', forbidden)
    yield
    forbidden.assert_not_called()
    wire.credentials.assert_not_called()
    wire.confirm.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize('product', PRODUCTS)
def test_unavailable_commands_never_start_a_session(
    product: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(f'--product {product} capabilities', '') == 0
    venues = json.loads(capsys.readouterr().out)['venues']
    for venue, meta in venues.items():
        for module, commands in meta['commands'].items():
            for command, flags in commands.items():
                if flags['supported']:
                    continue
                prefix = f'--venue {venue} --product {product} {module} {command}'
                write = flags['access'] == 'write'
                assert run(prefix, '--submit' if write else '') == 3
                data = json.loads(capsys.readouterr().out)
                assert data['error']['capability'] == flags['action']
                assert data['status'] == ('not_sent' if write else 'unsupported')
                assert data['events'] == []


def test_catalog(capsys: pytest.CaptureFixture[str]) -> None:
    assert run('capabilities', '') == 0
    streams = capsys.readouterr()
    assert not streams.err
    data = json.loads(streams.out)
    venues = data.pop('venues')
    assert data == success('capabilities', None) | {
        'defaultVenue': 'okx',
        'scope': 'adapter',
        'product': 'usdt_perpetual',
        'accountChecked': False,
        'instrumentChecked': False,
    }
    assert venues.keys() == PRODUCTS['usdt_perpetual'].keys()
    assert 'defaultPositionMode' not in venues['aster']
    assert venues['aster']['positionSideRequired']
    assert not any('kind' in entry for entry in venues.values())
    for name, adapter in PERPETUAL_ADAPTERS.items():
        entry = venues[name]
        assert entry['defaultPositionMode'] == 'hedge'
        assert run(f'--venue {name} capabilities', '') == 0
        assert json.loads(capsys.readouterr().out) == data | {
            'venue': name,
            'venues': {name: entry},
        }
        for key, value in adapter.capabilities.model_dump(mode='json').items():
            assert entry[to_camel(key)] == value
        assert entry['unitRequiredForQuantity'] == (name not in CONTRACT_UNITS)
        assert entry['nativeUnit'] == ('contract' if name in CONTRACT_UNITS else 'base')
        assert entry['commands'].keys() == OPERATIONS.keys()
        unsupported = set()
        for module, group in OPERATIONS.items():
            commands = entry['commands'][module]
            assert set(commands) == {action.replace('_', '-') for action in group}
            for action, model in group.items():
                op = commands[action.replace('_', '-')]
                assert op['action'] == action
                if issubclass(model, m.Write):
                    assert op['access'] == 'write'
                else:
                    assert op['access'] == ('public_read' if module == 'market' else 'private_read')
                if not op['supported']:
                    unsupported.add(action)
        if name in SUPPORTED:
            assert {
                key for items in OPERATIONS.values() for key in items
            } - unsupported == SUPPORTED[name]
        else:
            expected = MISSING[name] | (
                {
                    'watch_trades',
                    'watch_ticker',
                    'watch_mark_price',
                    'watch_index_price',
                    'watch_funding_rate',
                    'watch_candles',
                    'watch_open_interest',
                    'watch_liquidations',
                    'watch_order_book',
                    'watch_orders',
                    'watch_fills',
                    'watch_algo_orders',
                    'watch_positions',
                    'watch_balance',
                }
                - STREAMS.get(name, set())
                if name != 'okx'
                else set()
            )
            assert unsupported == expected


@pytest.mark.parametrize('product', PRODUCTS)
def test_module_filters(product: str, capsys: pytest.CaptureFixture[str]) -> None:
    prefix = f'--product {product} capabilities'
    assert run(prefix, '') == 0
    full = json.loads(capsys.readouterr().out)
    for module in ('account', 'market', 'trade'):
        assert run(f'{prefix} {module}', '') == 0
        selected = json.loads(capsys.readouterr().out)
        expected = {
            name: {
                'commands': {module: entry['commands'][module]}
                if module in entry['commands']
                else {}
            }
            for name, entry in full['venues'].items()
        }
        assert selected == full | {'venues': expected}


@pytest.mark.parametrize(
    ('prefix', 'module', 'operation'),
    [
        ('', 'trade', 'place-order'),
        ('--venue gate', 'market', 'get-order-book'),
        ('--venue okx --product spot', 'account', 'get-balance'),
        ('--venue binance', 'trade', 'place-ladder'),
        ('--product prediction', 'market', 'get-events'),
        ('--venue uniswap', 'market', 'get-quote'),
    ],
)
def test_command_filters(
    prefix: str, module: str, operation: str, capsys: pytest.CaptureFixture[str]
) -> None:
    base = f'{prefix} capabilities'.strip()
    assert run(base, '') == 0
    full = json.loads(capsys.readouterr().out)
    assert run(f'{base} {module} {operation}', '') == 0
    selected = json.loads(capsys.readouterr().out)
    expected = {
        name: {'commands': {module: {operation: entry['commands'][module][operation]}}}
        for name, entry in full['venues'].items()
    }
    assert selected == full | {'venues': expected}


def test_filter_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        run('capabilities --help', '')
    assert result.value.code == 0
    help_text = ' '.join(capsys.readouterr().out.split())
    assert 'market|account|trade' in help_text
    assert 'vt capabilities trade place-order' in help_text


def test_filter_does_not_switch_products(capsys: pytest.CaptureFixture[str]) -> None:
    assert run('--venue okx --product usd_futures capabilities trade place-order', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'usd_futures'
    assert result['venues'] == {'okx': {'commands': {}}}


@pytest.mark.parametrize(
    'command',
    [
        'capabilities --submit',
        '--venue=binance capabilities --check',
        'capabilities --venue okx',
        '--venue invalid capabilities',
        'capabilities orders',
        'capabilities trade get-balance',
        'capabilities trade place_order',
        'capabilities trade unknown-operation',
        'capabilities trade place-order extra',
        'capabilities trade place-order --submit',
        'capabilities --symbol BTCUSDT',
        'capabilities --login',
    ],
)
def test_invalid_usage(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        run(command, '')
    assert exc.value.code == 2
    error = json.loads(capsys.readouterr().out)
    assert error['error']['code'] == 'invalid_arguments'
    assert 'venues' not in error


def test_exact_request_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    caps = DerivativeCapabilities(native_unit=m.QuantityUnit.CONTRACT)
    for group in OPERATIONS.values():
        for action, model in group.items():
            assert not caps.supports(model)
            with pytest.raises(UnsupportedError) as exc:
                caps.require(model)
            assert exc.value.capability == action
    monkeypatch.setattr(OKX, 'capabilities', caps)
    with pytest.raises(UnsupportedError, match='get_instrument'):
        asyncio.run(OKX().market.get_instrument('BTC-USDT-SWAP'))
    with pytest.raises(UnsupportedError, match='get_ticker'):
        asyncio.run(OKX().market.get_ticker(symbol='BTC-USDT-SWAP'))


def test_feature_is_independent_of_operation() -> None:
    caps = DerivativeCapabilities(
        native_unit=m.QuantityUnit.BASE, operations=frozenset({dm.PlaceOrder})
    )
    order = dm.PlaceOrder(
        symbol='BTCUSDT',
        quantity='1',
        unit='base',
        order_type='market',
        side='sell',
        position_side='short',
        margin_mode='cross',
    )
    with pytest.raises(UnsupportedError, match='market_order'):
        caps.check(order)
    for adapter in PERPETUAL_ADAPTERS.values():
        assert adapter.capabilities.operations <= {
            model for group in OPERATIONS.values() for model in group.values()
        }


@pytest.mark.parametrize(
    ('venue', 'operation', 'capability'),
    [
        ('bitget', 'amend-order --order-id 1 --price 90000', 'partial_amend'),
        (
            'bybit',
            'amend-algo-order --algo-id 1 --quantity 1 --unit base --position-side short --margin-mode cross --tp 1 --sl 2',
            'amend_oco',
        ),
    ],
)
def test_specific_amendment_flags(venue: str, operation: str, capability: str) -> None:
    from votli.cli.arguments import arguments

    adapter = PERPETUAL_ADAPTERS[venue]()
    request = arguments(
        adapter.name, adapter.product, ('trade ' + operation + ' --symbol BTCUSDT').split()
    )
    assert isinstance(request, m.Request)
    with pytest.raises(UnsupportedError) as exc:
        asyncio.run(adapter.execute(request))
    assert exc.value.capability == capability
