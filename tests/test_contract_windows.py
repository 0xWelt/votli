"""Assert native bounds on every time-selectable derivative archive."""

import json
from pathlib import Path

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


def reply(venue: str, product: str) -> object:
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
        'bitget': bitget.reply({'entrustedList': []}),
        'kucoin': kucoin.good(
            {'items': [], 'totalNum': 0, 'currentPage': 1, 'pageSize': 50, 'totalPage': 0}
        ),
    }[venue]


@pytest.fixture(autouse=True)
def freeze(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('time.time_ns', lambda: (END + 2 * DAY) * 1_000_000)


@pytest.mark.parametrize(('product', 'venue'), [(p, v) for p, vs in SYMBOLS.items() for v in vs])
def test_order_archive(
    product: str, venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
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
    cmd = f'--venue {venue} --product {product} trade get-order-history --symbol {symbol}' + WINDOW
    enabled = symbol != delivery.GATE
    assert flags.visible(m.GetOrderHistory, 'start_time') == enabled
    assert flags.visible(m.GetOrderHistory, 'end_time') == enabled
    if not enabled:
        assert run(cmd, '') == 3
        assert not api.calls
        return
    api.login()
    calls = 2 if venue == 'htx' and product == 'usdt_perpetual' else 1
    api.reply(*[reply(venue, product)] * calls)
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
