import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core.events import Exit
from votli.exchanges.okx import client as api
from votli.exchanges.okx import private

from tests.fixtures.order_wait import ALGO, Replay, execution
from tests.fixtures.private_streams import ARG, LOGIN
from tests.helpers import CLIENT_ID, ID, PRODUCT, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


BASE = 'trade place-batch-orders --symbol ANTUSDT --position-side short --side sell --margin-mode cross'
BATCH = BASE + ' --order 100 1 --order 102 2'
PROTECTED = BASE + ' --order 100 1 90 110 --order 102 2'
WAIT = '--submit --wait --timeout 1'
C1, C2 = CLIENT_ID[:30] + '01', CLIENT_ID[:30] + '02'
FIRST: Row = {
    'instId': ID,
    'side': 'sell',
    'posSide': 'short',
    'tdMode': 'cross',
    'ordType': 'limit',
    'sz': '1',
    'px': '100',
    'clOrdId': C1,
}
SECOND = FIRST | {'sz': '2', 'px': '102', 'clOrdId': C2}
A = {'ordId': '101', 'clOrdId': C1, 'sCode': '0'}
B = {'ordId': '102', 'clOrdId': C2, 'sCode': '0'}
REJECT = {'clOrdId': C2, 'sCode': '51008'}
PROOF = {
    'instId': ID,
    'instType': 'SWAP',
    'side': 'buy',
    'posSide': 'short',
    'tdMode': 'cross',
    'sz': '1',
    'state': 'live',
    'algoId': '201',
    'algoClOrdId': 'P' + C1[1:],
    'tpOrdPx': '-1',
    'slOrdPx': '-1',
    'tpTriggerPx': '90',
    'slTriggerPx': '110',
    'tpTriggerPxType': 'last',
    'slTriggerPxType': 'last',
    'ordType': 'oco',
    'reduceOnly': True,
}


def test_early_updates_reversed_receipt(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    replay.order_updates = [
        {
            'arg': ARG,
            'data': [
                execution(SECOND, '102'),
                execution(FIRST, '101', state='partially_filled', accFillSz='0.5'),
                execution(FIRST, '101'),
                execution(SECOND, '102'),
            ],
        }
    ]
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, reply(B, A)]
    assert run(BATCH, WAIT) == 0
    io = capsys.readouterr()
    assert json.loads(io.err)['orders'] == replay.orders_sent()
    summary = json.loads(io.out)
    assert 'cancelPreview' not in summary
    first, second = summary['results']
    assert first['execution']['accFillSz'] == '1'
    assert second['execution']['ordId'] == '102'
    assert first['waitEnd'] == 'updates'
    assert first['executionSource'] == second['executionSource'] == 'ws'
    assert wire.http.request.call_args.args[:2] == ('POST', api.BATCH)
    assert replay.orders.closed == 1
    assert replay.business.closed == 0


@pytest.mark.parametrize('bad', [False, True])
def test_protection_and_rejection(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str], *, bad: bool
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    replay.order_updates = [{'arg': ARG, 'data': [execution(FIRST, '101')]}]
    replay.algo_updates = [{'arg': ALGO, 'data': [PROOF]}]
    detail = PROOF | {'sz': '2'} if bad else PROOF
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply(REJECT, A, code='2'),
        reply(detail),
    ]
    assert run(PROTECTED, WAIT) == (Exit.UNKNOWN if bad else Exit.PARTIAL)
    result = json.loads(capsys.readouterr().out)
    first, second = result['results']
    assert first['acknowledgementStatus'] == 'accepted'
    assert first['protectionStatus'] == ('unverified' if bad else 'live')
    assert second['status'] == 'rejected'
    assert 'execution' not in second
    assert 'algoClOrdId=' + str(PROOF['algoClOrdId']) in wire.http.request.call_args.args[1]
    assert (
        replay.orders_sent()[0]['attachAlgoOrds']
        == result['events'][0]['orders'][0]['attachAlgoOrds']
    )
    assert replay.orders.closed == replay.business.closed == 1


def test_timeout_keeps_partial_and_filled(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    replay.order_updates = [
        {
            'arg': ARG,
            'data': [
                execution(FIRST, '101'),
                execution(SECOND, '102', state='partially_filled', accFillSz='1'),
            ],
        }
    ]
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, reply(A, B), reply(), reply()]
    assert run(BATCH, WAIT) == Exit.UNKNOWN
    first, second = json.loads(capsys.readouterr().out)['results']
    assert first['status'] == 'accepted'
    assert second['acknowledgementStatus'] == 'accepted'
    assert second['execution']['state'] == 'partially_filled'
    assert second['status'] == 'unknown'
    assert second['waitEnd'] == 'timeout'
    assert '--order-id 102' in second['lookup']
    assert 'ordId=102' in wire.http.request.call_args.args[1]
    assert len(replay.posts) == 1


def test_disconnect_after_send(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    replay.order_updates = [OSError('disconnected')]
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply(A, B),
        reply(execution(FIRST, '101')),
        reply(execution(SECOND, '102')),
    ]

    async def check() -> None:
        async with OKX() as ex:
            result = await ex.trade.place_batch_orders(
                symbol=ID,
                side='sell',
                position_side='short',
                margin_mode='cross',
                order=(('100', '1'), ('102', '2')),
                submit=True,
                wait=True,
                timeout=1,
            )
            assert result.code == 0
            results = result.final['results']
            assert isinstance(results, list)
            assert [r['executionSource'] for r in results] == ['rest', 'rest']
            assert all(r['waitEnd'] == 'interrupted' for r in results)

    asyncio.run(check())
    assert len(replay.posts) == 1
    assert wire.http.request.call_count == 5


