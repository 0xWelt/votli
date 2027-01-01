"""Client references survive a single submission and the resulting read-only lookup."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures import spot as fx
from tests.fixtures.okx import EXISTING
from tests.fixtures.okx_ratios import SPLIT
from tests.helpers import FAKES, LONG, PRODUCT, reply, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock


@pytest.mark.parametrize('venue', ['binance', 'bybit', 'okx', 'gate', 'bitget'])
@pytest.mark.parametrize('outcome', ['accepted', 'timeout', 'mismatch'])
def test_spot_references(
    venue: str, outcome: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, venue, fx.ORIGINS[venue])
    api.login()
    ref = {'gate': 't-Trading_1-test', 'okx': 'Trading1'}.get(venue, 'Trading_1-test')
    cmd = fx.place(venue) + ' --client-id ' + ref
    api.reply(
        fx.product(venue),
        TimeoutError()
        if outcome == 'timeout'
        else fx.ack(venue, client=ref if outcome == 'accepted' else 'other'),
    )
    assert run(cmd) == (0 if outcome == 'accepted' else 6)
    result = json.loads(capsys.readouterr().out)
    assert result['events'][0]['clOrdId'] == result['clOrdId'] == ref
    if venue == 'binance':
        assert api.params()['newClientOrderId'] == [ref]
    else:
        key = {'bybit': 'orderLinkId', 'bitget': 'clientOid', 'okx': 'clOrdId', 'gate': 'text'}[
            venue
        ]
        assert api.body()[key] == ref
    api.reply(fx.listing(venue, fx.record(venue, client=ref), detail=True))
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['clOrdId'] == ref
    assert [c[0] for c in api.calls] == ['GET', 'POST', 'GET']


@pytest.mark.parametrize('accepted', [True, False])
def test_okx_reference(wire: Mock, capsys: pytest.CaptureFixture[str], *, accepted: bool) -> None:
    ref = 'M2Order1'
    wire.credentials.side_effect = FAKES * 2
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply({'clOrdId': ref, 'ordId': '123', 'sCode': '0'}) if accepted else TimeoutError(),
    ]
    assert run(LONG + ' --client-id ' + ref) == (0 if accepted else 6)
    receipt = json.loads(capsys.readouterr().out)
    assert receipt['events'][0]['order']['clOrdId'] == receipt['clOrdId'] == ref
    (post,) = [c for c in wire.http.request.call_args_list if c.args[0] == 'POST']
    assert json.loads(post.kwargs['body'])['clOrdId'] == ref
    if not accepted:
        wire.http.getresponse.side_effect = [reply(EXISTING | {'clOrdId': ref})]
        assert run(receipt['lookup'].removeprefix('vt '), '') == 0
        assert 'clOrdId=' + ref in wire.http.request.call_args.args[1]


def test_identical_prefixes_keep_distinct_protection(capsys: pytest.CaptureFixture[str]) -> None:
    def attached(ref: str) -> list[str]:
        assert run(SPLIT + ' --client-id ' + ref, '') == 0
        order = json.loads(capsys.readouterr().out)['order']
        assert order['clOrdId'] == ref
        return [item['attachAlgoClOrdId'] for item in order['attachAlgoOrds']]

    one = 'M' * 31 + '1'
    first = attached(one)
    assert first == attached(one)
    assert len(set(first + attached('M' * 31 + '2'))) == 6


@pytest.mark.parametrize(
    ('command', 'bad'),
    [
        (LONG, 'a' * 33),
        (LONG, 'with-dash'),
        (fx.place('okx'), 'a' * 33),
        (fx.place('gate'), 't-' + 'b' * 29),
        (fx.place('gate'), 'unprefixed'),
        (fx.place('binance'), 'b' * 37),
        (fx.place('bybit'), 'unsafe:format'),
    ],
)
def test_bad_reference(command: str, bad: str, wire: Mock) -> None:
    with pytest.raises(SystemExit) as result:
        run(command + ' --client-id ' + bad)
    assert result.value.code == 2
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


def test_spot_python_preview() -> None:
    async def preview() -> None:
        async with create_exchange('bybit', product='spot') as client:
            result = await client.trade.place_order(
                symbol='BTCUSDT',
                side='buy',
                unit='base',
                quantity='0.5',
                order_type='limit',
                price='100',
                client_id='Order_1',
            )
            assert result.final['clOrdId'] == 'Order_1'

    asyncio.run(preview())
