"""Kalshi live and historical books use different fixed-point encodings."""

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli import create_exchange

from tests.fixtures.kalshi import EVENT, KEY, ONE, PREFIX, SYMBOL, connect
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


CMD = PREFIX + 'market get-candles' + KEY
START = 1700000040
END = START + 120
RANGE = f' --period-interval 1 --start-ts {START} --end-ts {END}'
PARENT = {'event': {'event_ticker': EVENT, 'series_ticker': 'SERIES'}}
OLD = {'open': '0.4300', 'high': '0.4800', 'low': '0.4200', 'close': '0.4700'}
NEW = {k + '_dollars': v for k, v in OLD.items()}
LIVE: Row = {
    'yes_bid': NEW,
    'yes_ask': NEW,
    'price': {},
    'volume_fp': '0.00',
    'open_interest_fp': '140.25',
    'end_period_ts': START,
}
ARCHIVE: Row = {
    'yes_bid': OLD,
    'yes_ask': OLD,
    'price': OLD | {'mean': '0.4600', 'previous': None},
    'volume': '2.45',
    'open_interest': '8.10',
    'end_period_ts': END,
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_live_series(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    last = LIVE | {
        'price': NEW | {'previous_dollars': '0.4000'},
        'volume_fp': '2.01',
        'end_period_ts': END,
    }
    api.reply(ONE, PARENT, {'ticker': SYMBOL, 'candlesticks': [LIVE, last]})
    assert run(CMD + RANGE, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['source'] == 'live'
    assert result['series'] == 'SERIES'
    assert result['priceBasis'] == 'YES'
    assert (result['startTs'], result['endTs']) == (START, END)
    assert result['timeBasis'] == 'period_end_inclusive'
    first, second = result['data']
    assert first['price'] == {}
    assert first['yesBid'] == OLD
    assert second['price'] == OLD | {'previous': '0.4000'}
    assert second['volume'] == '2.01'
    assert second['endPeriodTs'] == END
    assert urlsplit(api.calls[1][1]).path.endswith('/events/' + EVENT)
    assert urlsplit(api.calls[2][1]).path.endswith(
        '/series/SERIES/markets/' + SYMBOL + '/candlesticks'
    )
    assert api.params() == {
        'period_interval': ['1'],
        'start_ts': [str(START)],
        'end_ts': [str(END)],
    }


def test_archived_market(api: Wire) -> None:
    api.reply(ONE, {'ticker': SYMBOL, 'candlesticks': [ARCHIVE]})

    async def read() -> None:
        async with create_exchange('kalshi', product='prediction') as ex:
            result = await ex.market.get_candles(
                symbol=SYMBOL, source='historical', period_interval=60, start_ts=END, end_ts=END
            )
            assert result.final['source'] == 'historical'
            assert result.final['data'] == [
                {
                    'endPeriodTs': END,
                    'yesAsk': OLD,
                    'yesBid': OLD,
                    'price': OLD | {'mean': '0.4600'},
                    'volume': '2.45',
                    'openInterest': '8.10',
                }
            ]

    asyncio.run(read())
    assert len(api.calls) == 2
    assert urlsplit(api.calls[1][1]).path.endswith(
        '/historical/markets/' + SYMBOL + '/candlesticks'
    )


@pytest.mark.parametrize(
    'args',
    [
        RANGE.replace('interval 1', 'interval 5'),
        RANGE.replace(str(START), str(START * 1000)),
        RANGE.replace(str(END), str(START - 1)),
        RANGE.replace(str(END), str(START + 5001 * 60)),
    ],
)
def test_reject_invalid_time(api: Wire, args: str) -> None:
    with pytest.raises(SystemExit):
        run(CMD + args, '')
    assert not api.calls


@pytest.mark.parametrize(
    'entries',
    [
        [LIVE, LIVE],
        [ARCHIVE],
        *[
            [LIVE | patch]
            for patch in (
                {'end_period_ts': START - 1},
                {'end_period_ts': END + 1},
                {'price': {'high_dollars': '0.4'}},
                {'volume_fp': 3},
                {'open_interest_fp': '-1'},
                {'volume_fp': '4.00'},
                {'yes_ask': NEW | {'high_dollars': '0.4000'}},
                {'yes_bid': NEW | {'low_dollars': '1.2000'}},
            )
        ],
    ],
)
def test_invalid_distribution(api: Wire, entries: object) -> None:
    api.reply(ONE, PARENT, {'ticker': SYMBOL, 'candlesticks': entries})
    assert run(CMD + RANGE, '') == 1


def test_wrong_event(api: Wire) -> None:
    api.reply(ONE, {'event': {'event_ticker': 'OTHER', 'series_ticker': 'SERIES'}})
    assert run(CMD + RANGE, '') == 1
    assert len(api.calls) == 2


def test_wrong_ticker(api: Wire) -> None:
    api.reply(ONE, {'ticker': 'OTHER', 'candlesticks': []})
    assert run(CMD + RANGE + ' --source historical', '') == 1
