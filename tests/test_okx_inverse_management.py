"""Validate inverse OKX history, receipts and native protection scopes."""

import json
import time
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from tests.fixtures import amend_batch as amend
from tests.fixtures import close_position as close
from tests.fixtures import delivery as d
from tests.fixtures import inverse as inv
from tests.fixtures import okx as history
from tests.fixtures import okx_algos as algo
from tests.fixtures import okx_ratios as ratio
from tests.fixtures import order_history as ordinary
from tests.fixtures import trailing
from tests.fixtures import triggers as trigger
from tests.helpers import ID, run
from tests.rest_helpers import Wire


class Series:
    def __init__(self, symbol: str):
        self.symbol = symbol
        self.dated = symbol == d.OKX
        self.kind = 'FUTURES' if self.dated else 'SWAP'
        self.product = 'coin_futures' if self.dated else 'coin_perpetual'
        self.spec = d.DATA[symbol] if self.dated else inv.OK
        self.prefix = f'--venue okx --product {self.product} '

    def records(self, items: list[object]) -> list[object]:
        def native(record: dict[str, object]) -> dict[str, object]:
            if record.get('instId') == self.symbol and self.dated:
                if 'instType' in record:
                    record['instType'] = self.kind
                if 'ctVal' in record:
                    record.update(instFamily='BTC-USD', expTime=str(d.DATE))
            return record

        return json.loads(
            json.dumps(items)
            .replace(ID, self.symbol)
            .replace('ANTHROPIC', 'USD')
            .replace('USDT', 'BTC')
            .replace('"linear"', '"inverse"'),
            object_hook=native,
        )


@pytest.fixture(params=['BTC-USD-SWAP', d.OKX])
def series(request: pytest.FixtureRequest) -> Series:
    return Series(request.param)


MODE = {'posMode': 'long_short_mode', 'acctLv': '2'}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'okx', inv.HOSTS['okx'])
    wire.login()
    monkeypatch.setattr('votli.exchanges.okx.order_history.sleep', AsyncMock())
    return wire


