"""Read the native KuCoin position and margin modes before a write."""

from typing import TYPE_CHECKING
from uuid import uuid4

from votli.core.rest import Call, decimal_string, identifier, one, row, text
from votli.core.values import number, positive
from votli.exchanges.kucoin import read
from votli.exchanges.kucoin.client import Client, rejection
from votli.products.derivatives.settings import Settings, isolated_state, leverage, state
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


async def mode(api: Client) -> str:
    value = row(await api.get('/api/v2/position/getPositionMode')).get('positionMode')
    if type(value) is not int or value not in (0, 1):
        raise ValueError('Unknown KuCoin position mode')
    return 'hedge' if value else 'one-way'


async def margin(api: Client, symbol: str) -> str:
    item = row(await api.get('/api/v2/position/getMarginMode', symbol=symbol))
    if item.get('symbol') != symbol or item.get('marginMode') not in ('ISOLATED', 'CROSS'):
        raise ValueError('Unknown KuCoin margin mode')
    return text(item['marginMode']).lower()


def isolated_leverage(selected: str, items: list[Row]) -> Row:
    result: Row = {
        'positionMode': selected,
        'marginMode': 'isolated',
        'leverageSource': 'open_position',
        'long': None,
        'short': None,
    }
    allowed = ('BOTH',) if selected == 'one-way' else ('LONG', 'SHORT')
    seen = set()
    for item in items:
        side = text(item.get('positionSide'))
        if (
            side not in allowed
            or side in seen
            or item.get('crossMode') is not False
            or item.get('marginMode', 'ISOLATED') != 'ISOLATED'
        ):
            raise ValueError('Unexpected KuCoin isolated position')
        seen.add(side)
        qty = decimal_string(item.get('currentQty'))
        size = number(qty.removeprefix('-'))
        if size % 1 or item.get('isOpen') is not bool(size):
            raise ValueError('Invalid KuCoin isolated size')
        if not size:
            continue
        if side == 'BOTH':
            side = 'SHORT' if qty.startswith('-') else 'LONG'
        result[side.lower()] = leverage(positive(decimal_string(item.get('leverage'))))
    return result


class NativeSettings(Settings):
    margin_field = 'posMargin'
    position_id: str | None = None
    position_product = 'Classic futures'

    def __init__(self) -> None:
        self.api = Client()

    async def change(self, path: str, payload: Row) -> tuple[Ack, object]:
        status, raw = await Call('/api/' + path, method='POST', payload=payload).send(
            self.api.origin, self.api.sign
        )
        reply = row(raw)
        code = reply.get('code')
        if status != 200 or code != '200000':
            return (Ack() if reply.get('data') else rejection(status, code)), None
        return Ack('accepted', code='200000'), reply.get('data')

    async def collateral(self, req: dm.AdjustIsolatedMargin) -> Row:
        if (
            await mode(self.api) != req.position_mode
            or await margin(self.api, req.symbol) != 'isolated'
        ):
            raise ValueError('Expected matching KuCoin isolated margin')
        side = 'BOTH' if req.one_way else req.position_side.upper()
        items = await read.positions(self.api, req.symbol)
        if req.one_way and len(items) != 1:
            raise ValueError('Ambiguous KuCoin net position')
        item = one([i for i in items if i.get('positionSide') == side])
        self.check_position(req, item)
        if req.direction == 'reduce' and self.position_id is None:
            limit = await self.api.get(
                '/api/v1/margin/maxWithdrawMargin', symbol=req.symbol, positionSide=side
            )
            if positive(req.amount) > number(decimal_string(limit)):
                raise ValueError('Insufficient removable margin')
        self.position_id = identifier(text(item.get('id')))
        return isolated_state(
            decimal_string(item.get('currentQty')).removeprefix('-'),
            decimal_string(item.get('posMargin')),
        )

    def check_position(self, req: dm.AdjustIsolatedMargin, item: Row) -> None:
        target = identifier(text(item.get('id')))
        qty = decimal_string(item.get('currentQty'))
        side = 'BOTH' if req.one_way else req.position_side.upper()
        if (
            item.get('symbol') != req.symbol
            or item.get('isOpen') is not True
            or item.get('crossMode') is not False
            or item.get('marginMode', 'ISOLATED') != 'ISOLATED'
            or item.get('positionSide', side) != side
            or (self.position_id is not None and self.position_id != target)
            or (req.one_way and qty.startswith('-') != (req.position_side == 'short'))
            or positive(qty.removeprefix('-')) % 1
        ):
            raise ValueError('Unexpected KuCoin position')

    async def adjust(self, req: dm.AdjustIsolatedMargin) -> Ack:
        if self.position_id is None:
            raise ValueError('Unverified KuCoin position')
        payload: Row = {
            'symbol': req.symbol,
            'positionSide': 'BOTH' if req.one_way else req.position_side.upper(),
        }
        if req.direction == 'add':
            payload.update(margin=positive(req.amount), bizNo=uuid4().hex)
            ack, raw = await self.change('v1/position/margin/deposit-margin', payload)
            if ack.status == 'accepted':
                self.check_position(req, row(raw))
        else:
            payload['withdrawAmount'] = req.amount
            ack, raw = await self.change('v1/margin/withdrawMargin', payload)
            if ack.status == 'accepted' and positive(decimal_string(raw)) != positive(req.amount):
                return Ack()
        return ack

    async def set_position(self, _symbol: str, desired: Row) -> Ack:
        value = '1' if desired['positionMode'] == 'hedge' else '0'
        ack, data = await self.change('v2/position/switchPositionMode', {'positionMode': value})
        if ack.status == 'accepted' and str(row(data).get('positionMode')) != value:
            return Ack()
        return ack

    async def position_info(self, _symbol: str) -> Row:
        return {'positionMode': await mode(self.api)}

    async def margin_info(self, symbol: str) -> Row:
        return {'marginMode': await margin(self.api, symbol)}

    async def set_margin(self, symbol: str, desired: Row) -> Ack:
        params: Row = {'symbol': symbol, 'marginMode': text(desired['marginMode']).upper()}
        ack, data = await self.change('v2/position/changeMarginMode', params)
        if ack.status == 'accepted' and any(row(data).get(k) != v for k, v in params.items()):
            return Ack()
        return ack

    async def set_leverage(self, req: dm.SetLeverage, target: Row) -> Ack:
        ack, data = await self.change(
            'v2/changeCrossUserLeverage', {'symbol': req.symbol, 'leverage': target['long']}
        )
        if ack.status == 'accepted' and data is not True:
            return Ack()
        return ack

    async def leverage(self, symbol: str, margin_mode: str) -> Row:
        selected = await mode(self.api)
        if await margin(self.api, symbol) != margin_mode:
            raise ValueError('Inactive KuCoin margin mode')
        if margin_mode == 'isolated':
            return isolated_leverage(selected, await read.positions(self.api, symbol))
        item = row(await self.api.get('/api/v2/getCrossUserLeverage', symbol=symbol))
        if item.get('symbol') != symbol:
            raise ValueError('Unexpected KuCoin leverage symbol')
        multiple = positive(decimal_string(item.get('leverage')))
        return state(selected, margin_mode, multiple, multiple) | {
            'leverageSource': 'symbol_setting'
        }
