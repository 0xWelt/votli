"""Trace a single native strategy. Never turn a parent's state into a fill."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures import delivery
from tests.fixtures import strategy as f
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row


def result(capsys: pytest.CaptureFixture[str]) -> dict:
    out = capsys.readouterr().out
    assert 'sentinel' not in out
    data = json.loads(out)
    assert data['action'] == 'get_strategy'
    return data


@pytest.mark.parametrize(
    ('product', 'symbol', 'kind'),
    [
        ('usdt_perpetual', 'BTC-USDT-SWAP', 'SWAP'),
        ('spot', 'BTC-USDT', 'SPOT'),
        ('coin_futures', delivery.OKX, 'FUTURES'),
        ('coin_perpetual', 'BTC-USD-SWAP', 'SWAP'),
    ],
)
def test_okx(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    product: str,
    symbol: str,
    kind: str,
) -> None:
    api = f.wire(monkeypatch, 'okx')
    parent = f.OK | {
        'instId': symbol,
        'instType': kind,
        'tdMode': 'cash' if kind == 'SPOT' else 'cross',
        'ordType': 'smart_iceberg',
    }
    child = parent | {
        'ordId': '910',
        'ordType': 'limit',
        'accFillSz': '0.4',
        'sz': '1',
        'fee': '-0.05',
        'feeCcy': 'BTC',
        'state': 'partially_filled',
    }
    api.reply(f.ok(parent), f.ok(child))
    assert (
        run(
            f'--venue okx --product {product} trade get-strategy --symbol {symbol} --strategy-client-id {f.CID} --child-order-id 910',
            '',
        )
        == 0
    )
    data = result(capsys)
    assert data['filled'] is None
    assert data['remaining'] is None
    assert data['childOrderIds'] == ['910']
    assert data['child']['remaining'] == '0.6'
    assert data['child']['fee'] == '-0.05'
    assert api.params(0) == {'algoClOrdId': [f.CID]}
    assert api.params() == {'ordId': ['910'], 'instId': [symbol]}


@pytest.mark.parametrize(
    'change',
    [
        {'ordType': 'conditional'},
        {'algoId': '42'},
        {'instType': 'SPOT'},
        {'ordIdList': ['1', '1']},
        {'instId': 'ETH-USDT-SWAP'},
        {'tdMode': 'cash'},
    ],
)
def test_wrong_parent(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    api = f.wire(monkeypatch, 'okx')
    api.reply(f.ok(f.OK | change))
    assert run('trade get-strategy --symbol BTC-USDT-SWAP --strategy-id 123', '') == 1
    assert len(api.calls) == 1


def test_wrong_child(monkeypatch: pytest.MonkeyPatch) -> None:
    api = f.wire(monkeypatch, 'okx')
    api.reply(f.ok(f.OK), f.ok(f.OK | {'algoId': '7', 'ordId': '910', 'accFillSz': '1'}))
    assert (
        run('trade get-strategy --symbol BTC-USDT-SWAP --strategy-id 123 --child-order-id 910', '')
        == 1
    )


@pytest.mark.parametrize(
    ('product', 'symbol', 'category'),
    [
        ('spot', 'BTCUSDT', 'UTA_SPOT'),
        ('usdc_perpetual', 'BTCPERP', 'UTA_USDC'),
        ('usdt_perpetual', 'BTCUSDT', 'UTA_USDT'),
        ('coin_perpetual', 'BTCUSD', 'UTA_INVERSE'),
        ('coin_futures', delivery.BYBIT_COIN, 'UTA_INVERSE_FUTURE'),
        ('usdt_futures', delivery.BYBIT_USDT, 'UTA_USDT_FUTURE'),
    ],
)
def test_bybit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    product: str,
    symbol: str,
    category: str,
) -> None:
    api = f.wire(monkeypatch, 'bybit')
    parent = f.BY | {'category': category, 'symbol': symbol, 'status': 3}
    item = parent | {
        'orderId': 'child1',
        'status': '3',
        'code': 30208,
        'executedSize': '0',
        'parentOrderId': 'child0',
    }
    api.reply(f.by(parent), f.by(item, 'page2='))
    assert (
        run(
            f'--venue bybit --product {product} trade get-strategy --symbol {symbol} --strategy-id {f.BYID} --cursor page1',
            '',
        )
        == 0
    )
    data = result(capsys)
    assert data['state'] == 'terminated'
    assert data['remaining'] == '1.75'
    assert data['children'][0]['code'] == 30208
    assert data['children'][0]['parentOrderId'] == 'child0'
    assert data['nextCursor'] == 'page2='
    assert api.params(0)['category'] == [category]
    assert 'category' not in api.params()
    assert api.params()['cursor'] == ['page1']


@pytest.mark.parametrize(
    'change',
    [{'strategyId': 'missing'}, {'category': 'UTA_SPOT'}, {'executedSize': '3'}, {'status': '5'}],
)
def test_bad_bybit_child(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    api = f.wire(monkeypatch, 'bybit')
    api.reply(f.by(f.BY), f.by(f.BY | {'orderId': 'one', 'status': '4', 'code': 0} | change))
    assert run(f'--venue bybit trade get-strategy --symbol BTCUSDT --strategy-id {f.BYID}', '') == 1


def test_binance(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = f.wire(monkeypatch, 'binance')
    child = f.BN | {
        'orderId': 789,
        'origQty': '0.30',
        'orderStatus': 'EXPIRED',
        'feeAmt': '-0.15',
        'feeAsset': 'USDT',
    }
    api.reply(
        {'orders': []},
        f.bn(f.BN | {'algoStatus': 'CANCELLED'}),
        {'total': 101, 'subOrders': [child]},
    )
    assert (
        run(
            f'--venue binance trade get-strategy --symbol BTCUSDT --strategy-client-id {f.CID} --history-page 3 --cursor 2',
            '',
        )
        == 0
    )
    data = result(capsys)
    assert data['strategyId'] == '123'
    assert data['remaining'] == '1.75'
    assert data['nextCursor'] is None
    assert data['children'][0]['fee'] == '-0.15'
    assert api.params(1)['page'] == ['3']
    assert api.params()['algoId'] == ['123']
    assert all(
        method == 'GET'
        and url.startswith('https://api.binance.com/sapi/v1/algo/futures/')
        and 'X-MBX-APIKEY' in h
        for method, url, h, _ in api.calls
    )


def test_kraken(monkeypatch: pytest.MonkeyPatch) -> None:
    api = f.wire(monkeypatch, 'kraken')
    child = {
        'strategy_id': f.KRID,
        'strategy_type': 'twap',
        'descr': {
            'pair': 'XBTUSD',
            'type': 'buy',
            'leverage': 'none',
            'ordertype': 'limit',
            'price': '90000',
        },
        'vol': '0.25',
        'vol_exec': '0.25',
        'status': 'closed',
    }
    page = {
        'closed': {'ABCDEF-12345-ABCDEF': child, 'ignored': {'strategy_id': 'other'}},
        'cursor': {'next': 'page2'},
    }
    api.reply(f.KPAIR, f.kr(f.KR), {'error': [], 'result': page})
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)

    async def invoke() -> None:
        async with create_exchange('kraken', product='spot') as venue:
            r = await venue.trade.get_strategy(symbol='XBTUSD', strategy_id=f.KRID)
            assert r.final['feeAsset'] == 'USD'
            assert r.final['fee'] == '2.55'
            assert r.final['nextCursor'] == 'page2'
            assert r.final['children'] == [
                {
                    'orderId': 'ABCDEF-12345-ABCDEF',
                    'state': 'closed',
                    'quantity': '0.25',
                    'filled': '0.25',
                    'remaining': '0.00',
                }
            ]

    asyncio.run(invoke())
    assert api.body(1)['strategy_ids'] == f.KRID
    assert api.body()['with_cursor'] is True


def test_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    api = f.wire(monkeypatch, 'okx')
    assert run('trade get-strategy --symbol BTC-USDT-SWAP --strategy-id 123 --cursor 1', '') == 3
    assert (
        run(
            '--venue binance --product coin_perpetual trade get-strategy --symbol BTCUSD_PERP --strategy-id 123',
            '',
        )
        == 3
    )
    assert not api.calls


@pytest.mark.parametrize(
    'change', [{'algoId': 999}, {'symbol': 'BTCUSDC'}, {'side': 'SELL'}, {'executedQty': '0.5'}]
)
def test_binance_child_scope(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    api = f.wire(monkeypatch, 'binance')
    child = f.BN | {'orderId': 123, 'origQty': '0.25', 'orderStatus': 'FILLED'} | change
    api.reply(f.bn(f.BN), {'total': 1, 'subOrders': [child]})
    assert run('--venue binance trade get-strategy --symbol BTCUSDT --strategy-id 123', '') == 1
    assert len(api.calls) == 2


def test_kraken_repeated_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    api = f.wire(monkeypatch, 'kraken')
    api.reply(
        f.KPAIR, f.kr(f.KR), {'error': [], 'result': {'closed': {}, 'cursor': {'next': 'again'}}}
    )
    assert (
        run(
            f'--venue kraken --product spot trade get-strategy --symbol XBTUSD --strategy-id {f.KRID} --cursor again',
            '',
        )
        == 1
    )
    assert api.body()['cursor'] == 'again'


@pytest.mark.parametrize('reference', ['', '--strategy-id 123 --strategy-client-id abc'])
def test_one_reference(monkeypatch: pytest.MonkeyPatch, reference: str) -> None:
    api = f.wire(monkeypatch, 'okx')
    with pytest.raises(SystemExit) as error:
        run('trade get-strategy --symbol BTC-USDT-SWAP ' + reference, '')
    assert error.value.code == 2
    assert not api.calls


BY_LIST = '--venue bybit trade get-strategies --symbol BTCUSDT --strategy-type twap'
KR_LIST = '--venue kraken --product spot trade get-strategies --symbol XBTUSD --strategy-type twap'


def test_kraken_candidates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = f.wire(monkeypatch, 'kraken')
    closed = f.KR | {'status': 'cancelled', 'strategy_id': 'ASABCDE-AAAAA-123456'}
    other = {'details': {'symbol': 'ETH/USD', 'secret': 'sentinel'}}
    api.reply(
        f.KPAIR,
        {'error': [], 'result': {'open': {f.KRID: f.KR}}},
        {'error': [], 'result': {'closed': [other, closed], 'next_cursor': 'next'}},
    )
    assert run(KR_LIST, '') == 0
    page = json.loads(capsys.readouterr().out)
    assert not page['matchConfirmed']
    assert [v['state'] for v in page['data']] == ['open', 'cancelled']
    assert page['nextCursor'] == 'next'
    api.reply(f.KPAIR, {'error': [], 'result': {'closed': [other]}})
    assert run(KR_LIST + ' --cursor next', '') == 0
    assert api.body()['cursor'] == 'next'
    assert api.body()['strategy_type'] == 'twap'
    assert len(api.calls) == 5


def test_bybit_candidates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = f.wire(monkeypatch, 'bybit')
    api.reply(f.by(f.BY, 'next'))
    assert run(BY_LIST, '') == 0
    page = json.loads(capsys.readouterr().out)
    assert not page['matchConfirmed']
    assert page['data'][0]['strategyId'] == f.BYID
    assert api.params() == {
        'strategyType': ['twap'],
        'symbol': ['BTCUSDT'],
        'category': ['UTA_USDT'],
        'pageSize': ['50'],
    }
    api.reply(f.by(f.BY, 'next'), f.by(f.BY | {'strategyType': 'iceberg'}))
    assert run(BY_LIST + ' --cursor next', '') == 1
    assert run(BY_LIST, '') == 1


def test_list_capabilities(monkeypatch: pytest.MonkeyPatch) -> None:
    api = f.wire(monkeypatch, 'kraken')
    assert run(KR_LIST.replace('twap', 'iceberg'), '') == 3
    assert run(BY_LIST.replace('bybit', 'binance'), '') == 3
    assert not api.calls


def test_python_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    api = f.wire(monkeypatch, 'bybit')
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(f.by(f.BY | {'category': 'UTA_SPOT', 'leverageType': 1}))

    async def invoke() -> None:
        async with create_exchange('bybit', product='spot') as ex:
            r = await ex.trade.get_strategies(symbol='BTCUSDT', strategy_type='twap')
            assert r.final['data'] == []

    asyncio.run(invoke())
