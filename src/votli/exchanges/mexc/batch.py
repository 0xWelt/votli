"""One native maker batch followed by read-only ID correlation, never positional pairing."""

from votli.core.errors import RejectedError
from votli.core.events import emit
from votli.core.rest import decimal_string, row, rows, text
from votli.core.values import Row, positive
from votli.exchanges.mexc import market
from votli.exchanges.mexc.client import Client, rejection
from votli.exchanges.mexc.settings import active_mode
from votli.exchanges.mexc.trade import opening_leverage, order
from votli.products.derivatives import models as dm
from votli.products.derivatives.orders import Orders
from votli.products.receipts import Ack, order_id


STP: dict[dm.SelfTradePrevention, int] = {
    'none': 0,
    'cancel-both': 1,
    'cancel-maker': 2,
    'cancel-taker': 3,
}


class NativeBatch(Orders[dm.PlaceBatchOrders]):
    venue = 'mexc'
    instrument = staticmethod(market.instrument)
    ticker = staticmethod(market.ticker)
    api: Client

    def __init__(self, req: dm.PlaceBatchOrders):
        super().__init__(req)
        if req.self_trade_prevention is None:
            raise ValueError('Missing MEXC self-trade prevention')
        stp = STP[req.self_trade_prevention]
        self.payload = [order(req, leg) | {'stpMode': stp} for leg in self.items]
        self.by_client = {text(item['externalOid']): item for item in self.payload}
        if len(self.by_client) != len(self.items):
            raise ValueError('Duplicate batch client IDs')

    def preview(self, terms: Row) -> Row:
        return super().preview(terms) | {
            'nativeOrders': self.payload,
            'accountRequired': 'market-maker',
            'selfTradePrevention': self.req.self_trade_prevention,
            'leverageSource': 'existing_position_settings',
        }

    async def prepare(self) -> None:
        self.api = Client()
        if await active_mode(self.api) != self.req.position_mode:
            raise ValueError('MEXC position mode mismatch')
        leverage = await opening_leverage(self.api, self.req)
        for item in self.payload:
            item['leverage'] = leverage
        emit(venue=self.venue, action=self.req.action, instId=self.symbol, change=self.payload)

    async def send(self) -> list[Ack]:
        status, raw = await self.api.contract('order/submit_batch', self.payload)
        reply = row(raw)
        if (
            status != 200
            or reply.get('success') is not True
            or type(reply.get('code')) is not int
            or reply.get('code') != 0
        ):
            return [rejection(reply, status)] * len(self.items)
        try:
            return await self.reconcile(rows(reply.get('data')))
        except RejectedError:
            # A refused lookup after submission tells us nothing about placement.
            return []

    async def reconcile(self, items: list[Row]) -> list[Ack]:
        if len(items) > len(self.items):
            return []
        accepted: dict[str, Row] = {}
        results: dict[str, Ack] = {}
        for entry in items:
            code = entry.get('errorCode')
            if type(code) is not int or entry.get('symbol', self.symbol) != self.symbol:
                return []
            if code == 0:
                oid = order_id(str(entry.get('orderId')))
                if oid in accepted:
                    return []
                accepted[oid] = entry
            elif 'externalOid' in entry:
                client = text(entry['externalOid'])
                if (
                    client not in self.by_client
                    or client in results
                    or entry.get('orderId') not in (None, 0, '0', '')
                ):
                    return []
                results[client] = Ack('rejected', code=str(code))
        if accepted:
            details = rows(await self.api.read('order/batch_query', order_ids=','.join(accepted)))
            for detail in details:
                oid = order_id(str(detail.get('orderId')))
                receipt = accepted.pop(oid, None)
                client = text(detail.get('externalOid'))
                expected = self.by_client.get(client)
                if (
                    receipt is None
                    or expected is None
                    or client in results
                    or receipt.get('externalOid', client) != client
                    or not matches(expected, detail)
                ):
                    return []
                results[client] = Ack('accepted', oid, '0')
        return [results.get(text(leg.client_id), Ack()) for leg in self.items]


def matches(expected: Row, detail: Row) -> bool:
    return (
        detail.get('symbol') == expected['symbol']
        and all(
            type(detail.get(k)) is int and detail.get(k) == expected[k]
            for k in ('side', 'openType', 'leverage')
        )
        and type(detail.get('orderType')) is int
        and detail.get('orderType') == expected['type']
        and all(
            positive(decimal_string(detail.get(k))) == positive(expected[k])
            for k in ('price', 'vol')
        )
    )
