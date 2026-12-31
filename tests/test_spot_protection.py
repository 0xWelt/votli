"""Cash protection stays on the native order request, even on ambiguous responses."""

import json
from typing import TYPE_CHECKING

import pytest

from votli import SPOT_VENUES

from tests import spot_fixtures as fx
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock


def exchange(v: str, monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(SPOT_VENUES[v], 'new_id', staticmethod(lambda: fx.NATIVE[v]))
    return Wire(monkeypatch, v, fx.ORIGINS[v])


@pytest.fixture(params=['okx', 'bybit'])
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    return exchange(request.param, monkeypatch)


@pytest.mark.parametrize('case', ['accepted', 'timeout'])
@pytest.mark.parametrize('side', ['buy', 'sell'])
def test_native_children(
    api: Wire, side: str, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    v = api.venue
    tp, sl = ('110', '90') if side == 'buy' else ('90', '110')
    cmd = (
        fx.place(v).replace('side buy', 'side ' + side)
        + f' --tp {tp} --sl {sl} --sl-limit {sl} --tp-type last'
    )
    assert run(cmd, '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['protection'] == 'attached'
    assert not api.calls
    api.login()
    api.reply(fx.product(v), fx.ack(v) if case == 'accepted' else TimeoutError())
    assert run(cmd) == (0 if case == 'accepted' else 6)
    result = json.loads(capsys.readouterr().out)
    assert result['protectionVerified'] is False
    assert result['status'] == ('accepted' if case == 'accepted' else 'unknown')
    assert [c[0] for c in api.calls] == ['GET', 'POST']
    body = api.body()
    assert body == preview['order']
    if v == 'okx':
        assert body['attachAlgoOrds'] == [
            {
                'tpTriggerPx': tp,
                'tpTriggerPxType': 'last',
                'tpOrdPx': '-1',
                'slTriggerPx': sl,
                'slTriggerPxType': 'last',
                'slOrdPx': sl,
            }
        ]
    else:
        assert body['takeProfit'] == tp
        assert body['stopLoss'] == sl
        assert body['slLimitPrice'] == sl
        assert body['slOrderType'] == 'Limit'
        assert body['tpOrderType'] == 'Market'
        assert not {'tpLimitPrice', 'slTriggerBy', 'tpTriggerBy', 'tpslMode'} & body.keys()


@pytest.mark.parametrize(
    'args', ['--tp 90', '--sl 100', '--tp-limit 120', '--sl-type last', '--sl 0']
)
def test_invalid_legs(api: Wire, args: str) -> None:
    with pytest.raises(SystemExit):
        run(fx.place(api.venue) + ' ' + args)
    assert not api.calls


def test_no_substitution(api: Wire, wire: Mock) -> None:
    v = api.venue
    assert run(fx.place(v) + ' --tp 110 --tp-type mark') == 3
    assert run(fx.place(v).replace('limit', 'market').replace('--price 100', '--tp 110')) == 3
    assert not api.calls
    api.reply(fx.product(v))
    assert run(fx.place(v) + ' --sl 90 --sl-limit 89.001') == 1
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    ('side', 'unit', 'leg'), [('sell', 'base', '--tp 95'), ('buy', 'quote', '--sl 95')]
)
def test_market_reference(
    side: str,
    unit: str,
    leg: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = exchange('okx', monkeypatch)
    cmd = (
        fx.prefix('okx')
        + f'trade place-order --symbol BTC-USDT --side {side} --order-type market --unit {unit} --quantity 5 {leg}'
    )
    api.reply(fx.product('okx'), fx.tick('okx'))
    assert run(cmd, '--check') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['referenceLastPrice'] == '100'
    assert plan['order']['tgtCcy'] == unit + '_ccy'
    assert len(plan['order']['attachAlgoOrds'][0]) == 3
    api.reply(fx.product('okx'), fx.tick('okx'))
    assert run(cmd.replace('95', '105')) == 1
    assert all(call[0] == 'GET' for call in api.calls)


def test_parent_readback(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    item = fx.record(v)
    if v == 'okx':
        item.update(
            attachAlgoOrds=[{'tpTriggerPx': '108', 'failCode': '51000', 'secret': 'forbidden'}]
        )
    else:
        item.update(takeProfit='108', tpOrderType='Market', other='forbidden')
    api.reply(fx.listing(v, item, detail=True))
    assert run(fx.prefix(v) + f'trade get-order --symbol {fx.SYMBOLS[v]} --order-id 123', '') == 0
    output = capsys.readouterr().out
    assert 'forbidden' not in output
    record = json.loads(output)['data'][0]
    if v == 'okx':
        assert record['attachAlgoOrds'] == [{'tpTriggerPx': '108', 'failCode': '51000'}]
    else:
        assert record['takeProfit'] == '108'
        assert record['tpOrderType'] == 'Market'


def test_unsupported_attachment(monkeypatch: pytest.MonkeyPatch) -> None:
    api = exchange('binance', monkeypatch)
    assert (
        run(
            fx.place('binance').replace('limit --side buy --price 100', 'market --side buy')
            + ' --sl 90'
        )
        == 3
    )
    assert not api.calls


@pytest.mark.parametrize('venue', ['gate', 'bitget'])
def test_explicit_execution_limits(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = exchange(venue, monkeypatch)
    cmd = fx.place(venue) + ' --tp 110 --sl 90 --tp-limit 109'
    assert run(cmd) == 3
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(fx.product(venue), fx.ack(venue))
    assert run(cmd + ' --sl-limit 89') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['protectionVerified'] is False
    assert [call[0] for call in api.calls] == ['GET', 'POST']
    order = api.body()
    assert order == result['events'][0]['order']
    if venue == 'gate':
        assert order['stop_profit'] == {'trigger_price': '110', 'order_price': '109'}
        assert order['stop_loss'] == {'trigger_price': '90', 'order_price': '89'}
        detail = {
            'stop_profit': {'trigger_price': '110', 'order_price': '109', 'secret': 'forbidden'}
        }
    else:
        assert order['presetTakeProfitPrice'] == '110'
        assert order['executeTakeProfitPrice'] == '109'
        assert order['presetStopLossPrice'] == '90'
        assert order['executeStopLossPrice'] == '89'
        detail = {'presetTakeProfitPrice': '110', 'executeTakeProfitPrice': '109'}
    api.reply(fx.listing(venue, fx.record(venue) | detail, detail=True))
    assert (
        run(fx.prefix(venue) + f'trade get-order --symbol {fx.SYMBOLS[venue]} --order-id 123', '')
        == 0
    )
    report = capsys.readouterr().out
    assert 'forbidden' not in report
    current = json.loads(report)['data'][0]
    for key in detail:
        assert current[key] == order[key]


@pytest.mark.parametrize('venue', ['gate', 'bitget'])
def test_limit_exit_on_market_parent(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = exchange(venue, monkeypatch)
    cmd = (
        fx.prefix(venue)
        + f'trade place-order --symbol {fx.SYMBOLS[venue]} --side sell --order-type market --unit base --quantity 1 --sl 105 --sl-limit 106'
    )
    if venue == 'gate':
        assert run(cmd) == 3
        assert not api.calls
        return
    api.reply(fx.product(venue), fx.tick(venue))
    assert run(cmd, '--check') == 0
    order = json.loads(capsys.readouterr().out)['order']
    assert order['executeStopLossPrice'] == '106'
    assert 'price' not in order
    assert 'presetTakeProfitPrice' not in order
