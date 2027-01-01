"""HIP-4 shares HyperCore, but questions, outcomes, coins and assets are distinct."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.exchanges.hyperliquid import outcomes

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_hyperliquid import BOOK


if TYPE_CHECKING:
    from votli.core.values import Row

PREFIX = '--venue hyperliquid --product prediction '
MARKET = PREFIX + 'market '
KEY = ' --symbol 95'
SIDE = KEY + ' --outcome 1'
ASSET = 100000951
COIN = '#951'
SPEC: Row = {
    'outcome': 95,
    'name': 'Recurring',
    'description': 'class:priceBinary|expiry:20270101-0600|underlying:BTC',
    'sideSpecs': [{'name': 'Yes'}, {'name': 'No'}],
    'quoteToken': 'USDC',
}
OTHER = SPEC | {'outcome': 98, 'name': 'Recurring Fallback'}
EVENT: Row = {
    'question': 5,
    'name': 'Example',
    'description': 'Test',
    'namedOutcomes': [95],
    'fallbackOutcome': 98,
    'settledNamedOutcomes': [],
}
META: Row = {'outcomes': [SPEC, OTHER], 'questions': [EVENT]}
TEMPLATE = {'id': 'contest', 'name': '{first} vs {second}', 'description': 'Who wins at {time}?'}
SOCCER = SPEC | {
    'name': 'template:contest',
    'description': 'first:ABC|second:XYZ|time:20300101-1200',
    'sideSpecs': [{'name': 'template:{first}'}, {'name': 'template:{second}'}],
}
LEVEL = {'px': '0.5111', 'sz': '15.0', 'n': 1}
DEPTH = BOOK | {'coin': COIN, 'levels': [[LEVEL], [LEVEL | {'px': '0.52'}]]}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def test_identity(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, META, META, META)
    assert run(MARKET + 'get-events', '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['eventId'] == '5'
    assert run(MARKET + 'get-event --event-id 5', '') == 0
    event = json.loads(capsys.readouterr().out)
    assert event['named'] == ['95']
    assert event['fallback'] == '98'
    assert run(MARKET + 'get-instruments --event-id 5 --search btc', '') == 0
    assert all(v['event_id'] == '5' for v in json.loads(capsys.readouterr().out)['data'])

    async def check() -> None:
        async with create_exchange('hyperliquid', product='prediction') as exchange:
            info = await exchange.market.get_instrument('95')
            assert info.event_id == '5'
            assert info.outcomes[1].label == 'No'
            assert info.outcomes[1].asset_id == ASSET
            assert info.outcomes[1].coin == COIN
            assert info.outcomes[1].token == '+951'
            assert exchange.product == 'prediction'
            assert exchange.network() == create_exchange('hyperliquid', product='spot').network()

    asyncio.run(check())
    assert all(api.body(i) == {'type': 'outcomeMeta'} for i in range(4))


def test_template(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply({'outcomes': [SOCCER]}, [TEMPLATE])
    assert run(MARKET + 'get-instrument' + KEY, '') == 0
    item = json.loads(capsys.readouterr().out)
    assert item['question'] == 'ABC vs XYZ'
    assert item['rules'] == 'Who wins at 20300101-1200?'
    assert [v['label'] for v in item['outcomes']] == ['ABC', 'XYZ']
    assert api.body() == {'type': 'outcomeTemplates'}


def test_book(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, DEPTH, META, {COIN: '0.5112', '#950': '0.49'}, META, DEPTH | {'coin': '#950'})
    assert run(MARKET + 'get-order-book' + SIDE, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['instId'] == '95'
    assert result['assetId'] == ASSET
    assert result['coin'] == COIN
    assert result['sideIndex'] == '1'
    assert api.body() == {'type': 'l2Book', 'coin': COIN}
    assert run(MARKET + 'get-ticker' + SIDE, '') == 0
    assert json.loads(capsys.readouterr().out)['midPx'] == '0.5112'
    assert run(MARKET + 'get-order-book' + SIDE, '') != 0


def test_resolution(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    settled = {'spec': SPEC, 'settleFraction': '0.25', 'details': 'test'}
    api.reply(
        settled,
        None,
        META,
        None,
        {'outcomes': []},
        settled | {'settleFraction': '1.2'},
        settled | {'spec': OTHER},
    )
    cmd = MARKET + 'get-resolution' + KEY
    assert run(cmd, '') == 0
    assert api.body() == {'type': 'settledOutcome', 'outcome': 95}
    result = json.loads(capsys.readouterr().out)
    assert result['settled']
    assert result['settleFraction'] == '0.25'
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['settled'] is False
    for _ in range(3):
        assert run(cmd, '') != 0


@pytest.mark.parametrize(
    'raw',
    [
        {'outcomes': [SPEC, SPEC]},
        {'outcomes': [SPEC | {'sideSpecs': []}]},
        {'outcomes': [SPEC | {'outcome': True}]},
        META | {'questions': [EVENT, EVENT]},
        META | {'questions': [EVENT | {'fallbackOutcome': 95}]},
        META | {'questions': [EVENT | {'namedOutcomes': [95, 95]}]},
    ],
)
def test_ambiguous(api: Wire, raw: Row) -> None:
    api.reply(raw)
    assert run(MARKET + 'get-instrument' + KEY, '') != 0


@pytest.mark.parametrize(
    ('symbol', 'index'), [('095', '1'), ('95', '2'), ('#950', '0'), ('999999999', '0')]
)
def test_unknown_encoding(symbol: str, index: str) -> None:
    with pytest.raises(ValueError, match=r'side|outcome|order asset'):
        outcomes.encoding(symbol, index)


def test_no_template_evaluation(api: Wire) -> None:
    api.reply({'outcomes': [SOCCER]}, [TEMPLATE | {'name': '{missing}'}])
    assert run(MARKET + 'get-instrument' + KEY, '') != 0
