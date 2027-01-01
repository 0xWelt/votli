"""Native TWAP only, including failed and uncertain receipts. No private network."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures import binance as bn
from tests.fixtures import bybit as by
from tests.fixtures import delivery, spot
from tests.fixtures import strategy as f
from tests.fixtures.binance_orders import CONFIG, INFO
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row


CASH = 'trade place-twap-order --symbol BTCUSDT --side buy --unit base --quantity 2 --order-type market --duration 300'
CONTRACT = CASH + ' --position-side long --margin-mode cross --position-mode hedge'
BN = '--venue binance ' + CONTRACT + ' --strategy-client-id ' + f.CID
BY = '--venue bybit ' + CONTRACT
KR = '--venue kraken --product spot ' + CASH.replace('BTCUSDT', 'XBTUSD').replace(
    'market', 'limit --price 90000'
)
EMPTY = {'orders': []}
ACK = {'code': 0, 'success': True, 'clientAlgoId': f.CID}
KR_TEST = {'error': [], 'result': {'strategy_id': ''}}


def output(capsys: pytest.CaptureFixture[str]) -> dict:
    stream = capsys.readouterr()
    assert 'sentinel' not in stream.out + stream.err
    return json.loads(stream.out)


@pytest.mark.parametrize(('venue', 'cmd'), [('kraken', KR), ('binance', BN), ('bybit', BY)])
def test_preview(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], venue: str, cmd: str
) -> None:
    api = f.wire(monkeypatch, venue)
    assert run(cmd, '') == 0
    plan = output(capsys)
    assert plan['status'] == 'preview'
    assert plan['durationSeconds'] == 300
    assert 'trade get-strateg' in plan['lookup']
    assert plan['type'] == 'twap'
    assert not api.calls


@pytest.mark.parametrize(
    'cmd',
    [
        BY + ' --interval 7',
        BY.replace('market', 'limit --price 5000'),
        '--venue bybit --product spot ' + CASH + ' --strategy-client-id x',
        BN + ' --interval 5',
        BN.replace('BTCUSDT', 'BTCUSDC').replace('--venue', '--product usdc_perpetual --venue'),
    ],
)
def test_unsupported(monkeypatch: pytest.MonkeyPatch, cmd: str) -> None:
    wire = f.wire(monkeypatch, 'bybit')
    assert run(cmd) == 3
    assert not wire.calls


@pytest.mark.parametrize(
    'cmd',
    [
        KR.replace('300', '59'),
        BY.replace('300', '301') + ' --interval 5',
        KR.replace(' --price 90000', ''),
        BN.replace('300', '86401'),
        BN + ' --price 1',
        KR + ' --margin-mode isolated',
    ],
)
def test_invalid(monkeypatch: pytest.MonkeyPatch, cmd: str) -> None:
    api = f.wire(monkeypatch, 'kraken')
    with pytest.raises(SystemExit) as issue:
        run(cmd)
    assert issue.value.code == 2
    assert not api.calls


@pytest.mark.parametrize(
    'reply', [ACK, TimeoutError(), ACK | {'clientAlgoId': 'b' * 32}, {'code': -2010}]
)
def test_binance(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], reply: object
) -> None:
    wire = f.wire(monkeypatch, 'binance')
    public = (INFO, INFO, bn.quote(markPrice='90000'))
    wire.reply(*public, CONFIG, bn.MARGIN, EMPTY, EMPTY, *public, reply)
    if reply == ACK:
        wire.reply(f.bn(f.BN))
    assert run(BN.replace('market', 'limit --price 89999.5')) == (
        0 if reply == ACK else 4 if reply == {'code': -2010} else 6
    )
    data = output(capsys)
    assert data['executionVerified'] is False
    posts = [url for method, url, _, _ in wire.calls if method == 'POST']
    assert len(posts) == 1
    assert posts[0].startswith('https://api.binance.com/sapi/v1/algo/futures/newOrderTwap?')
    assert wire.params(10)['limitPrice'] == ['89999.5']
    assert wire.params(10)['positionSide'] == ['LONG']
    assert 'reduceOnly' not in wire.params(10)
    if reply == ACK:
        assert data['parent']['remaining'] == '1.75'
        assert data['lookup'].endswith('--strategy-id 123')
    else:
        assert data['lookup'].endswith('--strategy-client-id ' + f.CID)


@pytest.mark.parametrize('quantity', ['0.01', '501'])
def test_binance_notional(monkeypatch: pytest.MonkeyPatch, quantity: str) -> None:
    wire = f.wire(monkeypatch, 'binance')
    wire.reply(INFO, INFO, bn.quote(markPrice='100000'))
    assert run(BN.replace('quantity 2', 'quantity ' + quantity), '--check') == 1
    assert all('X-MBX-APIKEY' not in h for _, _, h, _ in wire.calls)


def test_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = f.wire(monkeypatch, 'binance')
    wire.reply(INFO, INFO, bn.quote(markPrice='90000'), CONFIG, bn.MARGIN, f.bn(f.BN))
    assert run(BN) == 1
    assert all(method == 'GET' for method, *_ in wire.calls)


@pytest.mark.parametrize(
    ('side', 'size', 'rc'), [('buy', '0', 0), ('sell', '3', 0), ('sell', '1', 1)]
)
def test_bybit(monkeypatch: pytest.MonkeyPatch, side: str, size: str, rc: int) -> None:
    wire = f.wire(monkeypatch, 'bybit')
    public = (by.page(by.PRODUCT), by.page(by.TICKER))
    match: Row = {
        'symbol': 'BTCUSDT',
        'side': 'Buy',
        'positionIdx': 1,
        'positionStatus': 'Normal',
        'isReduceOnly': False,
        'size': size,
    }
    wire.reply(
        *public, by.reply(by.KEY), by.reply({'marginMode': 'REGULAR_MARGIN'}), by.page(match)
    )
    if rc == 0:
        wire.reply(
            *public,
            by.reply({'strategyId': f.BYID, 'result': None}),
            f.by(
                f.BY
                | {
                    'side': side.title(),
                    'duration': 300,
                    'interval': 15,
                    'reduceOnly': side == 'sell',
                }
            ),
        )
    assert run(BY.replace('side buy', 'side ' + side) + ' --interval 15') == rc
    assert len([c for c in wire.calls if c[0] == 'POST']) == int(rc == 0)
    if rc == 0:
        assert wire.calls[-2][1].endswith('/v5/strategy/create')
        assert wire.body(-2) == {
            'strategyType': 'twap',
            'symbol': 'BTCUSDT',
            'positionIdx': 1,
            'reduceOnly': side == 'sell',
            'duration': 300,
            'interval': 15,
            'side': side.title(),
            'category': 'UTA_USDT',
            'isRandom': False,
            'size': '2',
        }


def test_bybit_spot_unknown(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wire = f.wire(monkeypatch, 'bybit')
    public = (spot.product('bybit'), spot.bypage(by.TICKER))
    key = by.reply({'readOnly': 0, 'permissions': {'Spot': ['SpotTrade']}})
    wire.reply(*public, key, *public, TimeoutError())
    assert run('--venue bybit --product spot ' + CASH) == 6
    assert wire.body()['leverageType'] == 0
    assert 'positionIdx' not in wire.body()
    assert (
        output(capsys)['lookup']
        == 'vt --venue bybit --product spot trade get-strategies --symbol BTCUSDT --strategy-type twap'
    )


@pytest.mark.parametrize('quantity', ['0.002', '0.01', '251'])
def test_bybit_child_limits(monkeypatch: pytest.MonkeyPatch, quantity: str) -> None:
    wire = f.wire(monkeypatch, 'bybit')
    wire.reply(by.page(by.PRODUCT), by.page(by.TICKER | {'lastPrice': '5000'}))
    assert run(BY.replace('quantity 2', 'quantity ' + quantity), '--check') == 1


def test_python_dated(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = f.wire(monkeypatch, 'binance')
    symbol = delivery.BINANCE_USDT
    info = {'symbols': [delivery.DATA[symbol]]}
    wire.reply(info, info, bn.quote(symbol, markPrice='50000'))

    async def invoke() -> None:
        async with create_exchange('binance', product='usdt_futures') as ex:
            r = await ex.trade.place_twap_order(
                symbol=symbol,
                position_mode='one-way',
                margin_mode='cross',
                position_side='short',
                side='buy',
                unit='base',
                quantity='2',
                order_type='market',
                duration=600,
                check=True,
            )
            assert r.final['effect'] == 'close'
            assert isinstance(r.final['order'], dict)
            assert r.final['order']['reduce_only'] == 'true'

    asyncio.run(invoke())


@pytest.mark.parametrize('success', [True, False])
def test_kraken(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], success: bool
) -> None:
    wire = f.wire(monkeypatch, 'kraken')
    wire.reply(f.KPAIR, KR_TEST if success else {'error': ['EGeneral:Invalid arguments']})
    if success:
        wire.reply(f.KPAIR, {'error': [], 'result': {'strategy_id': f.KRID}}, f.kr(f.KR))
    assert run(KR) == (0 if success else 1)
    assert wire.body(1)['validate'] is True
    if success:
        assert wire.body(3)['expiretm'] == '+300'
        assert 'validate' not in wire.body(3)
        assert wire.body(3)['price'] == '90000'
        assert output(capsys)['strategyId'] == f.KRID
    else:
        assert len(wire.calls) == 2


def test_bybit_mismatched_terms(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wire = f.wire(monkeypatch, 'bybit')
    public = (spot.product('bybit'), spot.bypage(by.TICKER))
    key = by.reply({'readOnly': 0, 'permissions': {'Spot': ['SpotTrade']}})
    wire.reply(
        *public,
        key,
        *public,
        by.reply({'result': None, 'strategyId': f.BYID}),
        f.by(f.BY | {'category': 'UTA_SPOT', 'duration': 600, 'interval': 30}),
    )
    assert run('--venue bybit --product spot ' + CASH) == 6
    assert output(capsys)['lookup'].endswith('--strategy-id ' + f.BYID)
    assert len([call for call in wire.calls if call[0] == 'POST']) == 1