def test_unavailable_protection_channel_stops_dispatch(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.orders.push(LOGIN, {'event': 'subscribe', 'arg': ARG, 'id': '1'})
    replay.business.push({'event': 'error', 'code': '60009'})
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config]
    assert run(PROTECTED, WAIT) != 0
    assert json.loads(capsys.readouterr().out)['status'] == 'not_sent'
    assert not replay.posts


def test_lost_confirmation_rechecked_before_send(
    monkeypatch: pytest.MonkeyPatch, wire: Mock
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config]

    async def late(*_args: object, **_kwargs: object) -> None:
        from votli.core import transport

        pool = transport.account_pool('okx')
        pool.feeds[private.PRIVATE.endpoint, True].confirmed.clear()
        guard = transport.before_write.get()
        assert guard
        guard()

    monkeypatch.setattr(api, 'post', late)
    assert run(BATCH, WAIT) != 0
    assert not replay.posts


@pytest.mark.parametrize(
    'flags',
    [
        '--wait',
        '--timeout 1 --submit',
        '--wait --submit --timeout 0',
        '--wait --submit --timeout 301',
    ],
)
def test_wait_requires_explicit_submission(flags: str, wire: Mock) -> None:
    with pytest.raises(SystemExit) as error:
        run(BATCH, flags)
    assert error.value.code == Exit.INVALID_ARGUMENTS
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


def test_wait_capability(wire: Mock) -> None:
    assert (
        run('--venue binance ' + BATCH.replace('ANTUSDT', 'BTCUSDT') + ' --unit base', WAIT)
        == Exit.UNSUPPORTED
    )
    for prefix in ('--transport rest', '--transport ws'):
        assert run(prefix + ' ' + BATCH, WAIT) == Exit.UNSUPPORTED
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


def test_unknown_ack_only_reads_original_ids(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    replay.order_updates = [OSError('disconnect')]
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        TimeoutError('lost reply'),
        reply(execution(FIRST, '101')),
        reply(),
    ]
    assert run(BATCH, WAIT) == Exit.UNKNOWN
    first, second = json.loads(capsys.readouterr().out)['results']
    assert first['acknowledgementStatus'] == second['acknowledgementStatus'] == 'unknown'
    assert first['execution']['ordId'] == '101'
    assert 'execution' not in second
    assert len(replay.posts) == 1
    readbacks = [r.args[:2] for r in wire.http.request.call_args_list[3:]]
    assert readbacks == [
        ('GET', api.ORDER + '?instId=' + ID + '&clOrdId=' + key) for key in (C1, C2)
    ]


def test_other_order_cannot_confirm_fill(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    replay.order_updates = [{'arg': ARG, 'data': [execution(FIRST, '102')]}]
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply(A, B),
        reply(execution(FIRST, '102')),
        reply(execution(SECOND, '102')),
    ]
    assert run(BATCH, WAIT) == Exit.UNKNOWN
    first, second = json.loads(capsys.readouterr().out)['results']
    assert 'execution' not in first
    assert first['status'] == 'unknown'
    assert second['status'] == 'accepted'
    assert len(replay.posts) == 1


def test_only_missing_leg_is_looked_up_early(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    replay.order_updates = [{'arg': ARG, 'data': [execution(FIRST, '101')]}]
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply(B, A),
        reply(execution(SECOND, '102')),
    ]
    assert run(BATCH, WAIT) == 0
    first, second = json.loads(capsys.readouterr().out)['results']
    assert (first['executionSource'], first['waitEnd']) == ('ws', 'updates')
    assert (second['executionSource'], second['waitEnd']) == ('rest', 'readback')
    assert len(replay.posts) == 1
    assert wire.http.request.call_count == 4
    assert wire.http.request.call_args.args[:2] == (
        'GET',
        api.ORDER + '?instId=' + ID + '&ordId=102',
    )


def test_early_proof_is_not_reused_after_sibling_timeout(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    replay.order_updates = [{'arg': ARG, 'data': [execution(FIRST, '101')]}]
    # Independent deadlines may expire in either order. Return the proof only once.
    strategies = iter([reply(PROOF), reply()])
    responses = {
        api.INSTRUMENTS: reply(PRODUCT),
        api.CONFIG: wire.config,
        api.BATCH: reply(A, B),
        api.ORDER: reply(),
    }

    def read() -> object:
        path = wire.http.request.call_args.args[1].split('?')[0]
        return next(strategies) if path == api.ALGO else responses[path]

    wire.http.getresponse.side_effect = read
    assert run(PROTECTED, WAIT) == Exit.UNKNOWN
    first, second = json.loads(capsys.readouterr().out)['results']
    assert first['status'] == second['status'] == 'unknown'
    assert first['protectionStatus'] == 'unverified'
    assert first['waitEnd'] == 'timeout'
    assert len(replay.posts) == 1
    assert sum('algoClOrdId=' in r.args[1] for r in wire.http.request.call_args_list) == 2