@pytest.mark.parametrize(
    ('cmd', 'record'),
    [
        ('trade get-fill-history', {'billId': '11', 'feeCcy': 'OKB'}),
        ('account get-bills', {'billId': '12', 'ccy': 'BTC'}),
        ('account get-position-history', {'uTime': '1800000000000'}),
        ('trade get-order-history', ordinary.ORDER),
        ('trade get-algo-order-history', history.OCO),
    ],
)
def test_archives(
    series: Series,
    api: Wire,
    cmd: str,
    record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    end = history.END if 'algo' in cmd else ordinary.END
    monkeypatch.setattr('votli.products.order_history.recent', lambda: (end - 604800000, end))
    api.reply(
        history.page(
            record | {'instType': series.kind, 'instId': series.symbol, 'settleCcy': 'BTC'}
        )
    )
    if 'algo' in cmd:
        api.reply(*(history.page() for _ in range(8)))
    assert run(series.prefix + cmd + ' --symbol ' + series.symbol, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 1
    assert result['quantityUnit'] == 'contract'
    assert result['settle'] == 'BTC'
    assert not api.queue
    for index in range(len(api.calls)):
        assert api.params(index)['instType'] == [series.kind]
        assert api.params(index)['instId'] == [series.symbol]
    if 'algo' in cmd:
        assert result['data'][0]['orderLookups'] == [
            f'vt --venue okx --product {series.product} trade get-order --symbol {series.symbol} --order-id {key}'
            for key in (34, 35)
        ]


def test_wrong_settlement(series: Series, api: Wire) -> None:
    api.reply(history.page({'instId': series.symbol, 'settleCcy': 'USDT', 'billId': '11'}))
    assert run(series.prefix + 'account get-bills --symbol ' + series.symbol, '') == 1


def test_split_ratio_readback(
    series: Series, api: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    tick = {'instId': series.symbol, 'last': '101', 'ts': str(time.time_ns() // 1_000_000)}
    api.reply(
        history.page(series.spec),
        history.page(MODE),
        history.page(tick),
        history.page(ratio.ACCEPT),
        *series.records(
            [
                history.page(ratio.FILLED),
                history.page(ratio.STOP, ratio.SECOND, ratio.FIRST),
                history.page(),
                history.page(),
            ]
        ),
    )
    assert run(series.prefix + ratio.SPLIT.replace('ANTUSDT', series.symbol)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['protectionStatus'] == 'live'
    for key in ('lookup', 'protectionLookup'):
        assert result[key].startswith('vt ' + series.prefix + 'trade ')
    assert [m for m, _, _, _ in api.calls if m != 'GET'] == ['POST']
    attachments = api.body(3)['attachAlgoOrds']
    assert isinstance(attachments, list)
    assert len(attachments) == 3


@pytest.mark.parametrize('action', ['amend', 'trigger', 'trailing', 'close'])
def test_modify_unknown(
    series: Series, api: Wire, capsys: pytest.CaptureFixture[str], action: str
) -> None:
    if action == 'amend':
        cmd = amend.cmd('okx')
        steps = amend.preflight('okx')
        route = 'amend-batch-orders'
    elif action == 'close':
        cmd = close.command('okx')
        steps = [
            history.page(series.spec),
            *close.config('okx', net=False),
            close.position('okx', net=False),
        ]
        route = 'close-position'
    else:
        prices = trigger.quotes('okx') if action == 'trigger' else trailing.quotes('okx')
        prep = (
            trigger.prepare('okx', close=False) if action == 'trigger' else trailing.prepare('okx')
        )
        cmd = trigger.command('okx') if action == 'trigger' else trailing.command('okx')
        steps = prices + prep + prices
        route = 'order-algo'
    api.reply(*series.records(steps), TimeoutError())
    assert (
        run(
            '--product '
            + series.product
            + ' '
            + cmd.replace(ID, series.symbol).replace('ANTUSDT', series.symbol)
        )
        == 6
    )
    result = json.loads(capsys.readouterr().out)
    assert 'vt ' + series.prefix in str(result)
    assert result['status'] == 'unknown'
    for index, _ in enumerate(api.calls):
        if 'instType' in api.params(index):
            assert api.params(index)['instType'] == [series.kind]
    assert [urlsplit(u).path for m, u, _, _ in api.calls if m != 'GET'] == [
        '/api/v5/trade/' + route
    ]
    assert not api.queue


@pytest.mark.parametrize(
    'cmd',
    [
        algo.OCO,
        algo.EDIT,
        algo.CANCEL,
        'trade place-batch-orders --symbol ANTUSDT --position-side short --side sell --margin-mode cross --order 101 1 --order 102 2',
        'trade amend-order --symbol ANTUSDT --order-id 123 --price 100',
        'trade cancel-order --symbol ANTUSDT --order-ids 1 2',
    ],
)
def test_management_preview(
    series: Series, api: Wire, cmd: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(series.prefix + cmd.replace('ANTUSDT', series.symbol), '') == 0
    result = json.loads(capsys.readouterr().out)
    assert series.symbol in str(result)
    assert result['product'] == series.product
    assert not api.calls


def test_oco_and_detail(series: Series, api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    page = history.page
    tick = {
        'instId': series.symbol,
        'last': '100',
        'markPx': '101',
        'ts': str(time.time_ns() // 1_000_000),
    }
    api.reply(
        page(series.spec),
        page(MODE),
        page(),
        page(),
        page(),
        page(algo.POS | {'instId': series.symbol}),
        page(),
        page(tick),
        page(tick),
        page(algo.ACK),
    )
    assert run(series.prefix + algo.OCO.replace('ANTUSDT', series.symbol)) == 0
    assert api.body()['ordType'] == 'oco'
    assert api.body()['instId'] == series.symbol
    assert api.body()['sz'] == '2'
    capsys.readouterr()
    api.reply(page(algo.CURRENT | {'instId': series.symbol}))
    assert (
        run(series.prefix + 'trade get-algo-order --algo-id 456 --symbol ' + series.symbol, '') == 0
    )
    assert json.loads(capsys.readouterr().out)['product'] == series.product
    assert [m for m, _, _, _ in api.calls if m != 'GET'] == ['POST']


@pytest.mark.parametrize(
    'bad', [{'instType': 'SWAP'}, {'instFamily': 'BTC-USDT'}, {'settleCcy': 'USDT'}]
)
def test_wrong_delivery_book(api: Wire, bad: dict[str, object]) -> None:
    api.reply(history.page({'instId': d.OKX, 'instType': 'FUTURES', 'billId': '42'} | bad))
    assert run(d.prefix(d.OKX) + 'account get-bills --symbol ' + d.OKX, '') == 1


@pytest.mark.parametrize(
    ('native', 'expected'), [('long_short_mode', 'hedge'), ('net_mode', 'one-way')]
)
def test_read_position_mode(
    api: Wire, series: Series, capsys: pytest.CaptureFixture[str], native: str, expected: str
) -> None:
    api.reply(inv.ok({'posMode': native, 'uid': 'hidden'}))
    assert run(series.prefix + 'account get-position-mode', '') == 0
    output = capsys.readouterr().out
    assert 'hidden' not in output
    result = json.loads(output)
    assert result['product'] == series.product
    assert result['scope'] == 'account'
    assert result['data'] == [{'positionMode': expected}]
    ((method, url, headers, body),) = api.calls
    assert method == 'GET'
    assert url.endswith('/api/v5/account/config')
    assert not body
    assert headers['OK-ACCESS-SIGN']


def test_account_scope_only(api: Wire, series: Series) -> None:
    account = series.prefix + 'account '
    assert run(account + 'get-position-mode --symbol ' + series.symbol, '') == 3
    assert run(account + 'set-position-mode --position-mode one-way --scope account', '') == 3
    assert not api.calls
    api.reply(inv.ok({'posMode': 'unknown'}))
    assert run(account + 'get-position-mode', '') == 3
    assert len(api.calls) == 1


def leverage_command(series: Series, margin: str = 'isolated') -> str:
    return (
        series.prefix
        + 'account get-leverage --symbol '
        + series.symbol
        + ' --margin-mode '
        + margin
    )


@pytest.mark.parametrize('margin', ['cross', 'isolated'])
def test_leverage_scope(
    series: Series, api: Wire, capsys: pytest.CaptureFixture[str], margin: str
) -> None:
    item = {'instId': series.symbol, 'mgnMode': margin, 'ccy': ''}
    api.reply(
        inv.ok(series.spec),
        inv.ok(MODE),
        history.page(
            item | {'posSide': 'short', 'lever': '5'},
            item | {'posSide': 'long', 'lever': '3' if margin == 'isolated' else '5'},
        ),
    )
    assert run(leverage_command(series, margin), '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['symbol'] == series.symbol
    assert result['product'] == series.product
    data = result['data'][0]
    assert data['leverageScope'] == (
        'contract_side' if margin == 'isolated' else 'underlying' if series.dated else 'contract'
    )
    assert data['short'] == '5'
    assert data['long'] == ('3' if margin == 'isolated' else '5')
    assert data['settle'] == 'BTC'
    assert data['positionMode'] == 'hedge'
    assert api.params() == {'instId': [series.symbol], 'mgnMode': [margin]}
    assert api.params(0) == {'instId': [series.symbol], 'instType': [series.kind]}
    assert '/account/leverage-info?' in api.calls[-1][1]
    assert all(method == 'GET' for method, *_ in api.calls)


def test_net_leverage(series: Series, api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        inv.ok(series.spec),
        inv.ok({'posMode': 'net_mode', 'acctLv': '4'}),
        inv.ok({'instId': series.symbol, 'mgnMode': 'isolated', 'posSide': 'net', 'lever': '2.5'}),
    )
    assert run(leverage_command(series), '') == 0
    data = json.loads(capsys.readouterr().out)['data'][0]
    assert data['long'] == data['short'] == '2.5'
    assert data['leverageScope'] == 'contract'


@pytest.mark.parametrize('level', ['1', '4', 'other'])
def test_cross_unavailable(series: Series, api: Wire, level: str) -> None:
    api.reply(inv.ok(series.spec), inv.ok({'posMode': 'net_mode', 'acctLv': level}))
    assert run(leverage_command(series, 'cross'), '') == 3
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    'changes',
    [
        {'instId': 'wrong'},
        {'ccy': 'USDT'},
        {'instType': 'OPTION'},
        {'posSide': 'short'},
        {'posSide': 'net'},
        {'mgnMode': 'cross'},
        {'lever': '0'},
    ],
)
def test_inconsistent_leverage(series: Series, api: Wire, changes: dict[str, object]) -> None:
    item = {'instId': series.symbol, 'mgnMode': 'isolated', 'lever': '5'}
    api.reply(
        inv.ok(series.spec),
        inv.ok(MODE),
        history.page(item | {'posSide': 'short'}, item | {'posSide': 'long'} | changes),
    )
    assert run(leverage_command(series), '') == 1


def test_read_only_leverage(series: Series, api: Wire) -> None:
    cmd = leverage_command(series).replace('get-leverage', 'set-leverage')
    assert run(cmd + ' --leverage 10 --position-side long', '') == 3
    assert not api.calls


def capacity(series: Series, margin: str = 'cross') -> str:
    return (
        series.prefix
        + 'account get-max-order-size --symbol '
        + series.symbol
        + ' --margin-mode '
        + margin
    )


@pytest.mark.parametrize('explicit', [False, True])
def test_native_capacity(
    api: Wire, series: Series, capsys: pytest.CaptureFixture[str], *, explicit: bool
) -> None:
    query = {'tdMode': ['isolated'], 'instId': [series.symbol]}
    flags = ''
    if explicit:
        query.update(px=['30000'], leverage=['3'])
        flags = ' --price 30000 --leverage 3'
    api.reply(
        inv.ok(series.spec),
        inv.ok(MODE),
        inv.ok(
            {
                'instId': series.symbol,
                'ccy': 'BTC',
                'maxBuy': '0',
                'maxSell': '37',
                'uid': 'private',
            }
        ),
    )
    assert run(capacity(series, 'isolated') + flags, '') == 0
    output = capsys.readouterr().out
    assert 'private' not in output
    result = json.loads(output)
    assert result['quantityUnit'] == 'contract'
    assert result['estimate']
    row = result['data'][0]
    assert row['maxBuy'] == '0'
    assert row['maxSell'] == '37'
    assert row['positionMode'] == 'hedge'
    assert row['settle'] == 'BTC'
    assert row['priceSource'] == ('provided' if explicit else 'venue_limit')
    assert api.params() == query
    method, url, headers, body = api.calls[-1]
    assert method == 'GET'
    assert not body
    assert '/account/max-size?' in url
    assert headers['OK-ACCESS-SIGN']


def test_capacity_preflight(api: Wire, series: Series) -> None:
    api.reply(inv.ok(series.spec), inv.ok({'acctLv': '4', 'posMode': 'net_mode'}))
    assert run(capacity(series), '') == 3
    assert len(api.calls) == 2
    assert api.calls[-1][1].endswith('/account/config')


@pytest.mark.parametrize(
    'change',
    [
        {'ccy': 'USDT'},
        {'tdMode': 'isolated'},
        {'instType': 'OPTION'},
        {'instId': 'BTC-USDT-SWAP'},
        {'maxBuy': ''},
        {'maxSell': '-5'},
    ],
)
def test_capacity_rejects_mismatch(api: Wire, series: Series, change: dict[str, object]) -> None:
    api.reply(
        inv.ok(series.spec),
        inv.ok(MODE),
        inv.ok({'instId': series.symbol, 'maxBuy': '1', 'maxSell': '2'} | change),
    )
    assert run(capacity(series), '') == 1
