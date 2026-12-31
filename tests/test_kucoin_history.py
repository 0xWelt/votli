"""KuCoin Classic private, bounded trade history with synthetic pages."""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from votli import KuCoin
from votli.cex.kucoin import read

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_kucoin import MS, SYM, good


COMMAND = f'--venue kucoin trade get-fill-history --symbol {SYM}'
FIRST = MS - 7 * 86_400_000 + 1


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'kucoin', 'api-futures.kucoin.com')
    wire.login()
    monkeypatch.setattr(read.time, 'time_ns', lambda: MS * 1_000_000)
    monkeypatch.setattr(read, 'sleep', AsyncMock())
    return wire


def fill(index: int, stamp: int = MS) -> dict[str, object]:
    return {
        'symbol': SYM,
        'orderId': '7',
        'tradeId': str(index),
        'createdAt': stamp,
        'tradeTime': stamp * 1_000_000 + index,
        'side': 'buy',
        'size': 1,
        'price': '27500.01',
        'fee': '-0.0000411',
        'feeCurrency': 'USDT',
        'debug': 'PRIVATE',
    }


def page(*items: dict[str, object], **changes: object) -> dict[str, object]:
    n = len(items)
    return good(
        {
            'currentPage': 1,
            'pageSize': 50,
            'totalNum': n,
            'totalPage': (n + 49) // 50,
            'items': items,
            **changes,
        }
    )


def first_page() -> dict[str, object]:
    return page(*(fill(i) for i in range(1, 51)), totalNum=51, totalPage=2)


def test_export(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(first_page(), page(fill(51, FIRST), currentPage=2, totalNum=51, totalPage=2))
    assert run(COMMAND, '--export-dir .') == 0
    assert len(api.calls) == 2
    for i, (method, url, _, _) in enumerate(api.calls):
        assert method == 'GET'
        assert url.split('?')[0] == 'https://api-futures.kucoin.com/api/v1/fills'
        assert api.params(i) == {
            'symbol': [SYM],
            'startAt': [str(FIRST)],
            'endAt': [str(MS)],
            'currentPage': [str(i + 1)],
            'pageSize': ['50'],
        }
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 51
    assert 'data' not in result
    content = Path(result['file']).read_text()
    assert 'PRIVATE' not in content
    rows = json.loads(content)['data']
    assert [r['tradeId'] for r in rows] == [str(i) for i in range(1, 52)]
    assert rows[-1] == {k: v for k, v in fill(51, FIRST).items() if k != 'debug'}


def test_empty_history(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    async def empty() -> None:
        async with KuCoin() as client:
            result = await client.trade.get_fill_history(symbol=SYM)
        assert result.code == 0
        assert result.final['instId'] == SYM
        assert result.final['startMs'] == FIRST
        assert result.final['endMs'] == MS + 1
        assert result.final['source'] == '/api/v1/fills'
        assert result.final['kind'] == 'fills'
        assert result.final['quantityUnit'] == 'contract'
        assert result.final['data'] == []
        assert result.final['count'] == 0

    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(page())
    asyncio.run(empty())


@pytest.mark.parametrize(
    'invalid',
    [
        page(fill(1), currentPage=2),
        page(fill(1), totalPage=0),
        page(fill(1), totalNum=True),
        page(fill(1), totalNum=2),
        page(fill(1), totalNum=10001),
        page(fill(1), pageSize=49),
        page(fill(1, FIRST - 1)),
        page(fill(1, MS + 1)),
        page(fill(1) | {'symbol': 'ETHUSDTM'}),
        page(fill(1) | {'side': 'unknown'}),
        page(fill(1) | {'settleCurrency': 'USDC'}),
        page(fill(1) | {'tradeId': ''}),
        page(fill(1) | {'fee': None}),
    ],
)
def test_invalid_page(api: Wire, invalid: object) -> None:
    api.reply(invalid)
    assert run(COMMAND, '--export-dir .') == 1
    assert not list(Path().glob('vt-*.json'))


@pytest.mark.parametrize(
    'reply',
    [
        page(fill(1), currentPage=2, totalNum=51, totalPage=2),
        page(fill(51), fill(52), currentPage=2, totalNum=52, totalPage=2),
        TimeoutError(),
    ],
)
def test_unstable_archive(api: Wire, reply: object) -> None:
    api.reply(first_page(), reply)
    assert run(COMMAND, '--export-dir .') == 1
    assert len(api.calls) == 2
    assert not list(Path().glob('vt-*.json'))


@pytest.mark.parametrize(
    ('product', 'symbol'),
    [('spot', 'BTC-USDT'), ('usdc_perpetual', 'XBTUSDCM'), ('coin_perpetual', 'XBTUSDM')],
)
def test_no_implicit_history(api: Wire, product: str, symbol: str) -> None:
    assert (
        run(f'--venue kucoin --product {product} trade get-fill-history --symbol {symbol}', '') == 3
    )
    assert not api.calls
