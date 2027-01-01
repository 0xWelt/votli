"""Native binance account configuration, independent of order submission."""

from typing import TYPE_CHECKING

from votli.core.rest import one
from votli.core.values import positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import market
from votli.exchanges.binance.fields import flag
from votli.products.derivatives.positions import net_size
from votli.products.derivatives.settings import Settings, isolated_state, leverage, margin, state
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


class ContractSettings(Settings):
    endpoint = api.UM_MODE

    def __init__(self) -> None:
        self.auth = api.credentials()

    async def position_mode(self) -> str:
        config = api.row(await api.get(self.endpoint, self.auth))
        return 'hedge' if flag(config.get('dualSidePosition')) else 'one-way'

    async def position_info(self, _symbol: str) -> Row:
        return {
            'positionMode': await self.position_mode(),
            'source': self.endpoint.path,
            'sharedAcrossSymbols': True,
        }


class CoinSettings(ContractSettings):
    endpoint = api.CM_MODE


async def symbol_config(auth: api.BinanceAuth, symbol: str) -> Row:
    return one(api.rows(await api.get(api.SYMBOL, auth, symbol=symbol), symbol))


class LinearSettings(ContractSettings):
    async def config(self, symbol: str) -> tuple[Row, str]:
        contract = await market.product(symbol)
        settle = str(contract['marginAsset'])
        config = await symbol_config(self.auth, symbol)
        if (
            config.get('marginAsset', settle) != settle
            or config.get('contractType', contract['contractType']) != contract['contractType']
        ):
            raise ValueError('Unexpected Binance symbol configuration')
        return config, settle

    async def margin_info(self, symbol: str) -> Row:
        info, settle = await self.config(symbol)
        return {
            'marginMode': margin(info.get('marginType'), 'CROSSED', 'ISOLATED'),
            'settle': settle,
            'source': api.SYMBOL.path,
        }

    async def leverage(self, symbol: str, margin_mode: str) -> Row:
        info, settle = await self.config(symbol)
        active = margin(info.get('marginType'), 'CROSSED', 'ISOLATED')
        value = info.get('leverage')
        if active != margin_mode or type(value) is not int or value <= 0:
            raise ValueError('Incomplete or mismatched Binance leverage configuration')
        return state(await self.position_mode(), active, value, value) | {
            'settle': settle,
            'leverageSource': 'symbolConfig',
            'leverageScope': 'symbol',
            'sharedAcrossSides': True,
        }


class NativeSettings(Settings):
    position_warning = ' The setting can apply to both USD-M and COIN-M across all symbols.'
    whole = True

    def __init__(self) -> None:
        self.auth = api.credentials()

    margin_field = 'isolatedWallet'

    async def collateral(self, req: dm.AdjustIsolatedMargin) -> Row:
        if (
            await self.position_mode() != req.position_mode
            or (await self.config(req.symbol)).get('marginType') != 'ISOLATED'
        ):
            raise ValueError('Expected Binance isolated position mode')
        side = 'BOTH' if req.one_way else req.position_side.upper()
        positions = api.rows(await api.get(api.POSITIONS, self.auth, symbol=req.symbol), req.symbol)
        target = one([i for i in positions if i.get('positionSide') == side])
        if target.get('marginAsset') != 'USDT':
            raise ValueError('Expected a Binance USDT position')
        size = net_size(target.get('positionAmt'), req.position_side)
        return isolated_state(format(size, 'f'), target.get('isolatedWallet'))

    async def adjust(self, req: dm.AdjustIsolatedMargin) -> Ack:
        kind = 1 if req.direction == 'add' else 2
        side = 'BOTH' if req.one_way else req.position_side.upper()
        reply = await api.request(
            api.ADJUST_MARGIN,
            self.auth,
            symbol=req.symbol,
            amount=req.amount,
            type=kind,
            position_side=side,
        )
        data = api.row(reply.data)
        if (
            reply.status == 200
            and data.get('code') == 200
            and type(data.get('type')) is int
            and data.get('type') == kind
            and positive(str(data.get('amount'))) == positive(req.amount)
        ):
            return Ack('accepted', code='200')
        if reply.status < 500 and data.get('code') in (
            -1102,
            -2015,
            -4046,
            -4047,
            -4048,
            -4050,
            -4051,
            -4052,
            -4053,
            -4054,
        ):
            return Ack('rejected', code=str(data['code']))
        return Ack()

    async def position_mode(self) -> str:
        config = api.row(await api.get(api.CONFIG, self.auth))
        flag = config.get('dualSidePosition')
        if type(flag) is not bool:
            raise ValueError('Unconfirmed Binance mode')
        return 'hedge' if flag else 'one-way'

    async def config(self, symbol: str) -> Row:
        return await symbol_config(self.auth, symbol)

    async def leverage(self, symbol: str, _margin_mode: str) -> Row:
        position = await self.position_mode()
        info = await self.config(symbol)
        return state(
            position,
            margin(info.get('marginType'), 'CROSSED', 'ISOLATED'),
            info.get('leverage'),
            info.get('leverage'),
        )

    async def set_leverage(self, req: dm.SetLeverage, _target: Row) -> Ack:
        value = leverage(req.leverage)
        reply = await api.request(api.SET_LEVERAGE, self.auth, symbol=req.symbol, leverage=value)
        data = api.row(reply.data)
        if (
            reply.status == 200
            and 'code' not in data
            and data.get('symbol') == req.symbol
            and leverage(data.get('leverage')) == value
        ):
            return Ack('accepted')
        if reply.status < 500 and data.get('code') in (-1102, -2015, -4028, -4161):
            return Ack('rejected', code=str(data['code']))
        return Ack()

    async def margin_info(self, symbol: str) -> Row:
        raw = await self.config(symbol)
        return {'marginMode': margin(raw.get('marginType'), 'CROSSED', 'ISOLATED')}

    async def set_margin(self, symbol: str, desired: Row) -> Ack:
        native = 'ISOLATED' if desired['marginMode'] == 'isolated' else 'CROSSED'
        reply = await api.request(api.SET_MARGIN, self.auth, symbol=symbol, margin_type=native)
        data = api.row(reply.data)
        if reply.status == 200 and data.get('code') == 200:
            return Ack('accepted', code='200')
        if reply.status < 500 and data.get('code') in (-4047, -4048, -4168, -2015):
            return Ack('rejected', code=str(data['code']))
        return Ack()

    async def position_info(self, _symbol: str) -> Row:
        return {'positionMode': await self.position_mode()}

    async def set_position(self, _symbol: str, desired: Row) -> Ack:
        value = 'true' if desired['positionMode'] == 'hedge' else 'false'
        reply = await api.request(api.SET_POSITION_MODE, self.auth, dual_side_position=value)
        data = api.row(reply.data)
        if reply.status == 200 and data.get('code') == 200:
            return Ack('accepted', code='200')
        if reply.status < 500 and data.get('code') in (-4067, -4068, -2015):
            return Ack('rejected', code=str(data['code']))
        return Ack()
