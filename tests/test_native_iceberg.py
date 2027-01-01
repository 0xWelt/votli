"""One Bybit fixed-price strategy, no local slicing."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures import bybit as by
from tests.fixtures import spot
from tests.fixtures import strategy as f
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

BASE = ' --venue bybit trade place-iceberg-order --side buy --symbol BTCUSDT --price 90000 --unit base --quantity 2'
CASH = '--product spot' + BASE
PERP = BASE + ' --position-mode hedge --position-side long --margin-mode cross'
OPEN = by.reply({'list': [], 'nextCursor': ''})
KEY = by.reply({'readOnly': 0, 'permissions': {'Spot': ['SpotTrade']}})
INFO = spot.product('bybit')
ACK = by.reply({'strategyId': f.BYID, 'result': None})
PARENT = f.BY | {'strategyType': 'iceberg', 'limitPrice': '90000'}


@pytest.mark.parametrize(
    ('mode', 'field', 'value'),
    [('--order-count 4', 'orderCount', 4), ('--sub-size 0.5', 'subSize', '0.5')],
)
def test_spot(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    field: str,
    value: object,
) -> None:
    api = f.wire(monkeypatch, 'bybit')
    api.reply(INFO, KEY, OPEN, OPEN, OPEN, INFO, ACK, f.by(PARENT | {'category': 'UTA_SPOT'}))
    assert run(CASH + ' ' + mode) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['makerOnlyGuaranteed'] is False
    assert result['pricing'] == 'fixed'
    assert result['parent']['limitPrice'] == '90000'
    assert result['lookup'].endswith('--strategy-id ' + f.BYID)
    assert api.body(-2) == {
        'category': 'UTA_SPOT',
        'symbol': 'BTCUSDT',
        'side': 'Buy',
        'strategyType': 'iceberg',
        'limitPrice': '90000',
        field: value,
        'leverageType': 0,
        'size': '2',
    }
    assert [api.params(i)['status'] for i in (2, 3, 4)] == [['2'], ['5'], ['6']]
    assert len([v for v in api.calls if v[0] == 'POST']) == 1


@pytest.mark.parametrize(
    'reply',
    [
        OPEN | {'result': {'list': [], 'nextCursor': 'truncated'}},
        f.by(PARENT | {'category': 'UTA_SPOT'}),
    ],
)
def test_block_occupied(monkeypatch: pytest.MonkeyPatch, reply: Row) -> None:
    api = f.wire(monkeypatch, 'bybit')
    api.reply(INFO, KEY, reply)
    assert run(CASH + ' --sub-size 0.01') == 1
    assert len(api.calls) == 3
    assert all(r[0] == 'GET' for r in api.calls)


@pytest.mark.parametrize(
    'suffix',
    [
        '',
        ' --order-count 0',
        ' --order-count 201',
        ' --sub-size 2.1',
        ' --sub-size 0.001',
        ' --order-count 2 --sub-size 1',
    ],
)
def test_bad_split(monkeypatch: pytest.MonkeyPatch, suffix: str) -> None:
    api = f.wire(monkeypatch, 'bybit')
    with pytest.raises(SystemExit) as err:
        run(CASH + suffix, '')
    assert err.value.code == 2
    assert not api.calls


@pytest.mark.parametrize(
    ('qty', 'param'),
    [
        ('2', '--sub-size 0.1001'),
        ('24', '--order-count 2'),
        ('1001', '--order-count 200'),
        ('0.01', '--order-count 11'),
    ],
)
def test_lot(monkeypatch: pytest.MonkeyPatch, qty: str, param: str) -> None:
    api = f.wire(monkeypatch, 'bybit')
    api.reply(INFO)
    assert run(CASH.replace('quantity 2', 'quantity ' + qty) + ' ' + param, '--check') == 1
    assert len(api.calls) == 1


@pytest.mark.parametrize('price', ['90000', '80000', None])
def test_contract(monkeypatch: pytest.MonkeyPatch, price: str | None) -> None:
    api = f.wire(monkeypatch, 'bybit')
    info = by.page(by.PRODUCT)
    position: Row = {
        'positionIdx': 1,
        'positionStatus': 'Normal',
        'symbol': 'BTCUSDT',
        'size': '0',
        'isReduceOnly': False,
    }
    api.reply(
        info,
        by.reply(by.KEY),
        OPEN,
        OPEN,
        OPEN,
        by.reply({'marginMode': 'REGULAR_MARGIN'}),
        by.page(position),
        info,
        ACK,
        f.by(PARENT | {'reduceOnly': False, 'limitPrice': price}),
    )
    assert run(PERP + ' --order-count 4') == (0 if price == '90000' else 6)
    assert api.body(-2)['positionIdx'] == 1
    assert 'postOnly' not in api.body(-2)
    assert len([v for v in api.calls if v[0] == 'POST']) == 1


def test_python(monkeypatch: pytest.MonkeyPatch) -> None:
    api = f.wire(monkeypatch, 'bybit')

    async def invoke() -> None:
        async with create_exchange('bybit', product='usdc_perpetual') as ex:
            r = await ex.trade.place_iceberg_order(
                symbol='BTCPERP',
                side='sell',
                position_mode='one-way',
                margin_mode='cross',
                position_side='long',
                quantity='2',
                unit='base',
                price='90000',
                order_count=3,
            )
            data = r.final['order']
            assert isinstance(data, dict)
            assert data['reduceOnly'] is True
            assert data['category'] == 'UTA_USDC'

    asyncio.run(invoke())
    assert not api.calls
