"""One IBKR limit purchase or cancellation. No auto-confirmation or replay."""

import json
from typing import TYPE_CHECKING

import pytest

from votli.core import transport

from tests.helpers import run
from tests.test_forecastex import DETAIL, KEY, PREFIX, RULES, login
from tests.test_forecastex_account import ACC, INFO, STATUS
from tests.test_forecastex_orders import REPORT, TRADE


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


BUY = (
    TRADE
    + 'place-order'
    + ACC
    + KEY
    + ' --side buy --outcome yes --quantity 3 --unit contract --order-type limit --price 0.62 --time-in-force day --client-id vt45'
)
NO = BUY.replace('409', '410').replace('yes', 'no')
CANCEL = TRADE + 'cancel-order' + ACC + KEY + ' --order-id 89'
ACCESS = PREFIX + 'account get-trading-rules' + ACC + KEY
ACCOUNT_RULES: Row = {
    'canTradeAcctIds': ['U101', 'U102'],
    'orderTypes': ['limit', 'market'],
    'tifTypes': ['DAY/o,a', 'IOC/LIMIT,MARKET,a', 'GTC/o,a'],
    'forceOrderPreview': False,
    'sizeIncrement': 1,
    'incrementRules': [{'lowerEdge': 0.0, 'increment': 0.01}],
    'cashCcy': 'USD',
    'priceMagnifier': None,
}
PLACED: Row = {'order_id': '88', 'order_status': 'Submitted', 'encrypt_message': '1'}
CANCELED: Row = {'order_id': 89, 'conid': 409, 'account': 'U101', 'msg': 'Request was submitted'}
PROMPT: Row = {
    'id': 'a7e37be4-b521-4e93-af0c-5644a7162588',
    'message': ['SENSITIVE'],
    'messageIds': ['o163'],
    'isSuppressed': False,
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return login(monkeypatch)


def ready(api: Wire, response: object, *, no: bool = False) -> None:
    api.reply(STATUS, INFO, DETAIL | {'side': 'N' if no else 'Y'}, RULES, ACCOUNT_RULES, response)


def test_preview(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BUY, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['limitNotional'] == '1.86'
    assert data['clientId'] == 'vt45'
    assert 'netting' in data['warning']
    assert '--client-id vt45' in data['lookup']
    assert run(CANCEL, '') == 0
    assert run(BUY, '--check') == 3
    assert not api.calls


@pytest.mark.parametrize(
    'cmd',
    [
        BUY.replace('buy', 'sell'),
        BUY.replace('limit', 'market'),
        BUY.replace('day', 'gtd'),
        BUY.replace('0.62', '1'),
        BUY.replace('0.62', '0.625'),
        BUY.replace('3 --unit', '3.1 --unit'),
        CANCEL.replace('89', '-1'),
        CANCEL.replace('89', '0'),
        BUY.replace('U101', '../bad'),
        BUY.replace('vt45', 'a' * 65),
    ],
)
def test_invalid(api: Wire, cmd: str) -> None:
    try:
        code = run(cmd)
    except SystemExit as exc:
        code = exc.code
    assert code in (1, 2, 3)
    assert not api.calls


def test_permission(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(STATUS, INFO, DETAIL, ACCOUNT_RULES)
    assert run(ACCESS, '') == 0
    out = capsys.readouterr().out
    assert 'U102' not in out
    assert 'SENSITIVE' not in out
    assert json.loads(out)['rules']['canTrade'] is True
    assert api.body() == {
        'conid': 409,
        'isBuy': True,
        'exchange': 'FORECASTX',
        'modifyOrder': False,
    }
    assert api.calls[-1][1].endswith('/iserver/contract/rules')


@pytest.mark.parametrize(
    ('cmd', 'conid', 'tif'),
    [
        (BUY, 409, 'DAY'),
        (NO, 410, 'DAY'),
        (BUY.replace('day', 'gtc'), 409, 'GTC'),
        (BUY.replace('day', 'ioc'), 409, 'IOC'),
    ],
)
def test_purchase(
    api: Wire, capsys: pytest.CaptureFixture[str], cmd: str, conid: int, tif: str
) -> None:
    ready(api, [PLACED], no=cmd == NO)
    assert run(cmd) == 0
    assert len(api.calls) == 6
    assert api.calls[-1][1] == 'https://api.ibkr.com/v1/api/iserver/account/U101/orders'
    assert api.body() == {
        'orders': [
            {
                'acctId': 'U101',
                'quantity': 3,
                'side': 'BUY',
                'listingExchange': 'FORECASTEX',
                'conid': conid,
                'price': 0.62,
                'orderType': 'LMT',
                'tif': tif,
                'cOID': 'vt45',
            }
        ]
    }
    data = json.loads(capsys.readouterr().out)
    assert data['orderId'] == '88'
    assert data['clientId'] == 'vt45'
    assert '--order-id 88' in data['lookup']
    assert data['orderStatus'] == 'Submitted'


@pytest.mark.parametrize(
    'flags',
    [
        {'allowFeatures': {'allowEventTrading': False, 'allowEventContract': True}},
        {'acctProps': {'U101': {'allowCustomerTime': True}}},
        {'isPaper': True},
        {'isPaper': None},
        {'selectedAccount': 'U102'},
    ],
)
def test_blocked_session(api: Wire, flags: Row) -> None:
    api.reply(STATUS, INFO | flags)
    assert run(BUY) != 0
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    'diff',
    [
        {'last_trade_time': 1700000000},
        {'asset_class': 'FOP'},
        {'price_increment': '$0.05'},
        {'payout': '$100'},
    ],
)
def test_contract_checks(api: Wire, diff: Row) -> None:
    api.reply(STATUS, INFO, DETAIL, RULES | diff)
    assert run(BUY) != 0
    assert len(api.calls) == 4


def test_side(api: Wire) -> None:
    api.reply(STATUS, INFO, DETAIL, RULES)
    assert run(BUY.replace('yes', 'no')) != 0
    assert all(not url.endswith('/orders') for _, url, _, _ in api.calls)


@pytest.mark.parametrize(
    'diff',
    [
        {'canTradeAcctIds': ['U102']},
        {'orderTypes': ['market']},
        {'tifTypes': ['DAY/MARKET']},
        {'sizeIncrement': 2},
        {'incrementRules': [{'lowerEdge': 0, 'increment': 0.05}]},
        {'forceOrderPreview': True},
        {'cashCcy': 'JPY'},
        {'priceMagnifier': 100},
    ],
)
def test_account_checks(api: Wire, diff: Row) -> None:
    api.reply(STATUS, INFO, DETAIL, RULES, ACCOUNT_RULES | diff)
    assert run(BUY) != 0
    assert len(api.calls) == 5


@pytest.mark.parametrize(
    ('response', 'expected'),
    [
        ({'error': 'SENSITIVE'}, 4),
        ([PLACED | {'order_status': 'PendingSubmit'}], 6),
        ([PLACED | {'account': 'U102'}], 6),
        ([PLACED | {'conid': 410}], 6),
        ([PLACED | {'cOID': 'another'}], 6),
        ([PLACED, PLACED], 6),
        ([], 6),
        (transport.Response(503, b'{"error":"SENSITIVE"}'), 6),
        (TimeoutError(), 6),
    ],
)
def test_indeterminate(
    api: Wire, response: object, expected: int, capsys: pytest.CaptureFixture[str]
) -> None:
    ready(api, response)
    assert run(BUY) == expected
    assert len(api.calls) == 6
    out = capsys.readouterr()
    assert 'SENSITIVE' not in out.out + out.err
    assert 'get-order' in json.loads(out.out)['lookup']


@pytest.mark.parametrize('reply', [[PROMPT], PROMPT, [PLACED, PROMPT]])
def test_no_reply(api: Wire, capsys: pytest.CaptureFixture[str], reply: object) -> None:
    ready(api, reply)
    assert run(BUY) == 6
    assert len(api.calls) == 6
    assert api.calls[-1][1].endswith('/orders')
    out = capsys.readouterr()
    assert 'SENSITIVE' not in out.out + out.err
    data = json.loads(out.out)
    assert data['replyRequired'] is True
    assert data['error']['nextAction'] == 'owner_review'
    assert '停止所有请求' in data['error']['message']
    assert '查单' not in data['error']['message']
    assert data.get('lookup') is None


@pytest.mark.parametrize(
    ('response', 'expected'),
    [
        (CANCELED, 0),
        (CANCELED | {'account': None, 'conid': -1}, 0),
        (CANCELED | {'order_id': 9}, 6),
        (CANCELED | {'conid': 410}, 6),
        (CANCELED | {'account': 'U102'}, 6),
        (TimeoutError(), 6),
    ],
)
def test_cancel(api: Wire, response: object, expected: int) -> None:
    api.reply(STATUS, INFO, DETAIL, REPORT, response)
    assert run(CANCEL) == expected
    assert len(api.calls) == 5
    assert api.calls[-1][0] == 'DELETE'
    assert api.calls[-1][1].endswith('/iserver/account/U101/order/89')


@pytest.mark.parametrize(
    'diff',
    [
        {'order_id': 87},
        {'cannot_cancel_order': True},
        {'order_status': 'PendingCancel'},
        {'account': 'U102'},
    ],
)
def test_verify_cancel(api: Wire, diff: Row) -> None:
    api.reply(STATUS, INFO, DETAIL, REPORT | diff)
    assert run(CANCEL) == 1
    assert len(api.calls) == 4
