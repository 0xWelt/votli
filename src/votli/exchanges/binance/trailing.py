"""Native USD-M conditional trailing stop."""

from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl

from votli.core.errors import UnsupportedError
from votli.core.values import Row, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import fields, intent, market, preflight, receipt
from votli.products.derivatives.orders import amount
from votli.products.derivatives.trailing import Trailing
from votli.products.market.expiry import active
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.exchanges.binance.client import BinanceAuth
    from votli.products.derivatives import models as dm

KIND = 'TRAILING_STOP_MARKET'


class NativeTrailing(Trailing):
    endpoint = api.PROTECT
    auth: BinanceAuth

    def __init__(self, req: dm.PlaceTrailingStop):
        super().__init__(req)
        child = req.close()
        self.item = intent.ordinary(child, child.quantity, None)
        if not Decimal('0.1') <= positive(req.callback_pct) <= 20:
            raise ValueError('Binance callback must be between 0.1 and 20 percent')
        self.params: Row = {
            'algo_type': 'CONDITIONAL',
            'symbol': self.symbol,
            'side': child.side.upper(),
            'position_side': 'BOTH' if req.one_way else req.position_side.upper(),
            'type': KIND,
            'quantity': self.item['sz'],
            'callback_rate': amount(req.callback_pct),
            'client_algo_id': self.client_id,
            'working_type': 'MARK_PRICE' if req.trigger_type == 'mark' else 'CONTRACT_PRICE',
        }
        if req.activation_price is not None:
            self.params['activate_price'] = amount(req.activation_price)
        if req.one_way:
            self.params['reduce_only'] = 'true'
        self.payload = dict(parse_qsl(api.encode(self.params)))

    async def check(self) -> str:
        terms = await market.check(self.symbol, 'close', [self.item])
        if self.exchange.product == 'usdt_futures':
            self.expires_at = active(terms.get('deliveryDate'))
        kinds = terms.get('orderTypes')
        if not isinstance(kinds, list) or KIND not in kinds:
            raise UnsupportedError('Missing trailing stop type', capability='trailing_scope')
        if self.req.activation_price is not None:
            market.grid(
                self.req.activation_price, terms['minPrice'], terms['maxPrice'], terms['tickSize']
            )
        mark = self.req.trigger_type == 'mark'
        tick = await market.quote(self.symbol, api.MARK if mark else api.PRICE)
        return self.validate_prices(
            positive(terms['tickSize']), tick['markPrice' if mark else 'price'], direction=True
        )

    async def prepare(self) -> None:
        self.auth = api.credentials('Binance')
        await preflight.verify_mode(
            self.auth, self.symbol, self.req.margin_mode, one_way=self.req.one_way
        )
        await preflight.capacity(self.auth, self.symbol, self.item)

    async def send(self) -> Ack:
        response = await api.request(self.endpoint, self.auth, **self.params)
        data = api.row(response.data)
        if receipt.rejected(data, response.status):
            return Ack('rejected', code=str(data['code']))
        if response.status != 200 or data.get('symbol') != self.symbol or 'code' in data:
            return Ack()
        actual = fields.order(data, strategy=True)
        if (
            actual.get('algoClOrdId') != self.client_id
            or actual.get('state') != 'live'
            or 'actualOrdId' in actual
            or actual['ordType'] != KIND.lower()
            or actual['closePosition']
            or any(actual[k] != self.item[k] for k in ('side', 'posSide'))
            or positive(actual['sz']) != positive(self.req.quantity)
            or actual['triggerType'] != self.req.trigger_type
            or positive(actual.get('callbackRate')) != positive(self.req.callback_pct)
            or (
                self.req.activation_price is not None
                and positive(actual.get('activatePrice')) != positive(self.req.activation_price)
            )
            or (self.req.one_way and not actual['reduceOnly'])
        ):
            return Ack()
        return Ack('accepted', str(actual['algoId']))
