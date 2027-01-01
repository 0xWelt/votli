"""USD linear, inverse and perpetual-style deliveries share an OKX catalog."""

import asyncio
import json
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures.delivery import DATA, DATE, OKX
from tests.fixtures.inverse import ok
from tests.helpers import PRODUCT, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives.models import Instrument


PREFIX = '--venue okx --product usd_futures '
NORMAL = 'BTC-USD_UM-991225'
XPERP = 'BTC-USD_UM_XPERP-991225'


def listing(symbol: str = NORMAL, rule: str = 'normal') -> Row:
    return PRODUCT | {
        'instType': 'FUTURES',
        'instId': symbol,
        'instFamily': symbol.rsplit('-', 1)[0],
        'uly': 'BTC-USD',
        'ctVal': '0.01',
        'ctMult': '2',
        'ctValCcy': 'BTC',
        'settleCcy': 'USD',
        'expTime': str(DATE),
        'ruleType': rule,
    }


@pytest.mark.parametrize(
    ('symbol', 'rule'), [(NORMAL, 'normal'), (XPERP, 'xperp'), (XPERP, 'pre_market')]
)
def test_delivery(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], symbol: str, rule: str
) -> None:
    wire = Wire(monkeypatch, 'okx', 'openapi.okx.com')
    contract = listing(symbol, rule)
    wire.reply(
        ok(contract),
        {'code': '0', 'data': [DATA[OKX], PRODUCT, contract]},
        ok(contract),
        ok({'instId': 'BTC-USD', 'idxPx': '50', 'ts': str(DATE)}),
    )

    async def get() -> Instrument:
        async with create_exchange('okx', product='usd_futures') as session:
            assert session.network().account is None
            return await session.market.get_instrument(symbol)

    spec = asyncio.run(get())
    assert spec.expires_at == DATE
    assert spec.settle == spec.quote == 'USD'
    assert spec.contract_value_currency == spec.base == 'BTC'
    assert spec.contract_size == Decimal('0.02')
    assert not spec.inverse
    assert wire.params() == {'instType': ['FUTURES'], 'instId': [symbol]}
    assert run(PREFIX + 'market get-instruments', '') == 0
    page = json.loads(capsys.readouterr().out)
    assert page['data'] == [spec.model_dump(mode='json')]
    assert page['data'][0]['rule_type'] == rule
    assert page['exclusionReasons'] == {'product': 2}
    assert run(PREFIX + 'market get-index-price --symbol ' + symbol, '') == 0
    assert wire.params() == {'instId': ['BTC-USD']}
    assert json.loads(capsys.readouterr().out)['data'][0]['symbol'] == symbol
    assert all(
        method == 'GET' and not body and 'OK-ACCESS-KEY' not in headers
        for method, _, headers, body in wire.calls
    )


@pytest.mark.parametrize(
    'change',
    [
        {'instType': 'SWAP'},
        {'ctType': 'inverse'},
        {'instId': XPERP},
        {'settleCcy': 'BTC'},
        {'instFamily': 'BTC-USD'},
        {'ctValCcy': 'USD'},
        {'uly': 'BTC-USDT'},
        {'ruleType': 'pre_market'},
        {'state': 'suspend'},
        {'ctMult': '0'},
        {'expTime': str(DATE + 86400000)},
        {'minSz': '0.0005'},
    ],
)
def test_reject_mismatch(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    wire = Wire(monkeypatch, 'okx', 'openapi.okx.com')
    wire.reply(ok(listing() | change))
    assert run(PREFIX + 'market get-order-book --symbol ' + NORMAL, '') == 1
    assert len(wire.calls) == 1


def test_isolate_usd(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    wire = Wire(monkeypatch, 'okx', 'openapi.okx.com')
    assert run(PREFIX + 'account get-balance', '') == 3
    assert run(PREFIX + 'trade place-order') == 3
    assert run(PREFIX + 'market get-funding-rate --symbol ' + XPERP, '') == 3
    with pytest.raises(SystemExit):
        run(PREFIX + 'market get-instrument --symbol ' + OKX, '')
    with pytest.raises(SystemExit):
        run('--product coin_futures market get-instrument --symbol ' + NORMAL, '')
    assert not wire.calls
    capsys.readouterr()
    ticker = {'instType': 'FUTURES', 'instId': NORMAL, 'last': '40', 'ts': str(DATE)}
    wire.reply(
        ok(listing()), ok(ticker), ok(listing()), ok(ticker | {'instId': OKX}), ok(listing(XPERP))
    )
    cmd = PREFIX + 'market get-ticker --symbol '
    assert run(cmd + NORMAL, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['last'] == '40'
    assert run(cmd + NORMAL, '') == 1
    assert run(cmd + XPERP, '') == 1
    assert len(wire.calls) == 5
