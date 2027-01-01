"""HIP-4 uses the same account window as the user's other HyperCore products."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures.hyperliquid import ARG, FILL, ORDER, USER
from tests.fixtures.hyperliquid_outcomes import ASSET, COIN, META, PREFIX, SIDE, SPEC
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from pathlib import Path

    from votli.core.values import Row

START = 1777777777777
ORDERS = PREFIX + 'trade get-order-history' + ARG + SIDE
FILLS = (
    PREFIX + 'trade get-fill-history' + ARG + SIDE + f' --start-time {START} --end-time {START + 2}'
)
SETTLED = {'spec': SPEC, 'settleFraction': '0.5'}
LEG = FILL | {'coin': COIN, 'asset': ASSET, 'px': '0.52'}
RECORD = ORDER | {'coin': COIN, 'asset': ASSET, 'limitPx': '0.55'}
REPORT = {'order': RECORD, 'status': 'canceled', 'statusTimestamp': START + 1}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def test_settled_order(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        SETTLED,
        [
            {'order': {'coin': '#950', 'asset': ASSET - 1}},
            {'order': {'coin': '+951'}},
            {'order': {'coin': 'BTC', 'asset': None}},
            REPORT,
        ],
    )
    assert run(ORDERS, '') == 0
    page = json.loads(capsys.readouterr().out)
    assert api.body(0) == {'type': 'settledOutcome', 'outcome': 95}
    assert api.body() == {'type': 'historicalOrders', 'user': USER}
    assert page['outcomeSettled']
    assert (page['instId'], page['label'], page['sideIndex'], page['coin'], page['assetId']) == (
        '95',
        'No',
        '1',
        COIN,
        ASSET,
    )
    assert (page['accountWindow'], page['accountCount'], page['count']) == (2000, 4, 1)
    assert page['data'][0]['nativeStatus'] == 'canceled'
    assert page['data'][0]['side'] == 'A'


def test_active_side_export(api: Wire, tmp_path: Path) -> None:
    api.reply(
        None, META, [LEG, LEG | {'tid': 21}, LEG | {'coin': '#950', 'asset': ASSET - 1}, FILL]
    )

    async def get() -> Row:
        async with create_exchange('hyperliquid', product='prediction') as session:
            result = await session.trade.get_fill_history(
                symbol='95',
                outcome='1',
                address=USER,
                start_time=START,
                end_time=START + 2,
                export_dir=str(tmp_path),
            )
            return result.final

    response = asyncio.run(get())
    assert 'data' not in response
    saved = json.loads(next(tmp_path.glob('vt-*.json')).read_text())
    assert not saved['outcomeSettled']
    assert saved['product'] == 'prediction'
    assert saved['coin'] == COIN
    assert saved['sideIndex'] == '1'
    assert saved['accountWindow'] == 10000
    assert [r['tradeId'] for r in saved['data']] == ['20', '21']
    assert api.body(1) == {'type': 'outcomeMeta'}
    assert api.body() == {
        'type': 'userFillsByTime',
        'user': USER,
        'startTime': START,
        'endTime': START + 1,
        'aggregateByTime': False,
    }


@pytest.mark.parametrize(
    ('cmd', 'bad'),
    [
        (ORDERS, REPORT | {'order': RECORD | {'user': 'wrong'}}),
        (ORDERS, REPORT | {'asset': ASSET - 1}),
        (ORDERS, REPORT | {'order': RECORD | {'asset': None}}),
        (ORDERS, REPORT | {'order': RECORD | {'asset': ASSET - 1}}),
        (FILLS, LEG | {'coin': '#950'}),
        (FILLS, LEG | {'asset': ASSET - 1}),
        (FILLS, LEG | {'user': 'wrong'}),
        (FILLS, LEG | {'time': START + 2}),
    ],
)
def test_ambiguous_account_data(api: Wire, cmd: str, bad: Row) -> None:
    api.reply(SETTLED, [bad])
    assert run(cmd, '') == 1
    assert len(api.calls) == 2


def test_unresolved_identity_stops_before_history(api: Wire) -> None:
    with pytest.raises(SystemExit):
        run(ORDERS.replace('--outcome 1', '--outcome 2'), '')
    assert not api.calls
    api.reply(SETTLED | {'spec': SPEC | {'outcome': 98}}, None, {'outcomes': []})
    assert run(ORDERS, '') == 1
    assert run(FILLS, '') == 1
    assert [api.body(k)['type'] for k in range(len(api.calls))] == [
        'settledOutcome',
        'settledOutcome',
        'outcomeMeta',
    ]


def test_boundary_preserves_original_side(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    last = LEG | {'time': START + 1}
    other = [FILL | {'tid': n} for n in range(499)]
    api.reply(SETTLED, [*other, last], [last, last | {'tid': 21}])
    assert run(FILLS, '') == 0
    page = json.loads(capsys.readouterr().out)
    assert page['count'] == 2
    assert page['pages'] == 2
    assert page['accountCount'] == 501
    assert api.body()['startTime'] == START + 1
