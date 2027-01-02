"""Compare the command parser and the independent action registry without opening a session."""

import json
from inspect import signature

import pytest

from votli import PRODUCTS
from votli.cli.arguments import command
from votli.core import models as m
from votli.core.capabilities import Features, OrderFeatures
from votli.products.derivatives import models as dm
from votli.products.spot import models as s

from tests.helpers import run


def test_metadata_uses_product_registration_order(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        run('--product prediction --help', '')
    assert result.value.code == 0
    first = next(iter(PRODUCTS['prediction']))
    assert f'--venue {first} --product prediction' in capsys.readouterr().out


def test_local_actions_skip_exchange_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: object) -> None:
        pytest.fail(f'Unexpected adapter lookup {args!r}')

    monkeypatch.setattr('votli.cli.adapter_for', unexpected)
    monkeypatch.setattr('votli.cli.arguments.adapter_for', unexpected)
    monkeypatch.setattr('votli.cli.catalog', unexpected)
    for action in ('--skill-path', 'skill install', 'skill uninstall', 'status'):
        assert run(action, '') == 0


def check_execution(
    info: dict[str, object] | None,
    name: str,
    model: type[m.Request],
    caps: Features,
    cancel_limit: object,
) -> None:
    if not issubclass(model, m.Write) or not caps.supports(model):
        assert info is None or 'execution' not in info
        return
    assert info is not None
    expected = 'native'
    if name == 'place_ladder':
        expected = 'calculated_batch'
    elif name in ('amend_batch_orders', 'place_batch_orders', 'place_batch_algo_orders'):
        expected = 'native_batch'
    elif name == 'cancel_order' and cancel_limit not in (0, 1):
        expected = 'single_or_batch'
    assert info['execution'] == caps.execution(model) == expected


def choices(*items: object) -> str:
    return '<' + '|'.join(map(str, items)) + '>'


@pytest.mark.parametrize(
    ('product', 'venue'), [(p, v) for p, venues in PRODUCTS.items() for v in venues]
)
def test_command_matrix(product: str, venue: str, capsys: pytest.CaptureFixture[str]) -> None:
    adapter = PRODUCTS[product][venue]
    caps = adapter.capabilities
    exchange = adapter()
    app = command(venue, product)
    assert run(f'--venue {venue} --product {product} capabilities', '') == 0
    metadata = json.loads(capsys.readouterr().out)['venues'][venue]
    for group, actions in adapter.operations.items():
        for name, model in actions.items():
            assert model.__pydantic_complete__, (venue, product, name)
            key = name.replace('_', '-')
            route = app.commands[group].commands[key]
            assert route.hidden == (not caps.supports(model))
            command_meta = metadata['commands'].get(group, {}).get(key)
            check_execution(command_meta, name, model, caps, metadata.get('cancelLimit', 1))
            params = {param.name: param for param in route.params}
            assert set(params) == set(model.model_fields)
            assert set(signature(getattr(getattr(exchange, group), name)).parameters) == set(params)
            flags = {n for n, v in params.items() if not v.hidden}
            if not caps.supports(model):
                assert not flags
                assert command_meta is None or not command_meta['supported']
                continue
            assert command_meta['supported']
            transports = command_meta.get('transports', ['rest'])
            assert '--transport auto|' + '|'.join(transports) + '。' in route.help
            assert command_meta['access'] == (
                'write'
                if issubclass(model, m.Write)
                else 'public_read'
                if (group == 'market' if caps.public_reads is None else model in caps.public_reads)
                else 'private_read'
            )
            assert ('submit' in flags) == issubclass(model, m.Write)
            expected_wait = (
                issubclass(model, m.WaitForOrders)
                and venue == 'okx'
                and product == 'usdt_perpetual'
            )
            assert (
                ('wait' in flags)
                == ('timeout' in flags)
                == ('wait' in command_meta)
                == expected_wait
            )
            if not isinstance(caps, OrderFeatures):
                continue
            assert ('precheck' in flags) == (
                (model in (dm.PlaceOrder, s.PlaceOrder) and 'orderPrecheck' in metadata)
                or (model is s.AmendOrder and 'amendPrecheck' in metadata)
            )
            if issubclass(model, dm.PositionedWrite):
                assert params['position_mode'].metavar == choices(*metadata['positionModes'])
            if issubclass(model, (dm.Directional, dm.ClosePosition, dm.PlaceTrailingStop)):
                modes = list(metadata['orderMarginModes'])
                modes.extend(
                    metadata.get('precheckMarginModes', []) if model is dm.PlaceOrder else []
                )
                assert params['margin_mode'].metavar == choices(*dict.fromkeys(modes))
            if 'time_in_force' in flags:
                policy = 'batchTimeInForce' if name == 'place_batch_orders' else 'timeInForce'
                assert params['time_in_force'].metavar == choices(*metadata[policy])
            if 'algo_type' in flags:
                assert params['algo_type'].metavar == choices(
                    *metadata[
                        'cashAlgoTypes' if isinstance(caps, s.Capabilities) else 'algoLookupTypes'
                    ]
                )
            if model is dm.PlaceOrder:
                assert ('reduce_only' in flags) == metadata['reduceOnly']
                assert ('protect_full_position' in flags) == metadata['attachedFullPosition']
                assert ('tp_type' in flags) == bool(metadata['attachedTriggerTypes'])
            if issubclass(model, dm.PlaceAlgoOrder):
                assert params['tp_type'].metavar == choices(*metadata['positionTriggerTypes'])
                assert params['sl_type'].metavar == choices(*metadata['positionTriggerTypes'])
            if model in (m.GetOrder, s.PlaceOrder, dm.PlaceOrder):
                capability = 'orderClientLookup' if model is m.GetOrder else 'orderClientInput'
                assert ('client_id' in flags) == metadata[capability]
            if model in (dm.GetAlgoOrder, s.GetAlgoOrder):
                assert ('algo_client_id' in flags) == metadata['algoClientLookup']


