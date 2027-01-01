"""Native bybit account configuration, independent of order submission."""

from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.core.rest import Call, one, row, text
from votli.core.values import number, positive
from votli.exchanges.bybit import read
from votli.exchanges.bybit.client import ORIGIN, Client, category
from votli.products.derivatives.settings import Settings, isolated_state, margin, state
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


def observed_leverage(entries: list[Row], *, isolated: bool) -> Row:
    indexes: set[int] = set()
    values: dict[str, str | None] = {'long': None, 'short': None}
    for item in entries:
        idx = item.get('positionIdx')
        if type(idx) is not int or idx not in (0, 1, 2) or idx in indexes:
            raise ValueError('Invalid Bybit leverage index')
        indexes.add(idx)
        if isolated:
            targets = ('long', 'short') if idx == 0 else (('long',) if idx == 1 else ('short',))
        else:
            if not number(item.get('size')):
                continue
            side = text(item.get('side'))
            if side not in ('Buy', 'Sell') or idx not in (0, 1 if side == 'Buy' else 2):
                raise ValueError('Unexpected Bybit position direction')
            targets = ('long' if side == 'Buy' else 'short',)
        value = text(item.get('leverage'))
        positive(value)
        for direction in targets:
            values[direction] = value
    if 0 in indexes and len(indexes) != 1:
        raise ValueError('Mixed Bybit position modes')
    return {
        **values,
        'positionIdx': sorted(indexes),
        'positionMode': ('one-way' if 0 in indexes else 'hedge') if indexes else None,
        'leverageSource': 'isolated_setting' if isolated else 'open_position',
        'available': any(values.values()),
    }


class ContractSettings(Settings):
    category = 'linear'

    def __init__(self) -> None:
        self.api = Client()

    async def unified(self) -> Row:
        info = await self.api.get('account/info')
        version = info.get('unifiedMarginStatus')
        if (
            type(version) is not int
            or version not in (3, 4, 5, 6)
            or (self.category == 'inverse' and version in (3, 4))
        ):
            raise UnsupportedError(
                'This contract is not in the verified unified account', capability='unified_margin'
            )
        native = info.get('marginMode')
        active = (
            'portfolio'
            if native == 'PORTFOLIO_MARGIN'
            else margin(native, 'REGULAR_MARGIN', 'ISOLATED_MARGIN')
        )
        return {
            'marginMode': active,
            'nativeMarginMode': native,
            'unifiedMarginStatus': version,
            'utaVersion': '2.0' if version >= 5 else '1.0',
            'pro': version in (4, 6),
        }

    async def margin_info(self, _symbol: str) -> Row:
        return await self.unified() | {'source': '/v5/account/info'}

    async def leverage(self, symbol: str, margin_mode: str) -> Row:
        if category(symbol) != self.category:
            raise ValueError('Unexpected Bybit product category')
        account = await self.unified()
        if account['marginMode'] == 'portfolio':
            raise UnsupportedError('Portfolio leverage is inapplicable', capability='get_leverage')
        if account['marginMode'] != margin_mode:
            raise ValueError('Unexpected Bybit margin mode')
        isolated = margin_mode == 'isolated'
        path = 'position/symbol-info' if isolated else 'position/list'
        result = await self.api.get(path, category=self.category, symbol=symbol)
        if result.get('category') != self.category or result.get('nextPageCursor'):
            raise ValueError('Incomplete or unexpected Bybit leverage response')
        return (
            account
            | observed_leverage(read.scoped(result, symbol), isolated=isolated)
            | {
                'category': self.category,
                'source': '/v5/' + path,
            }
        )


class InverseSettings(ContractSettings):
    category = 'inverse'


