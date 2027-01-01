"""Synthetic Classic swap closes and strategy receipts, one write per intent."""

import json

import pytest

from tests import test_inverse as inv
from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_htx import ok
from tests.test_htx_coin_algo import SYM, TP, TRACK, TRIGGER, P, page
from tests.test_htx_coin_batch import PRE


SIZE = SYM + ' --quantity 2 --unit contract --margin-mode native --position-side long'
TP_REQ = P + 'place-algo-order' + SIZE + ' --tp 120 --tp-limit 119'
SL_REQ = P + 'place-algo-order' + SIZE + ' --sl 85 --sl-limit 80'
UP = (
    P
    + 'place-trigger-order'
    + SIZE
    + ' --side buy --order-type limit --price 109 --trigger-direction up --trigger-type last --trigger-price 110'
)
TRAIL = (
    P
    + 'place-trailing-stop'
    + SIZE
    + ' --activation-price 110 --trigger-type native --price-match optimal_5 --callback-pct 1.75'
)
CANCEL = P + 'cancel-algo-order' + SYM + ' --algo-id 22'
ID = {'order_id': 22, 'order_id_str': '22'}
POS = inv.HT | {'available': 2, 'direction': 'buy'}
ACCOUNT = ok([inv.HT | {'lever_rate': 3, 'positions': [POS]}])


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'htx', inv.HOSTS['htx'])
    api.login()
    return api


@pytest.mark.parametrize(('cmd', 'leg'), [(TP_REQ, 'tp'), (SL_REQ, 'sl')])
def test_protection(api: Wire, capsys: pytest.CaptureFixture[str], cmd: str, leg: str) -> None:
    assert run(cmd, '') == 0
    assert not api.calls
    preview = json.loads(capsys.readouterr().out)
    api.reply(*PRE, ACCOUNT, ok({leg + '_order': ID}))
    assert run(cmd) == 0
    assert '/swap_tpsl_order?' in api.calls[-1][1]
    assert (
        preview['nativeOrder']
        == api.body()
        == {
            'contract_code': 'BTC-USD',
            'volume': 2,
            'direction': 'sell',
            leg + '_order_price_type': 'limit',
            leg + '_order_price': '119' if leg == 'tp' else '80',
            leg + '_trigger_price': '120' if leg == 'tp' else '85',
        }
    )
    (entry,) = json.loads(capsys.readouterr().out)['results']
    assert 'algoClOrdId' not in entry
    assert (
        entry['lookup']
        == 'vt --venue htx --product coin_perpetual trade get-algo-order --symbol BTC-USD --algo-id 22'
    )


@pytest.mark.parametrize(
    ('cmd', 'suffix', 'name'), [(UP, ' --trigger', 'trigger'), (TRAIL, ' --trailing', 'track')]
)
def test_native_conditional(
    api: Wire, capsys: pytest.CaptureFixture[str], cmd: str, suffix: str, name: str
) -> None:
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.reply(*PRE, ACCOUNT, *PRE, ok(ID))
    assert run(cmd) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply['lookup'].endswith('--algo-id 22' + suffix)
    assert 'algoClOrdId' not in reply
    assert '/swap-api/v1/swap_' + name + '_order?' in api.calls[-1][1]
    common = {'contract_code': 'BTC-USD', 'volume': 2}
    if name == 'trigger':
        assert api.body() == common | {
            'direction': 'buy',
            'offset': 'open',
            'trigger_type': 'ge',
            'trigger_price': '110',
            'order_price_type': 'limit',
            'order_price': '109',
            'lever_rate': 3,
        }
    else:
        assert api.body() == common | {
            'direction': 'sell',
            'offset': 'close',
            'order_price_type': 'optimal_5',
            'callback_rate': '0.0175',
            'active_price': '110',
        }


@pytest.mark.parametrize(
    ('leg', 'suffix', 'name'),
    [(TP, '', 'tpsl'), (TRIGGER, ' --trigger', 'trigger'), (TRACK, ' --trailing', 'track')],
)
def test_cancel(
    api: Wire, capsys: pytest.CaptureFixture[str], leg: dict[str, object], suffix: str, name: str
) -> None:
    api.reply(*PRE, page(leg | {'status': 2}), ok({'errors': [], 'successes': '22'}))
    assert run(CANCEL + suffix) == 0
    assert '/swap_' + name + '_cancel?' in api.calls[-1][1]
    assert api.body() == {'contract_code': 'BTC-USD', 'order_id': '22'}
    assert json.loads(capsys.readouterr().out)['results'][0]['lookup'].endswith(
        '--algo-id 22' + suffix
    )


@pytest.mark.parametrize('cmd', [TP_REQ, UP.replace('buy', 'sell'), TRAIL])
def test_close_scope(api: Wire, cmd: str) -> None:
    api.reply(*PRE, ok([inv.HT | {'lever_rate': 3, 'positions': [POS | {'available': 1}]}]))
    assert run(cmd) == 1
    assert 'account_position_info?' in api.calls[-1][1]


@pytest.mark.parametrize(
    'response',
    [
        ok({'sl_order': ID}),
        ok({'tp_order': ID, 'sl_order': ID}),
        ok({'tp_order': ID | {'order_id_str': '13'}}),
        TimeoutError(),
    ],
)
def test_unverified(api: Wire, response: object, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(*PRE, ACCOUNT, response)
    assert run(TP_REQ) == 6
    result = json.loads(capsys.readouterr().out)['results'][0]
    assert 'get-open-algo-orders' in result['lookup']
    assert len(api.calls) == 5


def test_capability_boundaries(api: Wire) -> None:
    for cmd in (
        TP_REQ + ' --sl 80 --sl-limit 78',
        TP_REQ + ' --tp-type mark',
        TP_REQ.replace(' --tp-limit 119', ''),
        UP.replace('last', 'mark'),
        TRAIL.replace('native --position', 'cross --position'),
    ):
        assert run(cmd, '') == 3
    assert run(TRAIL.replace('1.75', '0.01'), '') == 1
    with pytest.raises(SystemExit) as error:
        run(TRAIL.replace(' --activation-price 110', ''), '')
    assert error.value.code == 2
    assert not api.calls


@pytest.mark.parametrize(('cmd', 'flag'), [(UP, '--trigger'), (TRAIL, '--trailing')])
def test_uncertain_strategy(
    api: Wire, cmd: str, flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply(*PRE, ACCOUNT, *PRE, TimeoutError())
    assert run(cmd) == 6
    report = json.loads(capsys.readouterr().out)
    assert report['lookup'].endswith('get-open-algo-orders --symbol BTC-USD ' + flag)
    assert len(api.calls) == 8


def test_no_implicit_venue_mode(api: Wire) -> None:
    assert (
        run(TRAIL.replace('coin_perpetual', 'usdt_perpetual').replace('BTC-USD', 'BTC-USDT'), '')
        == 3
    )
    assert not api.calls
