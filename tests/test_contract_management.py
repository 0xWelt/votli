"""Check contract-count management without loading account configuration."""

import json
from urllib.parse import urlsplit

import pytest

from tests.fixtures import delivery as d
from tests.fixtures import inverse as inv
from tests.fixtures import kucoin as ka
from tests.fixtures import kucoin as kb
from tests.fixtures import kucoin as ku
from tests.fixtures import kucoin_stops as ks
from tests.fixtures import mexc as mb
from tests.fixtures import mexc as mp
from tests.fixtures import mexc as mx
from tests.fixtures import mexc_stops as ms
from tests.fixtures.usdc import HOSTS, P
from tests.helpers import run
from tests.rest_helpers import Wire


def kucoin_cases() -> list[tuple[str, list[object], str]]:
    base = [ku.SPEC, ku.SPEC, ku.MODE]
    opened = [*base, ku.MARGIN]
    held = [*opened, [ks.HEDGE]]
    return [
        (kb.OPEN, opened, 'v1/orders/multi'),
        (kb.STOPS, held, 'v1/orders/multi'),
        (ks.PROTECT + ' --tp 94', held, 'v1/orders'),
        (ks.CANCEL, [*base, ks.ALGO], 'v1/orders/1234'),
        (ks.SELL, [*opened, ku.SPEC, ku.SPEC], 'v1/orders'),
        (ka.CLOSE, [ku.SPEC, ku.MODE, ku.MARGIN, [ka.HEDGE]], 'v1/orders'),
        (ka.CANCEL + 'ordinary', [ku.SPEC, ka.active(ku.ORDER)['data']], 'v3/orders'),
        (ka.CANCEL + 'algo', [ku.SPEC, ka.active(ks.ALGO)['data']], 'v1/stopOrders'),
    ]


def mexc_cases() -> list[tuple[str, list[object], str]]:
    base = [mx.SPEC, mx.TICK, 1]
    held = [*base, [mx.POS]]
    return [
        (mb.CMD, [*base, [mx.LEVEL]], 'order/submit_batch'),
        (
            mx.F
            + 'trade amend-order --symbol BTC_USDT --order-id 1234 --price 51000 --quantity 2 --unit contract',
            [*base, mx.ORDER],
            'order/change_limit_order',
        ),
        (
            mx.F + 'trade cancel-order --symbol BTC_USDT --order-ids 1234 1235',
            [*base, mx.ORDER, mx.ORDER | {'orderId': '1235'}],
            'order/cancel',
        ),
        (ms.TP, [*held, []], 'stoporder/place'),
        (ms.AMEND, [*held, [ms.PLAN]], 'stoporder/change_plan_price'),
        (ms.CANCEL, [*base, [ms.STOP]], 'stoporder/cancel'),
        (mp.OPEN, [*base, [mx.LEVEL], mx.SPEC, mx.TICK], 'planorder/place/v2'),
        (
            mp.TRAIL + ' --position-mode one-way --activation-price 45000',
            [mx.SPEC, mx.TICK, 2, [mx.POS | {'leverage': 6}], mx.SPEC, mx.TICK],
            'trackorder/place',
        ),
        (mb.CANCEL + 'ordinary', [mx.SPEC, [mx.ORDER]], 'order/cancel_all'),
        (mb.CANCEL + 'tp-sl', [mx.SPEC, [mb.PENDING]], 'stoporder/cancel_all'),
    ]


