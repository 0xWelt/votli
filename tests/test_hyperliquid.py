"""Synthetic mainnet-shaped data. Spot pair slots may have gaps."""

import asyncio
import json

import pytest

from votli import create_exchange
from votli.exchanges.hyperliquid import market

from tests.helpers import run
from tests.rest_helpers import Wire


PERP = '--venue hyperliquid --product usdc_perpetual '
CASH = '--venue hyperliquid --product spot '
BTC = {'name': 'BTC', 'szDecimals': 5}
META = {
    'collateralToken': 0,
    'universe': [
        BTC,
        {'name': 'OLD', 'szDecimals': 1, 'isDelisted': True},
        {'name': 'kTEST', 'szDecimals': 0},
    ],
}
PAIR = {'name': '@107', 'index': 107, 'tokens': [150, 0]}
TOKENS = [
    {'name': 'HYPE', 'index': 150, 'szDecimals': 2},
    {'name': 'USDC', 'index': 0, 'szDecimals': 8},
    {'name': 'PURR', 'index': 1, 'szDecimals': 0},
]
SPOT = {'tokens': TOKENS, 'universe': [PAIR, {'name': 'PURR/USDC', 'index': 0, 'tokens': [1, 0]}]}
CTX = {'markPx': '13.34', 'midPx': '13.33', 'openInterest': '901.1', 'funding': '-0.00013'}
LEVEL = {'px': '110.01', 'sz': '0.4', 'n': 1}
BOOK = {
    'coin': '@107',
    'time': 1777777777777,
    'levels': [[LEVEL, LEVEL | {'px': '110'}], [LEVEL | {'px': '110.02'}]],
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def test_sparse_symbol_and_contract_ids(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(SPOT, META, SPOT, META)

    async def check() -> None:
        async with (
            create_exchange('hyperliquid', product='spot') as cash,
            create_exchange('hyperliquid', product='usdc_perpetual') as perp,
        ):
            entry = await cash.market.get_instrument('@107')
            assert (entry.product, entry.symbol, entry.base, entry.quote) == (
                'spot',
                '@107',
                'HYPE',
                'USDC',
            )
            assert (entry.asset_id, entry.pair_index, entry.base_token, entry.quote_token) == (
                10107,
                107,
                150,
                0,
            )
            assert entry.max_price_decimals == 6
            older = await perp.market.get_instrument('kTEST')
            assert older.asset_id == 2
            assert older.settle == 'USDC'
            assert older.max_price_decimals == 6

    asyncio.run(check())
    assert run(CASH + 'market get-instruments --base purr', '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['asset_id'] == 10000
    assert run(PERP + 'market get-instruments', '') == 0
    assert [i['asset_id'] for i in json.loads(capsys.readouterr().out)['data']] == [0, 2]
    assert [api.body(i)['type'] for i in range(4)] == ['spotMeta', 'meta'] * 2
    for method, url, headers, _ in api.calls:
        assert method == 'POST'
        assert url == 'https://api.hyperliquid.xyz/info'
        assert headers == {'Accept': 'application/json', 'Content-Type': 'application/json'}


@pytest.mark.parametrize(
    'data',
    [
        SPOT | {'tokens': TOKENS[:1]},
        SPOT | {'tokens': [*TOKENS, TOKENS[1]]},
        SPOT | {'universe': [PAIR, PAIR]},
        SPOT | {'universe': [PAIR | {'index': 150}]},
        SPOT | {'universe': [PAIR | {'tokens': [0, 0]}]},
        SPOT | {'universe': [PAIR | {'tokens': [0, True]}]},
        SPOT | {'universe': [PAIR | {'tokens': [0]}]},
        SPOT | {'universe': [PAIR | {'name': 'HYPE/USDC'}]},
    ],
)
def test_bad_metadata(data: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r'token|Duplicate|pair|unsigned'):
        market.catalog(data, cash=True)


def test_quotes(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply([SPOT, [None] * 107 + [CTX | {'coin': '@107'}]], *([[META, [CTX, None, None]]] * 3))
    assert run(CASH + 'market get-ticker --symbol @107', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['markPx'] == '13.34'
    assert result['midPx'] == '13.33'
    assert 'last' not in result
    assert 'funding' not in result
    for op, field in (
        ('get-mark-price', 'markPx'),
        ('get-funding-rate', 'funding'),
        ('get-open-interest', 'openInterest'),
    ):
        assert run(PERP + 'market ' + op + ' --symbol BTC', '') == 0
        assert json.loads(capsys.readouterr().out)[field] == CTX[field]


@pytest.mark.parametrize(
    ('prefix', 'command', 'data'),
    [
        (CASH, 'get-ticker --symbol @107', [SPOT, [CTX | {'coin': '@107'}]]),
        (CASH, 'get-ticker --symbol @107', [SPOT, [None] * 107 + [CTX | {'coin': '@106'}]]),
        (PERP, 'get-ticker --symbol BTC', [META, [CTX]]),
        (PERP, 'get-ticker --symbol OLD', [META, [CTX, CTX, CTX]]),
        (PERP, 'get-funding-rate --symbol BTC', [META, [{'markPx': '1'}, None, None]]),
        (PERP, 'get-instrument --symbol BTC', META | {'collateralToken': 2}),
        (PERP, 'get-instrument --symbol BTC', META | {'universe': [BTC, BTC]}),
        (CASH, 'get-instrument --symbol HYPE', SPOT),
        (PERP, 'get-instrument --symbol @107', META),
        (PERP, 'get-instrument --symbol KTEST', META),
    ],
)
def test_mismatch(api: Wire, prefix: str, command: str, data: object) -> None:
    api.reply(data)
    assert run(prefix + 'market ' + command, '') == 1
    assert len(api.calls) == 1


def test_book(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(SPOT, BOOK)
    assert run(CASH + 'market get-order-book --symbol @107 --limit 1', '') == 0
    assert api.body() == {'type': 'l2Book', 'coin': '@107'}
    book = json.loads(capsys.readouterr().out)
    assert book['bids'] == [{'price': '110.01', 'quantity': '0.4'}]
    assert book['timestamp'] == BOOK['time']
    assert book['assetId'] == 10107


@pytest.mark.parametrize(
    'bad',
    [
        {'coin': 'BTC'},
        {'levels': [[LEVEL]]},
        {'levels': [[LEVEL, LEVEL], []]},
        {'levels': [[LEVEL] * 21, []]},
    ],
)
def test_book_rejects_inconsistent_data(api: Wire, bad: dict[str, object]) -> None:
    api.reply(SPOT, BOOK | bad)
    assert run(CASH + 'market get-order-book --symbol @107', '') == 1


def test_unsupported(api: Wire) -> None:
    assert run(CASH + 'market get-funding-rate --symbol @107', '') == 3
    assert run(CASH + 'market get-order-book --symbol @107 --limit 21', '') == 1
    assert run('--venue hyperliquid status', '') == 3
    assert run('--venue hyperliquid market get-ticker --symbol BTC', '') == 3
    assert not api.calls
