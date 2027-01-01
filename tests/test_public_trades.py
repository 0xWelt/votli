import json

import pytest

from votli.core.models import GetRecentTrades
from votli.products.market.prints import report, trade

from tests.fixtures import spot as fx
from tests.fixtures.public import SYMBOLS, public
from tests.helpers import run
from tests.rest_helpers import Wire


MS = 1700000000123


@pytest.mark.parametrize('venue', list(SYMBOLS))
@pytest.mark.parametrize('spot', [False, True])
def test_recent_trades(
    venue: str, spot: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if spot:
        api = Wire(monkeypatch, venue, fx.ORIGINS[venue])
        api.reply(fx.product(venue))
    else:
        api = public(monkeypatch, venue)
    sym = (fx.SYMBOLS if spot else SYMBOLS)[venue]
    shared = {'symbol': sym, 'price': '102.3', 'size': '2', 'side': 'Sell'}
    gate = (
        {'currency_pair': sym, 'side': 'sell', 'amount': '2', 'create_time_ms': str(MS) + '.001'}
        if spot
        else {'contract': sym, 'size': -2, 'create_time': 1700000000.123}
    )
    api.reply(
        {
            'okx': {
                'code': '0',
                'data': [
                    {
                        'instId': sym,
                        'tradeId': '3',
                        'px': '102.3',
                        'sz': '2',
                        'side': 'sell',
                        'ts': str(MS),
                    }
                ],
            },
            'binance': [{'id': 3, 'price': '102.3', 'qty': '2', 'isBuyerMaker': True, 'time': MS}],
            'gate': [gate | {'id': '3', 'price': '102.3'}],
            'bybit': {
                'retCode': 0,
                'result': {
                    'category': 'spot' if spot else 'linear',
                    'list': [shared | {'execId': '3', 'time': str(MS)}],
                },
            },
            'bitget': {'code': '00000', 'data': [shared | {'tradeId': '3', 'ts': str(MS)}]},
        }[venue]
    )
    prefix = fx.prefix(venue) if spot else f'--venue {venue} '
    assert run(prefix + f'market get-recent-trades --symbol {sym} --limit 2', '') == 0
    res = json.loads(capsys.readouterr().out)
    assert res['data'] == [
        {'tradeId': '3', 'price': '102.3', 'quantity': '2', 'takerSide': 'sell', 'timestamp': MS}
    ]
    assert res['quantityUnit'] == ('contract' if not spot and venue in ('okx', 'gate') else 'base')
    assert api.params()['limit'] == ['2']
    assert len(api.calls) == 2
    assert all(i[0] == 'GET' and not i[3] for i in api.calls)


def test_ordering_and_bad_trades() -> None:
    req = GetRecentTrades(symbol='BTCUSDT', limit=2)
    first = trade(req, req.symbol, 1, '2', '3', 'buy', MS)
    last = trade(req, req.symbol, 2, '2', '3', 'sell', MS + 1)
    assert report(req, [first, last])['data'] == [last, first]
    assert report(req, [])['data'] == []
    with pytest.raises(ValueError, match='duplicate'):
        report(req, [first, first])
    for symbol, identifier, side in [
        ('X', 1, 'buy'),
        (req.symbol, None, 'buy'),
        (req.symbol, 3, 'none'),
    ]:
        with pytest.raises(ValueError, match=r'trade|side'):
            trade(req, symbol, identifier, '3', '4', side, MS)


def test_spot_trade_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'bybit', fx.ORIGINS['bybit'])
    assert run(fx.prefix('bybit') + 'market get-recent-trades --symbol BTCUSDT --limit 61', '') == 3
    assert not api.calls
