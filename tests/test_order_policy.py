import json
from typing import TYPE_CHECKING

import pytest

from votli.exchanges.bitget import trade as bg
from votli.exchanges.bybit import trade as by
from votli.exchanges.gate import trade as gt
from votli.products.derivatives import models as dm
from votli.products.derivatives.orders import legs

from tests.fixtures.public import SYMBOLS
from tests.helpers import PERPETUAL_ADAPTERS, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core import models as m


def command(venue: str, op: str = 'place-order') -> str:
    unit = PERPETUAL_ADAPTERS[venue].capabilities.native_unit.value
    return f'--venue {venue} trade {op} --symbol {SYMBOLS[venue]} --side buy --position-side long --margin-mode cross --unit {unit} '


@pytest.mark.parametrize('venue', list(SYMBOLS))
@pytest.mark.parametrize('batch', [True, False])
def test_maker(venue: str, capsys: pytest.CaptureFixture[str], wire: Mock, *, batch: bool) -> None:
    cmd = (
        command(venue, 'place-batch-orders') + '--order 99 1 --order 100 2'
        if batch
        else command(venue) + '--quantity 1 --order-type limit --price 100'
    )
    assert PERPETUAL_ADAPTERS[venue].capabilities.post_only
    assert run(cmd + ' --post-only', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['postOnly'] is True
    orders = result['orders'] if batch else [result['order']]
    assert len(orders) == (2 if batch else 1)
    if venue == 'okx':
        assert all(d['ordType'] == 'post_only' for d in orders)
    if venue == 'binance':
        assert all(d['timeInForce'] == 'GTX' and 'selfTradePreventionMode' not in d for d in orders)
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize('venue', list(SYMBOLS))
def test_maker_requires_limit(venue: str, wire: Mock) -> None:
    with pytest.raises(SystemExit, match='2'):
        run(command(venue) + '--quantity 1 --order-type market --post-only')
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_ladder(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            command('okx', 'place-ladder')
            + '--start 90 --end 100 --quantity 3 --count 2 --lot 1 --post-only',
            '',
        )
        == 0
    )
    assert [o['ordType'] for o in json.loads(capsys.readouterr().out)['orders']] == [
        'post_only'
    ] * 2


def test_native_policy() -> None:
    req = dm.PlaceBatchOrders(
        symbol='BTCUSDT',
        position_side='long',
        margin_mode='cross',
        side='buy',
        order=(('100', '1'), ('99', '2')),
        post_only=True,
    )
    for item in legs(req, lambda: 'client'):
        assert bg.order(req, item)['force'] == 'post_only'
        assert by.order(req, item)['timeInForce'] == 'PostOnly'
        assert gt.order(req, item)['tif'] == 'poc'


@pytest.mark.parametrize('venue', list(SYMBOLS))
@pytest.mark.parametrize('policy', ['gtc', 'fok', 'ioc'])
def test_tif_preview(venue: str, policy: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert policy in PERPETUAL_ADAPTERS[venue].capabilities.time_in_force
    cmd = (
        command(venue, 'place-batch-orders')
        + '--order 99 1 --order 100 2 --time-in-force '
        + policy
    )
    assert run(cmd, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['timeInForce'] == policy
    for order in data['orders']:
        if venue == 'okx':
            assert order['ordType'] == ('limit' if policy == 'gtc' else policy)
        elif venue == 'binance':
            assert order['timeInForce'] == policy.upper()
            assert ('selfTradePreventionMode' in order) == (policy != 'fok')


@pytest.mark.parametrize('policy', ['gtc', 'fok', 'ioc'])
def test_native_tif(policy: m.TimeInForce) -> None:
    req = dm.PlaceOrder(
        symbol='BTCUSDT',
        position_side='short',
        margin_mode='cross',
        side='buy',
        order_type='limit',
        price='99',
        quantity='1',
        time_in_force=policy,
    )
    item = legs(req, lambda: 'cl1')[0]
    assert bg.order(req, item)['force'] == policy
    assert by.order(req, item)['timeInForce'] == policy.upper()
    assert gt.order(req, item)['tif'] == policy


@pytest.mark.parametrize(
    'flags',
    [
        'market --time-in-force gtc',
        'limit --price 100 --time-in-force fok --post-only',
        'limit --price 100 --time-in-force DAY',
    ],
)
def test_bad_policy(wire: Mock, flags: str) -> None:
    with pytest.raises(SystemExit, match='2'):
        run(command('okx') + '--quantity 1 --order-type ' + flags)
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    ('venue', 'hedge_via'),
    [
        ('okx', 'position-side'),
        ('binance', 'position-side'),
        ('bybit', 'flag'),
        ('gate', 'flag'),
        ('bitget', 'trade-side'),
    ],
)
@pytest.mark.parametrize('mode', ['hedge', 'one-way'])
def test_reduction(
    venue: str, hedge_via: str, mode: str, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    assert PERPETUAL_ADAPTERS[venue].capabilities.reduce_only
    cmd = command(venue) + '--order-type market --quantity 1 --reduce-only --position-mode ' + mode
    with pytest.raises(SystemExit, match='2'):
        run(cmd)
    capsys.readouterr()
    assert run(cmd.replace('--side buy', '--side sell'), '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['effect'] == 'close'
    assert data['reduceOnlyRequested'] is True
    assert data['reduceOnlyVia'] == ('flag' if mode == 'one-way' else hedge_via)
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    ('venue', 'options'),
    [
        ('binance', '--tp 110 --tp-limit 109'),
        ('gate', '--tp 110 --tp-limit 109'),
        ('bitget', '--tp 110 --tp-type mark'),
        ('gate', '--tp 110 --tp-type mark'),
    ],
)
def test_no_fallback(venue: str, options: str, wire: Mock) -> None:
    assert run(command(venue) + '--quantity 1 --order-type market ' + options) == 3
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'options',
    [
        '--tp-limit 98',
        '--sl 95 --tp-type last',
        '--tp 120 --tp-limit 0',
        '--tp-pct 10 --trigger-type last --tp-limit 100',
    ],
)
def test_orphan_limit(options: str, wire: Mock) -> None:
    with pytest.raises(SystemExit):
        run(command('okx') + '--quantity 1 --order-type market ' + options)
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()
