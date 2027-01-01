import json

import pytest

from votli.products.market.interest import observation

from tests.fixtures.public import SYMBOLS, public
from tests.helpers import run


MS = 1700000000000


@pytest.mark.parametrize('venue', list(SYMBOLS))
def test_interest(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = public(monkeypatch, venue)
    sym = SYMBOLS[venue]
    api.reply(
        {
            'okx': {
                'code': '0',
                'data': [
                    {
                        'instId': sym,
                        'instType': 'SWAP',
                        'oi': '12',
                        'oiCcy': '0.12',
                        'oiUsd': '0.7',
                        'ts': str(MS),
                    }
                ],
            },
            'binance': {'symbol': sym, 'openInterest': '12', 'time': MS},
            'gate': [{'open_interest': 12, 'open_interest_usd': 0.7, 'time': MS // 1000}],
            'bitget': {
                'code': '00000',
                'data': {'ts': str(MS), 'openInterestList': [{'symbol': sym, 'size': '12'}]},
            },
            'bybit': {
                'retCode': 0,
                'result': {
                    'category': 'linear',
                    'list': [
                        {
                            'symbol': sym,
                            'openInterest': '12',
                            'singleOpenInterest': '6',
                            'openInterestValue': '0.7',
                        }
                    ],
                },
            },
        }[venue]
    )
    assert run(f'--venue {venue} market get-open-interest --symbol {sym}', '') == 0
    result = json.loads(capsys.readouterr().out)
    item = result['data'][0]
    assert result['quantityUnit'] == ('contract' if venue in ('okx', 'gate') else 'base')
    assert item['openInterest'] == '12'
    assert item['timestamp'] == (None if venue == 'bybit' else MS)
    assert item['scope'] == ('both_sides' if venue == 'bybit' else 'native')
    assert item['interval'] == ('5m' if venue == 'gate' else None)
    if venue == 'gate':
        assert api.params()['limit'] == ['1']
        assert api.params()['interval'] == ['5m']
        assert item['quoteValue'] == '0.7'
    if venue == 'okx':
        assert item['baseAmount'] == '0.12'
        assert item['usdValue'] == '0.7'
    if venue == 'bybit':
        assert item['singleSideOpenInterest'] == '6'
    assert len(api.calls) == 2
    assert all(i[0] == 'GET' and not i[3] for i in api.calls)


def test_bad_interest() -> None:
    assert observation('A', 'A', '0', MS)['openInterest'] == '0'
    for symbol, qty, stamp in [('B', '1', MS), ('A', '-1', MS), ('A', None, MS), ('A', '0', '100')]:
        with pytest.raises(ValueError, match=r'mismatch|Mismatched|需要|timestamp'):
            observation('A', symbol, qty, stamp)


def test_no_spot_interest(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'okx')
    assert run('--product spot market get-open-interest --symbol BTC-USDT', '') == 3
    assert not api.calls
