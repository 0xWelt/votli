from typing import TYPE_CHECKING
from urllib.parse import parse_qsl

from votli.core.errors import UnsupportedError
from votli.core.values import Row, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import fields, intent, market, preflight, receipt
from votli.products.derivatives import models as dm
from votli.products.derivatives.trigger import Trigger
from votli.products.market.expiry import active
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.exchanges.binance.client import BinanceAuth


class NativeTrigger(Trigger):
    endpoint = api.PROTECT
    auth: BinanceAuth

    @classmethod
    def protection(cls, req: dm.PlaceAlgoOrder) -> NativeTrigger:
        # Native STOP and TAKE_PROFIT use GTC for a limit child.
        tp = req.tp is not None
        trigger = req.tp if tp else req.sl
        source = req.tp_type if tp else req.sl_type
        if trigger is None or (req.sl_type if tp else req.tp_type) is not None:
            raise ValueError('Missing stop trigger')
        return cls(
            dm.PlaceTriggerOrder(
                symbol=req.symbol,
                position_side=req.position_side,
                position_mode=req.position_mode,
                margin_mode=req.margin_mode,
                unit=req.unit,
                quantity=req.quantity,
                submit=req.submit,
                check=req.check,
                order_type='limit' if req.has_limits else 'market',
                side='sell' if req.position_side == 'long' else 'buy',
                reduce_only=True,
                trigger_price=trigger,
                trigger_direction='up' if tp == (req.position_side == 'long') else 'down',
                trigger_type=source or 'last',
                price=req.tp_limit if tp else req.sl_limit,
            )
        )

    def __init__(self, req: dm.PlaceTriggerOrder):
        super().__init__(req)
        self.item = intent.ordinary(self.child, req.quantity, req.price)
        self.stop = self.up == (req.side == 'buy')
        self.kind = ('STOP' if self.stop else 'TAKE_PROFIT') + (
            '_MARKET' if req.price is None else ''
        )
        self.params: Row = {
            'algo_type': 'CONDITIONAL',
            'symbol': self.symbol,
            'side': req.side.upper(),
            'position_side': 'BOTH' if req.one_way else req.position_side.upper(),
            'type': self.kind,
            'quantity': self.item['sz'],
            'trigger_price': self.trigger,
            'client_algo_id': self.client_id,
            'working_type': 'MARK_PRICE' if self.mark else 'CONTRACT_PRICE',
        }
        if req.one_way and req.action == 'close':
            self.params['reduce_only'] = 'true'
        if req.price is not None:
            self.params.update(price=self.item['px'], time_in_force='GTC')
        self.payload = dict(parse_qsl(api.encode(self.params)))

    async def check(self) -> str:
        terms = await market.check(self.symbol, self.req.action, [self.item])
        if self.exchange.product == 'usdt_futures':
            self.expires_at = active(terms.get('deliveryDate'))
        types = terms['orderTypes']
        if not isinstance(types, list) or self.kind not in types:
            raise UnsupportedError('Missing Binance trigger type', capability='trigger_order_type')
        market.grid(self.trigger, terms['minPrice'], terms['maxPrice'], terms['tickSize'])
        if self.mark and 'markPrice' in terms:
            return self.check_direction(terms['markPrice'])
        tick = await market.quote(self.symbol, api.MARK if self.mark else api.PRICE)
        return self.check_direction(tick['markPrice' if self.mark else 'price'])

    async def prepare(self) -> None:
        self.auth = api.credentials('Binance')
        await preflight.verify_mode(
            self.auth, self.symbol, self.req.margin_mode, one_way=self.req.one_way
        )
        if self.req.action == 'close':
            await preflight.capacity(self.auth, self.symbol, self.item)
        elif self.req.one_way:
            await preflight.check_net_entry(self.auth, self.symbol, self.item)

    async def send(self) -> Ack:
        response = await api.request(self.endpoint, self.auth, **self.params)
        data = api.row(response.data)
        if receipt.rejected(data, response.status):
            return Ack('rejected', code=str(data['code']))
        if response.status != 200 or data.get('symbol') != self.symbol or 'code' in data:
            return Ack()
        actual = fields.order(data, strategy=True)
        leg = 'sl' if self.stop else 'tp'
        if (
            actual.get('algoClOrdId') != self.client_id
            or actual['state'] != 'live'
            or 'actualOrdId' in actual
            or actual['ordType'] != self.kind.lower()
            or actual['closePosition']
            or actual.get('priceProtect') is not False
            or any(actual[k] != self.item[k] for k in ('side', 'posSide'))
            or positive(actual['sz']) != positive(self.req.quantity)
            or actual[leg + 'TriggerPxType'] != self.req.trigger_type
            or positive(actual[leg + 'TriggerPx']) != positive(self.trigger)
            or (
                self.req.price is not None
                and (
                    positive(actual[leg + 'OrdPx']) != positive(self.req.price)
                    or actual.get('timeInForce') != 'GTC'
                )
            )
            or (self.req.one_way and actual['reduceOnly'] != (self.req.action == 'close'))
            or (self.req.action == 'open' and actual['reduceOnly'])
        ):
            return Ack()
        return Ack('accepted', str(actual['algoId']))