class NativeSettings(Settings):
    def __init__(self) -> None:
        self.api = Client()

    margin_field = 'positionIM'
    margin_precision = 4

    @staticmethod
    def index(req: dm.AdjustIsolatedMargin) -> int:
        return 0 if req.one_way else 1 if req.position_side == 'long' else 2

    async def collateral(self, req: dm.AdjustIsolatedMargin) -> Row:
        if await self.margin_mode() != 'isolated':
            raise ValueError('Expected an isolated Bybit account')
        data = await read.positions(self.api, req.symbol)
        item = one(
            [
                i
                for i in data
                if type(i.get('positionIdx')) is int and i.get('positionIdx') == self.index(req)
            ]
        )
        if (
            item.get('side') != ('Buy' if req.position_side == 'long' else 'Sell')
            or item.get('positionStatus') != 'Normal'
        ):
            raise ValueError('Bybit position mismatch')
        return isolated_state(item.get('size'), item.get('positionIM'))

    async def adjust(self, req: dm.AdjustIsolatedMargin) -> Ack:
        body = {
            'category': 'linear',
            'symbol': req.symbol,
            'positionIdx': self.index(req),
            'margin': req.delta,
        }
        status, raw = await Call('/v5/position/add-margin', method='POST', payload=body).send(
            ORIGIN, self.api.sign
        )
        data = row(raw)
        code = data.get('retCode')
        if status == 200 and type(code) is int and code == 0:
            result = row(data.get('result'))
            if (
                result.get('symbol') == req.symbol
                and type(result.get('positionIdx')) is int
                and result.get('positionIdx') == self.index(req)
            ):
                return Ack('accepted', code='0')
        if status < 500 and code in (10001, 10002, 10003, 10004, 10005, 110014):
            return Ack('rejected', code=str(code))
        return Ack()

    async def margin_mode(self) -> str:
        info = await self.api.get('account/info')
        return margin(info.get('marginMode'), 'REGULAR_MARGIN', 'ISOLATED_MARGIN')

    async def leverage(self, symbol: str, _margin_mode: str) -> Row:
        active = await self.margin_mode()
        if active == 'isolated':
            data = await self.api.get('position/symbol-info', category='linear', symbol=symbol)
            entries = read.scoped(data, symbol)
        else:
            entries = await read.positions(self.api, symbol)
        values = {i.get('positionIdx'): i.get('leverage') for i in entries}
        if len(values) != len(entries) or not all(type(v) is int for v in values):
            raise ValueError('Ambiguous Bybit leverage response')
        if values.keys() == {0}:
            return state('one-way', active, values[0], values[0])
        if values.keys() == {1, 2}:
            return state('hedge', active, values[1], values[2])
        raise ValueError('Incomplete Bybit leverage information')

    async def set_leverage(self, req: dm.SetLeverage, target: Row) -> Ack:
        params = {
            'category': 'linear',
            'symbol': req.symbol,
            'buyLeverage': target['long'],
            'sellLeverage': target['short'],
        }
        status, raw = await Call('/v5/position/set-leverage', method='POST', payload=params).send(
            ORIGIN, self.api.sign
        )
        result = row(raw)
        code = result.get('retCode')
        if status == 200 and type(code) is int and code == 0 and result.get('result') == {}:
            return Ack('accepted', code='0')
        if status < 500 and code in (10001, 10005, 110013, 110043):
            return Ack('rejected', code=str(code))
        return Ack()

    async def margin_info(self, _symbol: str) -> Row:
        return {'marginMode': await self.margin_mode()}

    async def set_margin(self, _symbol: str, desired: Row) -> Ack:
        params = {
            'setMarginMode': 'ISOLATED_MARGIN'
            if desired['marginMode'] == 'isolated'
            else 'REGULAR_MARGIN'
        }
        status, raw = await Call('/v5/account/set-margin-mode', method='POST', payload=params).send(
            ORIGIN, self.api.sign
        )
        data = row(raw)
        code = data.get('retCode')
        if (
            status == 200
            and type(code) is int
            and code == 0
            and row(data.get('result')).get('reasons') == []
        ):
            return Ack('accepted', code='0')
        if status < 500 and code in (10001, 10005, 3400045):
            return Ack('rejected', code=str(code))
        return Ack()

    async def position_info(self, symbol: str) -> Row:
        entries = await read.positions(self.api, symbol)
        indexes = {i.get('positionIdx') for i in entries}
        if (
            len(indexes) != len(entries)
            or not all(type(i) is int for i in indexes)
            or indexes not in ({0}, {1, 2})
        ):
            raise ValueError('Incomplete Bybit position mode')
        return {'positionMode': 'one-way' if indexes == {0} else 'hedge'}

    async def set_position(self, symbol: str, desired: Row) -> Ack:
        params = {
            'category': 'linear',
            'symbol': symbol,
            'mode': 3 if desired['positionMode'] == 'hedge' else 0,
        }
        status, raw = await Call('/v5/position/switch-mode', method='POST', payload=params).send(
            ORIGIN, self.api.sign
        )
        result = row(raw)
        code = result.get('retCode')
        if status == 200 and type(code) is int and code == 0 and result.get('result') == {}:
            return Ack('accepted', code='0')
        if status < 500 and code in (10001, 10005, 110024, 110028):
            return Ack('rejected', code=str(code))
        return Ack()
