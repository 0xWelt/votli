"""One native stop, no replay. Account state is always synthetic."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures import bybit as by
from tests.fixtures import spot
from tests.fixtures import strategy as f
from tests.fixtures.binance_orders import INFO
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

BN = '--venue binance trade cancel-strategy --symbol BTCUSDT --strategy-id 123'
BY = '--venue bybit trade cancel-strategy --symbol BTCUSDT --strategy-id ' + f.BYID
KR = '--venue kraken --product spot trade cancel-strategy --symbol XBTUSD --strategy-id ' + f.KRID
ACK = {'algoId': 123, 'success': True, 'code': 0}


def output(capsys: pytest.CaptureFixture[str]) -> dict:
    stream = capsys.readouterr()
    assert 'sentinel' not in stream.out + stream.err
    return json.loads(stream.out)


@pytest.mark.parametrize(('venue', 'cmd'), [('binance', BN), ('bybit', BY), ('kraken', KR)])
def test_offline(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], venue: str, cmd: str
) -> None:
    wire = f.wire(monkeypatch, venue)
    assert run(cmd, '') == 0
    preview = output(capsys)
    assert preview['status'] == 'preview'
    assert not preview['productChecked']
    assert 'trade get-strategy --symbol' in preview['lookup']
    assert not wire.calls


def test_public(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = f.wire(monkeypatch, 'binance')
    wire.reply(INFO)
    assert run(BN, '--check') == 0
    assert len(wire.calls) == 1
    assert 'X-MBX-APIKEY' not in wire.calls[0][2]
    assert run('--venue okx trade cancel-strategy --symbol BTC-USDT-SWAP --strategy-id 123') == 3
    assert len(wire.calls) == 1


def test_binance(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    wire = f.wire(monkeypatch, 'binance')
    wire.reply(
        INFO,
        f.bn(f.BN),
        f.bn(f.BN),
        ACK,
        {'orders': []},
        f.bn(f.BN | {'algoStatus': 'CANCELLED', 'executedQty': '1'}),
    )
    assert run(BN) == 0
    result = output(capsys)
    assert result['terminalVerified']
    assert result['before']['filled'] == '0.25'
    assert result['after']['remaining'] == '1'
    assert wire.calls[3][0] == 'DELETE'
    assert '/sapi/v1/algo/futures/order?' in wire.calls[3][1]
    assert wire.params(3)['algoId'] == ['123']


@pytest.mark.parametrize(
    'last', [TimeoutError(), ACK | {'algoId': 456}, ACK | {'success': False}, {'code': -2010}]
)
def test_stop_once(monkeypatch: pytest.MonkeyPatch, last: object) -> None:
    wire = f.wire(monkeypatch, 'binance')
    wire.reply(INFO, f.bn(f.BN), f.bn(f.BN), last)
    assert run(BN) == (4 if last == {'code': -2010} else 6)
    assert [r[0] for r in wire.calls] == ['GET'] * 3 + ['DELETE']


@pytest.mark.parametrize(
    'change', [{'status': 3}, {'category': 'UTA_SPOT'}, {'executedSize': '1.2'}]
)
def test_change(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    wire = f.wire(monkeypatch, 'bybit')
    wire.reply(by.page(by.PRODUCT), f.by(f.BY), f.by(f.BY | change))
    assert run(BY) == 1
    assert len(wire.calls) == 3
    assert all(r[0] == 'GET' for r in wire.calls)


@pytest.mark.parametrize('status', [2, 3, 4])
def test_bybit_cash(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    wire = f.wire(monkeypatch, 'bybit')
    item = f.BY | {'category': 'UTA_SPOT', 'strategyType': 'iceberg'}
    wire.reply(
        spot.product('bybit'),
        f.by(item),
        f.by(item),
        by.reply({'strategyId': f.BYID}),
        f.by(item | {'status': status}),
    )
    assert run('--product spot ' + BY) == (6 if status == 2 else 0)
    assert wire.calls[3][1].endswith('/v5/strategy/stop')
    assert wire.body(3) == {'strategyId': f.BYID}


def test_kraken(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = f.wire(monkeypatch, 'kraken')
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    ack = {'error': [], 'result': {'strategy_id': f.KRID}}
    wire.reply(
        f.KPAIR,
        f.KPAIR,
        f.kr(f.KR),
        f.kr(f.KR),
        ack,
        f.kr(f.KR | {'status': 'cancelled'}),
    )

    async def invoke() -> None:
        async with create_exchange('kraken', product='spot') as ex:
            response = await ex.trade.cancel_strategy(
                symbol='XBTUSD', strategy_id=f.KRID, submit=True
            )
            assert response.final['terminalVerified']

    asyncio.run(invoke())
    assert wire.calls[4][1].endswith('/0/private/CancelStrategy')
    assert wire.body(4)['strategy_id'] == f.KRID
    nonces = [int(str(wire.body(i)['nonce'])) for i in (2, 3, 4, 5)]
    assert nonces == sorted(set(nonces))
