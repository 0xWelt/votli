"""Classic HTX uses one-based placement indexes and comma-separated cancel IDs."""

from typing import TYPE_CHECKING

from votli.core.rest import row, rows
from votli.exchanges.htx.client import Client, envelope
from votli.exchanges.htx.trade import reject
from votli.products.cancel import CancelAll
from votli.products.receipts import Ack, order_id


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row
    from votli.products.derivatives.orders import Leg


def strict_id(item: Row) -> str:
    oid = order_id(str(item.get('order_id')))
    if item.get('order_id_str', oid) != oid:
        raise ValueError('Inconsistent HTX order ID')
    return oid


def batch(data: Row, legs: list[Leg], symbol: str) -> list[Ack]:
    result: dict[int, Ack] = {}
    for name in ('success', 'errors'):
        for item in rows(data.get(name)):
            index = item.get('index')
            if type(index) is not int or not 1 <= index <= len(legs) or index in result:
                raise ValueError('Unexpected HTX batch index')
            client = legs[index - 1].client_id
            if (
                item.get('contract_code', symbol) != symbol
                or str(item.get('client_order_id', client)) != client
            ):
                raise ValueError('Conflicting HTX batch reference')
            if name == 'success' and 'err_code' not in item:
                result[index] = Ack('accepted', strict_id(item))
            elif name == 'errors' and 'order_id' not in item and 'order_id_str' not in item:
                result[index] = reject(200, item.get('err_code'))
            else:
                raise ValueError('Ambiguous HTX batch receipt')
    return [result.get(n + 1, Ack()) for n in range(len(legs))]


def cancellations(data: Row) -> dict[str, Ack]:
    ids = data.get('successes')
    if not isinstance(ids, str):
        raise TypeError('Missing HTX cancel result')
    result: dict[str, Ack] = {}
    for oid in ids.split(',') if ids else ():
        if oid in result:
            raise ValueError('Duplicate HTX cancellation')
        result[oid] = Ack('accepted', order_id(oid))
    for error in rows(data.get('errors')):
        oid = strict_id(error)
        if oid in result:
            raise ValueError('Conflicting HTX cancellation')
        result[oid] = reject(200, error.get('err_code'))
    return result


class SwapCancel(CancelAll):
    def __init__(self, req: m.CancelAllOrders):
        super().__init__(req)
        self.api = Client()
        section = {'ordinary': '', 'trigger': 'trigger_', 'tp-sl': 'tpsl_'}[self.kind]
        self.prefix = '/swap-api/v1/swap_' + section
        self.observed: set[str] = set()
        self.target: Row = {'contract_code': self.symbol}

    async def pending(self) -> tuple[list[str], bool]:
        raw = await self.api.request(
            self.prefix + 'openorders', {'contract_code': self.symbol, 'page_size': 50}
        )
        page = row(envelope(*raw, v5=False).get('data'))
        items = rows(page.get('orders'))
        total = page.get('total_size')
        if type(total) is not int or len(items) != min(total, 50) or page.get('current_page') != 1:
            raise ValueError('Invalid HTX pending snapshot')
        expected = (3, 4) if self.kind == 'ordinary' else (1, 2)
        if any(
            i.get('contract_code') != self.symbol or i.get('status') not in expected for i in items
        ):
            raise ValueError('Unexpected HTX pending order')
        ids = [strict_id(i) for i in items]
        self.observed = set(ids)
        return ids, total > len(ids)

    async def send(self) -> str:
        raw = await self.api.request(self.prefix + 'cancelall', self.target)
        data = row(envelope(*raw, v5=False).get('data'))
        receipts = cancellations(data)
        if not self.observed.issubset(receipts) or any(
            a.status != 'accepted' for a in receipts.values()
        ):
            return 'unknown'
        return 'accepted'
