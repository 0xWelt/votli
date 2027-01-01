import json

import pytest

from votli.core.models import GetOrderBook
from votli.products.market.book import snapshot

from tests.fixtures import spot as fx
from tests.fixtures.public import SYMBOLS, public
from tests.helpers import run
from tests.rest_helpers import Wire


@pytest.mark.parametrize('venue', list(SYMBOLS))
@pytest.mark.parametrize('spot', [False, True])
def test_book(
    venue: str, spot: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if spot:
        api = Wire(monkeypatch, venue, fx.ORIGINS[venue])
        api.reply(fx.product(venue))
    else:
        api = public(monkeypatch, venue)
    sym = (fx.SYMBOLS if spot else SYMBOLS)[venue]
    bids, asks = [['100.1', '2']], [['101.2', '3']]
    data = {'bids': bids, 'asks': asks}
    ms = 1700000000123
    gate = (
        data | {'update': ms, 'id': 9}
        if spot
        else {
            'update': 1700000000.123,
            'id': 9,
            'bids': [{'p': '100.1', 's': 2}],
            'asks': [{'p': '101.2', 's': 3}],
        }
    )
    api.reply(
        {
            'okx': {'code': '0', 'data': [data | {'ts': str(ms), 'seqId': 9}]},
            'binance': data | {'lastUpdateId': 9} | ({} if spot else {'E': ms}),
            'gate': gate,
            'bitget': {'code': '00000', 'data': data | {'ts': str(ms)}},
            'bybit': {'retCode': 0, 'result': {'s': sym, 'ts': ms, 'u': 9, 'b': bids, 'a': asks}},
        }[venue]
    )
    prefix = fx.prefix(venue) if spot else f'--venue {venue} '
    assert run(prefix + f'market get-order-book --symbol {sym}', '') == 0
    res = json.loads(capsys.readouterr().out)
    assert res['bids'] == [{'price': '100.1', 'quantity': '2'}]
    assert res['asks'] == [{'price': '101.2', 'quantity': '3'}]
    assert res['quantityUnit'] == ('contract' if not spot and venue in ('gate', 'okx') else 'base')
    assert res['sequence'] == (None if venue == 'bitget' else '9')
    assert res['timestamp'] == (None if venue == 'binance' and spot else ms)
    assert api.params()['sz' if venue == 'okx' else 'limit'] == ['5']
    assert len(api.calls) == 2
    assert all(i[0] == 'GET' and not i[3] for i in api.calls)


@pytest.mark.parametrize('bad', [[], ['1', '0'], ['-2', '1'], ['3', '2'], ['2', '1']])
def test_invalid_levels(bad: list[str]) -> None:
    with pytest.raises(ValueError, match=r'Missing|必须|需要|Unordered'):
        snapshot(GetOrderBook(symbol='BTCUSDT'), [['2', '3'], bad], [], None)


def test_non_tradable_snapshot() -> None:
    req = GetOrderBook(symbol='BTCUSDT')
    assert 'warning' in snapshot(req, [], [], None)
    assert 'warning' in snapshot(req, [['2', '3']], [['1', '1']], None)


@pytest.mark.parametrize(('venue', 'limit'), [('bitget', 20), ('binance', 13), ('okx', 401)])
def test_unsupported_depth(venue: str, limit: int, monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, venue)
    assert (
        run(f'--venue {venue} market get-order-book --symbol {SYMBOLS[venue]} --limit {limit}', '')
        == 3
    )
    assert not api.calls
