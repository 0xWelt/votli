"""Assert native bounds on every time-selectable derivative archive."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from votli import PRODUCTS
from votli.core import models as m

from tests.fixtures import (
    bitget,
    bybit,
    delivery,
    htx,
    inverse,
    kucoin,
    mexc,
    options,
    public,
    usdc,
)
from tests.helpers import run
from tests.rest_helpers import Wire


DAY = 86_400_000
END = 1_800_000_000_012
START = END - 8645
WINDOW = f' --start-time {START} --end-time {END}'
SYMBOLS = {
    'usdt_perpetual': public.SYMBOLS
    | {'htx': 'BTC-USDT', 'mexc': 'BTC_USDT', 'kucoin': 'XBTUSDTM'},
    'usdc_perpetual': {
        'binance': 'BTCUSDC',
        'bybit': 'BTCPERP',
        'bitget': 'BTCPERP',
        'mexc': 'BTC_USDC',
        'kucoin': 'XBTUSDCM',
    },
    'coin_perpetual': inverse.SYMBOLS,
    **delivery.SYMBOLS,
    'option': options.SYMBOLS,
}
HOSTS = inverse.HOSTS | usdc.HOSTS
PARAMS = {
    'okx': ('begin', 'end'),
    'kucoin': ('startAt', 'endAt'),
    'htx': ('start_time', 'end_time'),
    'mexc': ('start_time', 'end_time'),
    'gate': ('from', 'to'),
}


def reply(venue: str, product: str, kind: str) -> object:
    if venue == 'bybit':
        category = (
            'inverse'
            if product.startswith('coin_')
            else 'option'
            if product == 'option'
            else 'linear'
        )
        return bybit.reply({'category': category, 'list': [], 'nextPageCursor': ''})
    return {
        'okx': {'code': '0', 'data': []},
        'binance': [],
        'mexc': mexc.good([]),
        'htx': htx.v5([]),
        'gate': [],
        'bitget': bitget.reply({'entrustedList' if kind == 'order' else 'fillList': []}),
        'kucoin': kucoin.good(
            {'items': [], 'totalNum': 0, 'currentPage': 1, 'pageSize': 50, 'totalPage': 0}
        ),
    }[venue]


@pytest.fixture(autouse=True)
def freeze(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('time.time_ns', lambda: (END + 2 * DAY) * 1_000_000)


@pytest.mark.parametrize(('product', 'venue'), [(p, v) for p, vs in SYMBOLS.items() for v in vs])
@pytest.mark.parametrize('kind', ['order', 'fill'])
def test_trade_archive(
    kind: str,
    product: str,
    venue: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    symbol = SYMBOLS[product][venue]
    host = (
        options.HOSTS
        if product == 'option'
        else inverse.HOSTS
        if product.startswith('coin_')
        else HOSTS
    )
    api = Wire(monkeypatch, venue, host[venue])
    flags = PRODUCTS[product][venue].capabilities
    cmd = f'--venue {venue} --product {product} trade get-{kind}-history --symbol {symbol}' + WINDOW
    model = m.GetOrderHistory if kind == 'order' else m.GetFillHistory
    enabled = symbol != delivery.GATE
    assert flags.visible(model, 'start_time') == enabled
    assert flags.visible(model, 'end_time') == enabled
    if not enabled:
        assert run(cmd, '') == 3
        assert not api.calls
        return
    api.login()
    calls = 2 if kind == 'order' and venue == 'htx' and product == 'usdt_perpetual' else 1
    api.reply(*[reply(venue, product, kind)] * calls)
    assert run(cmd + ' --export-dir .', '') == 0
    result = json.loads(Path(json.loads(capsys.readouterr().out)['file']).read_text())
    assert (result['startMs'], result['endMs']) == (START, END)
    assert result['data'] == []
    assert len(api.calls) == calls
    if venue == 'htx' and product.startswith('coin_'):
        assert api.body()['start_time'] == START
        assert api.body()['end_time'] == END - 1
        return
    low, high = PARAMS.get(venue, ('startTime', 'endTime'))
    lo, hi = START, END - 1
    if venue == 'gate':
        lo = START // 1000
        hi = (END - 1) // 1000 if product == 'option' else (END + 999) // 1000
    for index in range(calls):
        assert api.params(index)[low] == [str(lo)]
        assert api.params(index)[high] == [str(hi)]


@pytest.mark.parametrize(
    ('venue', 'product', 'days'),
    [('binance', 'option', 5), ('htx', 'usdt_perpetual', 2), ('bybit', 'usdc_perpetual', 7)],
)
def test_overlong_order_window(
    monkeypatch: pytest.MonkeyPatch, venue: str, product: str, days: int
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    symbol = SYMBOLS[product][venue]
    cmd = f'--venue {venue} --product {product} trade get-order-history --symbol {symbol}'
    with pytest.raises(SystemExit) as result:
        run(cmd + f' --start-time {END - days * DAY - 1} --end-time {END}', '')
    assert result.value.code == 2
    assert not api.calls


def test_gate_fill_timestamp_filter(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'gate', HOSTS['gate'])
    api.login()
    api.reply(
        [
            {'id': 1, 'contract': 'ETH_USDT', 'create_time_ms': START - 1},
            {'id': 2, 'contract': 'ETH_USDT', 'create_time_ms': START},
            {'id': 3, 'contract': 'ETH_USDT', 'create_time': str((END - 1) / 1000)},
            {'id': 4, 'contract': 'ETH_USDT', 'create_time': str(END / 1000)},
        ]
    )
    assert run('--venue gate trade get-fill-history --symbol ETH_USDT' + WINDOW, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 2
    assert [i['createdMs'] for i in result['data']] == [START, END - 1]


def test_okx_cursor_is_not_timestamp(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'okx', HOSTS['okx'])
    api.login()
    monkeypatch.setattr('votli.exchanges.okx.history.sleep', AsyncMock())
    symbol = public.SYMBOLS['okx']
    rows = [
        {'instId': symbol, 'billId': str(10**17 + i), 'ts': str(START), 'fillTime': str(START - 1)}
        for i in range(100, 0, -1)
    ]
    api.reply({'code': '0', 'data': rows}, {'code': '0', 'data': []})
    assert run('trade get-fill-history --symbol ' + symbol + WINDOW, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 100
    assert result['windowField'] == 'ts'
    assert 'after' not in api.params(0)
    assert api.params(1)['after'] == [str(10**17 + 1)]
    assert api.params(1)['end'] == [str(END - 1)]


@pytest.mark.parametrize(
    ('venue', 'response'),
    [
        (
            'okx',
            {
                'code': '0',
                'data': [{'instId': public.SYMBOLS['okx'], 'billId': '12', 'ts': str(END)}],
            },
        ),
        (
            'bitget',
            bitget.reply(
                {'fillList': [{'symbol': 'BTCUSDT', 'tradeId': 'abc', 'cTime': str(END)}]}
            ),
        ),
        (
            'bybit',
            bybit.reply(
                {
                    'category': 'linear',
                    'nextPageCursor': '',
                    'list': [{'symbol': 'BTCUSDT', 'execId': 'abc', 'execTime': str(START - 1)}],
                }
            ),
        ),
    ],
)
def test_bad_fill_does_not_export(
    monkeypatch: pytest.MonkeyPatch, venue: str, response: object
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    api.login()
    api.reply(response)
    assert (
        run(
            f'--venue {venue} trade get-fill-history --symbol {public.SYMBOLS[venue]}'
            + WINDOW
            + ' --export-dir .',
            '',
        )
        == 1
    )
    assert not list(Path.cwd().glob('vt-*.json'))


@pytest.mark.parametrize('venue', ['binance', 'okx', 'kucoin'])
def test_expired_fills(monkeypatch: pytest.MonkeyPatch, venue: str) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    symbol = SYMBOLS['usdt_perpetual'][venue]
    end = END - 96 * DAY
    with pytest.raises(SystemExit) as result:
        run(
            f'--venue {venue} trade get-fill-history --symbol {symbol} --start-time {end - 1} --end-time {end}',
            '',
        )
    assert result.value.code == 2
    assert not api.calls
