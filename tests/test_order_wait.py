"""Exercise the single order path using only intercepted HTTP and synthetic WS frames."""

import asyncio
import json
import time
from typing import TYPE_CHECKING
from uuid import NAMESPACE_OID, uuid5

import pytest

from votli import OKX
from votli.core.events import Exit
from votli.exchanges.okx import client as api

from tests.fixtures.okx_ratios import ACCEPT, FILLED, FIRST, SECOND, SPLIT, STOP
from tests.fixtures.order_wait import ALGO, Replay, execution
from tests.fixtures.private_streams import ARG
from tests.helpers import CLIENT_ID, ID, LONG, PRODUCT, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


WAIT = '--submit --wait --timeout 1'


@pytest.mark.parametrize('mode', ['complete', 'wrong-average', 'reused-id', 'wrong-size', 'failed'])
def test_protection_matches_average(
    mode: str, monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    fill = execution({**FILLED}, '123', avgPx='110' if mode == 'wrong-average' else '100')
    if mode == 'failed':
        fill['attachAlgoOrds'] = [{'failCode': '51008'}]
    stop = STOP | {'algoId': '71'} if mode == 'reused-id' else STOP
    if mode == 'wrong-size':
        stop = STOP | {'sz': '2'}
    replay.order_updates = [{'arg': ARG, 'data': [fill]}]
    replay.algo_updates = [{'arg': ALGO, 'data': [stop, SECOND, FIRST]}]
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        reply({'posMode': 'long_short_mode', 'acctLv': '2'}),
        reply({'instId': ID, 'ts': str(time.time_ns() // 1_000_000), 'last': '101'}),
        reply(ACCEPT),
        reply(FIRST),
        reply(SECOND),
        reply(stop),
    ]
    assert run(SPLIT, WAIT) == (0 if mode == 'complete' else Exit.UNKNOWN)
    summary = json.loads(capsys.readouterr().out)
    assert summary['executionSource'] == 'ws'
    assert summary['acknowledgementStatus'] == 'accepted'
    assert summary['execution']['state'] == 'filled'
    assert len(replay.posts) == 1
    if mode == 'complete':
        assert summary['protectionStatus'] == 'live'
        assert [leg['algoId'] for leg in summary['protections']] == ['71', '72', '73']
    elif mode == 'failed':
        assert summary['protectionStatus'] == 'failed'
    else:
        assert summary['protectionStatus'] == 'unverified'


def test_fixed_label_and_acknowledgement(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    cid = 'Custom001'
    key = 'P' + uuid5(NAMESPACE_OID, cid).hex[1:]
    source: Row = {
        'clOrdId': cid,
        'sz': '0.001',
        'tdMode': 'isolated',
        'side': 'buy',
        'posSide': 'long',
        'ordType': 'limit',
        'px': '100',
    }
    live = {
        'instId': ID,
        'algoClOrdId': key,
        'algoId': '512',
        'state': 'live',
        'posSide': 'long',
        'tdMode': 'isolated',
        'ordType': 'oco',
        'side': 'sell',
        'sz': '0.001',
        'reduceOnly': True,
        'tpTriggerPx': '110',
        'slTriggerPx': '90',
        'tpTriggerPxType': 'last',
        'slTriggerPxType': 'last',
        'tpOrdPx': '-1',
        'slOrdPx': '-1',
    }
    replay.order_updates = [{'arg': ARG, 'data': [execution(source, '123')]}]
    replay.algo_updates = [{'arg': ALGO, 'data': [live]}]
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply(ACCEPT | {'clOrdId': cid}),
        reply(live),
    ]
    assert run(LONG + ' --client-id ' + cid, WAIT) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['protectionStatus'] == 'live'
    assert result['protectionVerified'] is True
    assert result['events'][0]['protectionVerified'] is False
    assert result['events'][0]['order']['attachAlgoOrds'][0]['attachAlgoClOrdId'] == key
    assert replay.orders_sent()[0]['clOrdId'] == cid
    assert wire.http.request.call_args_list[2].args[:2] == ('POST', api.ORDER)


def test_wait_does_not_turn_partial_into_a_fill(
    monkeypatch: pytest.MonkeyPatch, wire: Mock
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    source: Row = {
        'clOrdId': CLIENT_ID,
        'sz': '3',
        'tdMode': 'isolated',
        'side': 'buy',
        'posSide': 'long',
        'ordType': 'limit',
        'px': '100',
    }
    update = execution(source, '123', state='partially_filled', accFillSz='1')
    replay.order_updates = [{'arg': ARG, 'data': [update]}]
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply(ACCEPT),
        reply(update),
        reply(update),
    ]

    async def check() -> None:
        async with OKX() as ex:
            observed = await ex.trade.place_order(
                symbol=ID,
                side='buy',
                position_side='long',
                margin_mode='isolated',
                price='100',
                order_type='limit',
                quantity='3',
                submit=True,
                wait=True,
                timeout=1,
            )
            assert observed.code == Exit.UNKNOWN
            assert observed.final['waitEnd'] == 'timeout'
            assert observed.final['acknowledgementStatus'] == 'accepted'
            assert 'partially_filled' in str(observed.final['execution'])

    asyncio.run(check())
    assert len(replay.posts) == 1


def test_preflight_still_rejects_bad_price(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        reply({'posMode': 'long_short_mode', 'acctLv': '2'}),
        reply({'instId': ID, 'ts': '1700000000000', 'last': '100'}),
    ]
    assert run(SPLIT, WAIT) == Exit.FAILED
    assert json.loads(capsys.readouterr().out)['status'] == 'not_sent'
    assert not replay.posts
    assert replay.orders.closed == replay.business.closed == 1


@pytest.mark.parametrize('mode', ['missing-order', 'missing-strategy', 'failed', 'pending'])
def test_early_readback_with_no_strategy_push(
    mode: str, monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    fill = execution({**FILLED}, '123')
    if mode == 'failed':
        fill['attachAlgoOrds'] = [{'failCode': '51008'}]
    if mode != 'missing-order':
        replay.order_updates = [{'arg': ARG, 'data': [fill]}]
    responses = [
        reply(PRODUCT),
        reply({'posMode': 'long_short_mode', 'acctLv': '2'}),
        reply({'instId': ID, 'ts': str(time.time_ns() // 1_000_000), 'last': '101'}),
        reply(ACCEPT),
    ]
    if mode == 'missing-order':
        responses.append(reply(fill))
    if mode == 'pending':
        responses.append(reply())
    if mode != 'failed':
        responses.extend([reply(FIRST), reply(SECOND), reply(STOP)])
    wire.http.getresponse.side_effect = responses
    assert run(SPLIT, WAIT) == (Exit.UNKNOWN if mode == 'failed' else 0)
    result = json.loads(capsys.readouterr().out)
    assert len(replay.posts) == 1
    assert wire.http.request.call_count == len(responses)
    assert result['executionSource'] == ('rest' if mode == 'missing-order' else 'ws')
    assert result['waitEnd'] == {'failed': 'updates', 'pending': 'timeout'}.get(mode, 'readback')
    assert result['protectionStatus'] == ('failed' if mode == 'failed' else 'live')
    assert all(c.args[0] == 'GET' for c in wire.http.request.call_args_list[4:])
