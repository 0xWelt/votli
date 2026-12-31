import json
from typing import TYPE_CHECKING

import pytest

from votli import VENUES
from votli import models as m
from votli.cex.bitget import trade as bg
from votli.cex.bybit import trade as by
from votli.cex.gate import trade as gt
from votli.cex.orders import legs

from tests.helpers import run
from tests.public import SYMBOLS


if TYPE_CHECKING:
    from unittest.mock import Mock


def command(venue: str, op: str = 'place-order') -> str:
    unit = VENUES[venue].capabilities.native_unit.value
    return f'--venue {venue} trade {op} --symbol {SYMBOLS[venue]} --side buy --position-side long --margin-mode cross --unit {unit} '


@pytest.mark.parametrize('venue', list(VENUES))
@pytest.mark.parametrize('batch', [True, False])
def test_maker(venue: str, capsys: pytest.CaptureFixture[str], wire: Mock, *, batch: bool) -> None:
    cmd = (
        command(venue, 'place-batch-orders') + '--order 99 1 --order 100 2'
        if batch
        else command(venue) + '--quantity 1 --order-type limit --price 100'
    )
    assert VENUES[venue].capabilities.post_only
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


@pytest.mark.parametrize('venue', list(VENUES))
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
    req = m.PlaceBatchOrders(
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
