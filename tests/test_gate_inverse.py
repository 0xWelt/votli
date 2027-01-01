"""BTC-settled Gate actions must use one native request under the BTC prefix."""

import json
from urllib.parse import urlsplit

import pytest

from tests.fixtures import amend_batch as amend
from tests.fixtures import cancel_all as cancel
from tests.fixtures import close_position as close
from tests.fixtures import gate as ga
from tests.fixtures import inverse as inv
from tests.fixtures import trailing as trail
from tests.fixtures import triggers as trigger
from tests.helpers import run
from tests.rest_helpers import Wire


SYMBOL = 'BTC_USD'
PATH = '/api/v4/futures/btc/'


def cases() -> list[tuple[str, list[object], str]]:
    base: list[object] = [ga.PRODUCT, [ga.TICKER], ga.ACCOUNT]
    held = base + [ga.SHORT]
    return [
        (ga.BATCH, held, 'batch_orders'),
        (ga.STOP, held, 'price_orders'),
        (
            ga.STOP.replace('place-algo', 'amend-algo') + ' --algo-id 123',
            held + [ga.PLAN],
            'price_orders/amend/123',
        ),
        (
            ga.PREFIX + 'trade cancel-algo-order' + ga.SUFFIX + ' --algo-id 123',
            base + [ga.PLAN],
            'price_orders/123',
        ),
        (ga.AMEND, base + [ga.ORDER], 'orders/123'),
        (amend.cmd('gate'), amend.preflight('gate'), 'batch_amend_orders'),
        (ga.CANCEL + ' 234', base + [ga.ORDER, ga.ORDER | {'id': 234}], 'batch_cancel_orders'),
        (cancel.command('gate', 'ordinary'), [ga.PRODUCT, [ga.ORDER]], 'orders'),
        (cancel.command('gate', 'algo'), [ga.PRODUCT, [ga.PLAN]], 'price_orders'),
        (close.command('gate'), [ga.PRODUCT, ga.ACCOUNT, ga.SHORT], 'orders'),
        (trigger.command('gate'), held + base[:2], 'price_orders'),
        (trail.command('gate'), held + base[:2], 'autoorder/v1/trail/create'),
    ]


@pytest.mark.parametrize(('command', 'steps', 'path'), cases())
def test_btc_only(
    command: str,
    steps: list[object],
    path: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = Wire(monkeypatch, 'gate', inv.HOSTS['gate'])
    cmd = inv.P + command.replace(ga.SYMBOL, SYMBOL).replace('1.5', '2').replace(
        '1.7', '3'
    ).replace('1.1', '1')
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    pages = (
        json.dumps(steps)
        .replace(json.dumps(ga.PRODUCT), json.dumps(inv.GA))
        .replace(ga.SYMBOL, SYMBOL)
        .replace('"USDT"', '"BTC"')
        .replace('"-5.2"', '"-5"')
        .replace('"-1.5"', '"-2"')
    )
    api.reply(*json.loads(pages), TimeoutError())
    assert run(cmd) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'unknown'
    assert 'vt --venue gate --product coin_perpetual ' in str(result)
    assert 'vt --venue gate trade' not in str(result)
    assert all(urlsplit(u).path.startswith(PATH) for _, u, _, _ in api.calls)
    assert [urlsplit(u).path for m, u, _, _ in api.calls if m != 'GET'] == [PATH + path]
    assert not api.queue
    ga.verify_signature(api.calls[-1])


def test_wrong_account(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'gate', inv.HOSTS['gate'])
    api.login()
    api.reply(inv.GA, ga.ACCOUNT)
    assert run(inv.P + close.command('gate').replace(ga.SYMBOL, SYMBOL)) == 1
    assert all(m == 'GET' for m, _, _, _ in api.calls)


def test_strategy_detail(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'gate', inv.HOSTS['gate'])
    api.login()
    api.reply(ga.PLAN | {'initial': {'contract': SYMBOL}}, ga.PLAN)
    cmd = inv.P + '--venue gate trade get-algo-order --symbol BTC_USD --algo-id 123'
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['initial']['contract'] == SYMBOL
    assert urlsplit(api.calls[0][1]).path == PATH + 'price_orders/123'
    assert run(cmd, '') == 1
