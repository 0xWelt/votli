"""V5 simulated orders. Never expose simulated IDs as trading receipts."""

import re
from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import Call, row, text
from votli.exchanges.bybit.client import ORIGIN
from votli.exchanges.bybit.settings import ContractSettings, InverseSettings


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.bybit.client import Client


PATH = '/v5/order/pre-check'


async def account(book: str, expected: str) -> tuple[Client, str]:
    settings = InverseSettings() if book == 'inverse' else ContractSettings()
    mode = text((await settings.unified())['marginMode'])
    if (
        mode not in ('cross', 'portfolio')
        or (book == 'inverse' and mode != 'portfolio')
        or expected != ('native' if book == 'option' else mode)
    ):
        raise UnsupportedError('Bybit precheck margin mode mismatch', capability='margin_mode')
    return settings.api, mode


def rate(raw: object) -> str:
    value = text(raw)
    if not re.fullmatch('[0-9]{1,18}', value):
        raise ValueError('Invalid Bybit E4 rate')
    return format(Decimal(value).scaleb(-4), 'f')


async def rates(api: Client, mode: str, order: Row) -> Row:
    call = Call(PATH, method='POST', payload=order)
    status, raw = await call.send(ORIGIN, api.sign)
    data = row(raw)
    code = data.get('retCode')
    if status != 200 or type(code) is not int:
        raise ValueError('Invalid Bybit precheck response')
    if code != 0:
        raise RejectedError(f'Bybit precheck code={code}')
    result = row(data.get('result'))
    if (
        result.get('orderLinkId') != order['orderLinkId']
        or result.get('symbol', order['symbol']) != order['symbol']
        or result.get('category', order['category']) != order['category']
    ):
        raise ValueError('Mismatched Bybit precheck')
    return {
        'source': PATH,
        'marginMode': mode,
        'order': order,
        'rateUnit': 'fraction',
        'estimate': {
            key: rate(result.get(key + 'E4')) for key in ('preImr', 'preMmr', 'postImr', 'postMmr')
        },
    }
