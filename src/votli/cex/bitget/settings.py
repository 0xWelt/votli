"""Native bitget account configuration, independent of order submission."""

from typing import TYPE_CHECKING

from votli.cex.bitget import read
from votli.cex.bitget.client import ORIGIN, PREFIX, PRODUCT, Client
from votli.cex.orders import Ack
from votli.cex.rest import Call, one, row
from votli.cex.settings import Settings, isolated_state, leverage, margin, mode, state


if TYPE_CHECKING:
    from votli import models as m
    from votli.cex.common import Row


class NativeSettings(Settings):
    position_product = PRODUCT
    whole = True

    def __init__(self) -> None:
        self.api = Client()

    margin_field = 'marginSize'

    async def collateral(self, req: m.AdjustIsolatedMargin) -> Row:
        positions = await read.positions(self.api, req.symbol)
        item = one([i for i in positions if i.get('holdSide') == req.position_side])
        if (
            item.get('marginCoin') != 'USDT'
            or item.get('marginMode') != 'isolated'
            or mode(item.get('posMode'), 'hedge_mode', 'one_way_mode') != req.position_mode
        ):
            raise ValueError('Expected an isolated Bitget position')
        return isolated_state(item.get('total'), item.get('marginSize'))

    async def adjust(self, req: m.AdjustIsolatedMargin) -> Ack:
        body = {
            'symbol': req.symbol,
            'marginCoin': 'USDT',
            'productType': PRODUCT,
            'holdSide': req.position_side,
            'amount': req.delta,
        }
        status, raw = await Call(PREFIX + 'account/set-margin', method='POST', payload=body).send(
            ORIGIN, self.api.sign
        )
        result = row(raw)
        if status == 200 and result.get('code') == '00000' and result.get('data') in ('', None):
            return Ack('accepted', code='00000')
        if status < 500 and result.get('code') in ('40009', '40014', '40017', '40774'):
            return Ack('rejected', code=str(result['code']))
        return Ack()

    async def config(self, symbol: str) -> Row:
        item = row(await self.api.get('account/account', symbol=symbol, marginCoin='USDT'))
        if item.get('marginCoin') != 'USDT' or item.get('symbol', symbol) != symbol:
            raise ValueError('Wrong Bitget account scope')
        return item

    async def leverage(self, symbol: str, _margin_mode: str) -> Row:
        data = await self.config(symbol)
        active = margin(data.get('marginMode'), 'crossed')
        position = mode(data.get('posMode'), 'hedge_mode', 'one_way_mode')
        if active == 'cross':
            value = data.get('crossedMarginLeverage')
            return state(position, active, value, value)
        return state(
            position, active, data.get('isolatedLongLever'), data.get('isolatedShortLever')
        )

    async def set_leverage(self, req: m.SetLeverage, target: Row) -> Ack:
        params = {'symbol': req.symbol, 'productType': PRODUCT, 'marginCoin': 'USDT'}
        if req.margin_mode == 'isolated' and not req.one_way:
            params.update(longLeverage=str(target['long']), shortLeverage=str(target['short']))
        else:
            params['leverage'] = leverage(req.leverage)
        status, raw = await Call(
            PREFIX + 'account/set-leverage', method='POST', payload=params
        ).send(ORIGIN, self.api.sign)
        result = row(raw)
        if status == 200 and result.get('code') == '00000':
            info = row(result.get('data'))
            if str(info.get('symbol')).upper() == req.symbol and info.get('marginCoin') == 'USDT':
                return Ack('accepted', code='00000')
        if status < 500 and result.get('code') in ('40009', '40014', '40017', '40774'):
            return Ack('rejected', code=str(result['code']))
        return Ack()

    async def margin_info(self, symbol: str) -> Row:
        config = await self.config(symbol)
        return {'marginMode': margin(config.get('marginMode'), 'crossed')}

    async def set_margin(self, symbol: str, desired: Row) -> Ack:
        native = 'isolated' if desired['marginMode'] == 'isolated' else 'crossed'
        params = {
            'symbol': symbol,
            'productType': PRODUCT,
            'marginCoin': 'USDT',
            'marginMode': native,
        }
        status, raw = await Call(
            PREFIX + 'account/set-margin-mode', method='POST', payload=params
        ).send(ORIGIN, self.api.sign)
        result = row(raw)
        if status == 200 and result.get('code') == '00000':
            data = row(result.get('data'))
            if (
                str(data.get('symbol')).upper() == symbol
                and data.get('marginCoin') == 'USDT'
                and data.get('marginMode') == native
            ):
                return Ack('accepted', code='00000')
        if status < 500 and result.get('code') in ('40009', '40014', '40017', '40774'):
            return Ack('rejected', code=str(result['code']))
        return Ack()

    async def position_info(self, symbol: str) -> Row:
        data = await self.config(symbol)
        return {'positionMode': mode(data.get('posMode'), 'hedge_mode', 'one_way_mode')}

    async def set_position(self, _symbol: str, desired: Row) -> Ack:
        value = 'hedge_mode' if desired['positionMode'] == 'hedge' else 'one_way_mode'
        params = {'productType': PRODUCT, 'posMode': value}
        status, raw = await Call(
            PREFIX + 'account/set-position-mode', method='POST', payload=params
        ).send(ORIGIN, self.api.sign)
        data = row(raw)
        if (
            status == 200
            and data.get('code') == '00000'
            and row(data.get('data')).get('posMode') == value
        ):
            return Ack('accepted', code='00000')
        if status < 500 and data.get('code') in ('40009', '40014', '40017', '40774'):
            return Ack('rejected', code=str(data['code']))
        return Ack()