@pytest.mark.parametrize(('command', 'steps', 'route'), kucoin_cases() + mexc_cases())
@pytest.mark.parametrize('product', ['usdc_perpetual', 'coin_perpetual'])
def test_ambiguous_writes(
    product: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    steps: list[object],
    route: str,
) -> None:
    venue = 'kucoin' if 'kucoin' in command else 'mexc'
    api = Wire(monkeypatch, venue, HOSTS[venue])
    inverse = product == 'coin_perpetual'
    quote = 'USD' if inverse else 'USDC'
    cmd = f'--product {product} ' + command.replace('USDT', quote)
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    good = ku.good if venue == 'kucoin' else mx.good
    replies = []
    for item in steps:
        if inverse and item == ku.SPEC:
            replies.append(ku.good(inv.KU))
        elif inverse and item == mx.SPEC:
            replies.append(mx.good(inv.MX))
        else:
            replies.append(good(json.loads(json.dumps(item).replace('USDT', quote))))
    api.reply(*replies, TimeoutError())
    assert run(cmd) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'unknown'
    assert result['product'] == product
    if 'cancel-all-orders' in cmd:
        assert result['scope'] == 'symbol'
    else:
        assert result['quantityUnit'] == 'contract'
    assert f'vt --venue {venue} --product {product} ' in str(result)
    assert f'vt --venue {venue} trade' not in str(result)
    assert 'USDT' not in str(api.calls)
    assert len([m for m, _, _, _ in api.calls if m != 'GET']) == 1
    assert urlsplit(api.calls[-1][1]).path.endswith('/' + route)
    assert not api.queue
    if 'cancel-all-orders' in cmd:
        assert (
            inv.SYMBOLS[venue] if inverse else ('XBTUSDCM' if venue == 'kucoin' else 'BTC_USDC')
        ) in str(api.calls[-1])


@pytest.mark.parametrize(
    ('command', 'reply'), [(ks.LOOKUP, ku.good(ks.ALGO)), (ms.LOOKUP, mx.good([ms.STOP]))]
)
def test_usdc_strategy_lookup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str, reply: object
) -> None:
    venue = 'kucoin' if 'kucoin' in command else 'mexc'
    api = Wire(monkeypatch, venue, HOSTS[venue])
    api.login()
    api.reply(json.loads(json.dumps(reply).replace('USDT', 'USDC')))
    assert run(P + command.replace('USDT', 'USDC'), '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['quantityUnit'] == 'contract'
    assert report['data'][0]['symbol'] in ('BTC_USDC', 'XBTUSDCM')


@pytest.mark.parametrize(
    ('raw', 'wrong'), [(ka.CANCEL + 'algo', 'XBTUSDTM'), (mb.CANCEL + 'ordinary', 'BTC_USDT')]
)
def test_cancel_requires_validated_usdc_contract(
    monkeypatch: pytest.MonkeyPatch, raw: str, wrong: str
) -> None:
    venue = 'kucoin' if 'kucoin' in raw else 'mexc'
    api = Wire(monkeypatch, venue, HOSTS[venue])
    for symbol in (wrong, 'ALL'):
        with pytest.raises(SystemExit) as failure:
            run(P + raw.replace(wrong, symbol))
        assert failure.value.code == 2
    assert not api.calls


@pytest.mark.parametrize(('command', 'steps', 'route'), kucoin_cases())
def test_kucoin_delivery(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    steps: list[object],
    route: str,
) -> None:
    api = d.intercepted(monkeypatch, d.KUCOIN)
    api.login()
    cmd = '--product coin_futures ' + command.replace('XBTUSDTM', d.KUCOIN)
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    for item in steps:
        if item == ku.SPEC:
            api.reply(ku.good(d.DATA[d.KUCOIN]))
        else:
            api.reply(
                ku.good(
                    json.loads(
                        json.dumps(item).replace('XBTUSDTM', d.KUCOIN).replace('USDT', 'USD')
                    )
                )
            )
    api.reply(TimeoutError())
    assert run(cmd) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'coin_futures'
    assert 'vt --venue kucoin --product coin_futures ' in str(result)
    assert 'XBTUSDTM' not in str(api.calls)
    assert sum(m != 'GET' for m, *_ in api.calls) == 1
    assert urlsplit(api.calls[-1][1]).path.endswith('/' + route)
    assert not api.queue


def test_kucoin_delivery_strategy(monkeypatch: pytest.MonkeyPatch) -> None:
    api = d.intercepted(monkeypatch, d.KUCOIN)
    api.login()
    cmd = '--product coin_futures ' + ks.LOOKUP.replace('XBTUSDTM', d.KUCOIN)
    api.reply(ku.good(ks.ALGO | {'symbol': d.KUCOIN}), ku.good(ks.ALGO | {'symbol': 'XBTUSDM'}))
    assert run(cmd, '') == 0
    assert run(cmd, '') == 1
