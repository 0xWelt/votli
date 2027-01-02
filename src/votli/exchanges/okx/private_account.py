"""Scope private account changes to the requested instrument or asset."""

from typing import TYPE_CHECKING

from votli.core.rest import one, rows, text
from votli.core.values import epoch_ms, number
from votli.exchanges.okx import client as api
from votli.exchanges.okx import queries
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from votli.core.values import Row


class Positions:
    kind = 'position'
    channel = 'positions'

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.latest: dict[tuple[str, str], tuple[int, int, Row]] = {}

    async def page(self, auth: api.Auth, _recovery: bool) -> tuple[list[Row], bool]:
        return await queries.scoped(api.POSITIONS, self.symbol, auth), False

    def accept(self, raw: Row) -> Row | None:
        if (
            not queries.matches(raw, self.symbol)
            or raw.get('instType') != 'SWAP'
            or raw.get('mgnMode') not in ('isolated', 'cross')
            or raw.get('posSide') not in ('net', 'long', 'short')
            or raw.get('ccy') not in (None, '', 'USDT')
        ):
            raise ValueError('Unexpected position scope')
        side = text(raw['posSide'])
        key = (text(raw['mgnMode']), side)
        size = text(raw.get('pos'))
        number(size.removeprefix('-') if side == 'net' else size)
        updated = epoch_ms(raw.get('uTime'))
        pushed = epoch_ms(raw.get('pTime', updated))
        data = queries.summary(raw, 'positions') | {
            'posId': order_id(text(raw.get('posId'))),
            'uTime': str(updated),
        }
        previous = self.latest.get(key)
        if previous and (updated, pushed) < previous[:2]:
            return None
        self.latest[key] = (updated, pushed, data.copy())
        if previous and previous[2] == data:
            return None
        if 'pTime' in raw:
            data['pTime'] = str(pushed)
        return data

    baseline = accept


class Balance:
    kind = 'balance'
    channel = 'account'

    def __init__(self, symbol: str = 'USDT'):
        self.symbol = symbol
        self.latest: Row | None = None

    async def page(self, auth: api.Auth, _recovery: bool) -> tuple[list[Row], bool]:
        account = one(await api.get(api.BALANCE, auth, ccy=self.symbol))
        return self.details(account), False

    def details(self, account: Row) -> list[Row]:
        matches = [d for d in rows(account.get('details')) if d.get('ccy') == self.symbol]
        if len(matches) > 1:
            raise ValueError('Duplicate balance currency')
        return matches

    def accept(self, raw: Row) -> Row | None:
        matches = self.details(raw)
        return self.baseline(matches[0]) if matches else None

    def baseline(self, raw: Row) -> Row | None:
        updated = epoch_ms(raw.get('uTime'))
        data = queries.summary(raw, 'balance') | {'uTime': str(updated)}
        if raw.get('ccy') != self.symbol or 'eq' not in data:
            raise ValueError('Invalid currency balance')
        data['ccy'] = self.symbol
        if self.latest and (updated < epoch_ms(self.latest['uTime']) or self.latest == data):
            return None
        self.latest = data.copy()
        return data