def test_option_help(capsys: pytest.CaptureFixture[str]) -> None:
    for venue in ('gate', 'okx'):
        with pytest.raises(SystemExit) as exc:
            run(f'--venue {venue} --product option trade place-order --help', '')
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert '--position-mode <one-way>' in out
        assert '[default: hedge]' not in out
        if venue == 'gate':
            assert '--margin-mode <native>' in out
            assert '--time-in-force <gtc|ioc>' in out
            assert 'fok' not in out
        else:
            assert '--order-type <limit>' in out
            assert '--reduce-only' not in out


@pytest.mark.parametrize(
    ('product', 'symbol'), [('coin_perpetual', 'BTC-USD'), ('coin_futures', 'BTC991225')]
)
def test_protection_metadata(product: str, symbol: str, capsys: pytest.CaptureFixture[str]) -> None:
    prefix = f'--venue htx --product {product} '
    assert run(prefix + 'capabilities', '') == 0
    caps = json.loads(capsys.readouterr().out)['venues']['htx']
    assert caps['attachedLimitRequired']
    assert caps['positionLimitRequired']
    assert caps['positionTriggerTypes'] == ['last']
    common = f' --symbol {symbol} --margin-mode native --quantity 2 --unit contract --position-side long --tp 5500'
    for op in ('place-order', 'place-algo-order'):
        with pytest.raises(SystemExit) as exc:
            run(prefix + 'trade ' + op + ' --help', '')
        assert exc.value.code == 0
        help_text = capsys.readouterr().out
        assert '指定相应触发价时必填' in help_text
        cmd = prefix + 'trade ' + op + common
        if op == 'place-order':
            cmd += ' --side buy --order-type limit --price 5100'
        else:
            assert '--tp-type <last>' in help_text
            assert run(cmd + ' --tp-type mark --tp-limit 5490', '') == 3
            assert (
                json.loads(capsys.readouterr().out)['error']['capability']
                == 'position_trigger_types'
            )
        assert run(cmd, '') == 3
        result = json.loads(capsys.readouterr().out)
        assert result['error']['capability'] == (
            'attached_limit_required' if op == 'place-order' else 'position_limit_required'
        )
        assert run(cmd + ' --tp-limit 5490', '') == 0
        assert json.loads(capsys.readouterr().out)['nativeOrder']['tp_order_price_type'] == 'limit'


@pytest.mark.parametrize(
    ('product', 'symbol'),
    [
        ('usdt_perpetual', 'XBTUSDTM'),
        ('usdc_perpetual', 'XBTUSDCM'),
        ('coin_perpetual', 'XBTUSDM'),
        ('coin_futures', 'XBTMZ99'),
    ],
)
def test_shared_trigger(product: str, symbol: str, capsys: pytest.CaptureFixture[str]) -> None:
    prefix = f'--venue kucoin --product {product} '
    assert run(prefix + 'capabilities', '') == 0
    assert json.loads(capsys.readouterr().out)['venues']['kucoin']['sharedAttachedTrigger']
    cmd = (
        prefix
        + f'trade place-order --symbol {symbol} --order-type limit --price 5100 --side buy --leverage 2 --position-side long --margin-mode cross --unit contract --quantity 2 --tp 5500 --sl 4600 --tp-type mark'
    )
    assert run(cmd, '') == 3
    assert json.loads(capsys.readouterr().out)['error']['capability'] == 'shared_attached_trigger'
    assert run(cmd + ' --sl-type mark', '') == 0
    assert json.loads(capsys.readouterr().out)['nativeOrder']['stopPriceType'] == 'MP'
