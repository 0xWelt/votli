import asyncio
import json
import time
from typing import TYPE_CHECKING

import pytest

from votli import Binance, create_exchange
from votli.core import models as m
from votli.core.rest import one, rows

from tests.fixtures.binance import product
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row

SYMBOL = 'BTCUSDT'
TOPIC = 'btcusdt@markPrice@1s'
INFO = {'symbols': [product()]}


def payload(**fields: object) -> Row:
    now = time.time_ns() // 1_000_000
    return {
        'stream': TOPIC,
        'data': {
            's': SYMBOL,
            'e': 'markPriceUpdate',
            'p': '300',
            'i': '301',
            'P': '302',
            'r': '-0.002',
            'E': now,
            'T': now + 600000,
            'st': 1,
            **fields,
        },
    }


def test_one_subscription_three_native_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    api.reply(INFO, INFO, INFO)
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        async with Binance() as ex:
            mark = ex.market.watch_mark_price(symbol=SYMBOL, follow=True)
            index = ex.market.watch_index_price(symbol=SYMBOL, follow=True)
            rate = ex.market.watch_funding_rate(symbol=SYMBOL, follow=True)
            tasks = [asyncio.create_task(anext(stream)) for stream in (mark, index, rate)]
            assert await ws.request() == {'method': 'SUBSCRIBE', 'params': [TOPIC], 'id': 1}
            ws.push({'id': 1, 'result': None}, payload())
            await asyncio.wait_for(asyncio.gather(*tasks), 3)
            with ex.using_transport('ws'):
                a = (await ex.market.get_mark_price(symbol=SYMBOL)).final
                b = (await ex.market.get_index_price(symbol=SYMBOL)).final
                c = (await ex.market.get_funding_rate(symbol=SYMBOL)).final
            assert one(rows(a['data']))['price'] == '300'
            assert one(rows(b['data']))['price'] == '301'
            funding = one(rows(c['data']))
            assert funding['sourceField'] == 'r'
            assert funding['rate'] == '-0.002'
            assert a['transport'] == b['transport'] == c['transport'] == 'ws'
            assert ws.sent.empty()
            for stream in (mark, index, rate):
                await stream.aclose()

    asyncio.run(check())
    assert ws.opened == ['wss://fstream.binance.com/market/stream']
    for name in ('spot', 'usdc_perpetual', 'coin_perpetual', 'usdt_futures'):
        assert not create_exchange('binance', product=name).capabilities.supports(m.WatchMarkPrice)


@pytest.mark.parametrize(
    'fields', [{'st': 2}, {'s': 'BTCUSDC'}, {'E': 0}, {'e': 'trade'}, {'i': ''}]
)
def test_never_use_a_different_field_or_market(
    fields: dict[str, object], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    api.reply(INFO)
    ws = Script()
    ws.install(monkeypatch)
    ws.push({'result': None, 'id': 1}, payload(**fields))
    assert run('--venue binance market watch-index-price --symbol ' + SYMBOL, '--duration 2') == 1
    assert 'data' not in json.loads(capsys.readouterr().out)


def test_invalid_scope_no_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    api.reply({'symbols': [product(contractType='CURRENT_QUARTER')]})
    ws = Script()
    ws.install(monkeypatch)
    assert run('--venue binance market watch-mark-price --symbol ' + SYMBOL, '') == 3
    assert not ws.opened
