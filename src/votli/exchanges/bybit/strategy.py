"""Bybit UTA execution strategies carry product-specific categories and paged children."""

from functools import cached_property
from typing import TYPE_CHECKING
from uuid import UUID

from votli.core.rest import Call, fields, one, row, rows, text
from votli.core.values import Row, number
from votli.exchanges.bybit.client import ORIGIN, Client
from votli.exchanges.bybit.trade import rejected
from votli.products.strategies import Managed, Support, next_cursor, progress


if TYPE_CHECKING:
    from votli.products.strategies import GetStrategies, GetStrategy


CATEGORIES = {
    'spot': 'UTA_SPOT',
    'usdt_perpetual': 'UTA_USDT',
    'usdc_perpetual': 'UTA_USDC',
    'coin_perpetual': 'UTA_INVERSE',
    'coin_futures': 'UTA_INVERSE_FUTURE',
    'usdt_futures': 'UTA_USDT_FUTURE',
}
STATES = {2: 'running', 3: 'terminated', 4: 'terminated_unfilled', 5: 'paused', 6: 'untriggered'}


def strategy_id(value: object) -> str:
    uid = text(value)
    if str(UUID(uid)) != uid:
        raise ValueError('Expected a canonical Bybit strategy ID')
    return uid


def verify(item: Row, query: Row) -> None:
    if any(item.get(k) != v for k, v in query.items()) or (
        query['category'] == 'UTA_SPOT' and item.get('leverageType') != 0
    ):
        raise ValueError('Bybit strategy scope mismatch')


async def parent(client: Client, query: Row) -> Row:
    page = await client.get('strategy/list', **query)
    if page.get('nextCursor'):
        raise ValueError('Ambiguous Bybit parent')
    return summary(one(rows(page.get('list'))), query)


def summary(item: Row, query: Row) -> Row:
    verify(item, query)
    status = item.get('status')
    if (
        item.get('strategyType') not in ('twap', 'iceberg')
        or item.get('side') not in ('Buy', 'Sell')
        or type(status) is not int
        or status not in STATES
    ):
        raise ValueError('Unexpected Bybit strategy')
    return {
        'strategyId': strategy_id(item.get('strategyId')),
        'type': item['strategyType'],
        'state': STATES[status],
        'nativeStatus': status,
        **fields(
            item,
            'side reduceOnly duration interval createdTimeE3 updatedTimeE3 executedAvgPrice executedStartTimeE3 executedEndTimeE3 terminateType',
        ),
        **progress(item.get('size'), item.get('executedSize')),
    }


def child(item: Row, query: Row, side: object) -> Row:
    verify(item, query)
    status = str(item.get('status'))
    if (
        status not in ('2', '3', '4', '5', '6', '7')
        or item.get('side') != side
        or type(item.get('code')) is not int
    ):
        raise ValueError('Invalid Bybit strategy child')
    data = progress(item.get('size'), item.get('executedSize'))
    done, left = number(data['filled']), number(data['remaining'])
    if (
        (status == '5' and left)
        or (status == '4' and not (done and left))
        or (status in ('3', '6') and done)
    ):
        raise ValueError('Contradictory execution quantity')
    return (
        data
        | fields(
            item,
            'orderId parentOrderId price code createdTimeE3 updatedTimeE3 dealTimeE3 positionIdx',
        )
        | {'nativeStatus': status}
    )


class BybitStrategy(Managed):
    venue = 'bybit'
    support = Support(types=('twap', 'iceberg'), children='cursor')

    active_states = ('running',)
    final_states = ('terminated', 'terminated_unfilled')
    validate_id = staticmethod(strategy_id)

    @cached_property
    def client(self) -> Client:
        return Client()

    async def current(self, req: GetStrategy) -> Row:
        query: Row = {
            'symbol': req.symbol,
            'category': CATEGORIES[self.product],
            'strategyId': strategy_id(req.strategy_id),
        }
        return await parent(self.client, query)

    async def stop(self, sid: str) -> Row:
        status, raw = await Call(
            '/v5/strategy/stop', method='POST', payload={'strategyId': sid}
        ).send(ORIGIN, self.client.sign)
        data = row(raw)
        code = data.get('retCode')
        if status != 200 or type(code) is not int or code != 0:
            ack = rejected(code)
            return (
                {'status': 'unknown'}
                if status >= 500 or data.get('result')
                else {'status': ack.status, 'code': ack.code}
            )
        if row(data.get('result')).get('strategyId') != sid:
            raise ValueError('Mismatched Bybit stop')
        return {'status': 'accepted', 'strategyId': sid}

    async def candidates(self, req: GetStrategies) -> tuple[list[Row], str | None]:
        query: Row = {
            'category': CATEGORIES[self.product],
            'symbol': req.symbol,
            'strategyType': req.strategy_type,
        }
        page = await self.client.get(
            'strategy/list', **query, pageSize=50, **({'cursor': req.cursor} if req.cursor else {})
        )
        items = [
            summary(item, query)
            for item in rows(page.get('list'))
            if self.product != 'spot' or item.get('leverageType') != 1
        ]
        return items, next_cursor(req, page.get('nextCursor'))

    async def inspect(self, req: GetStrategy) -> Row:
        result = await self.current(req)
        query: Row = {
            'symbol': req.symbol,
            'category': CATEGORIES[self.product],
            'strategyId': req.strategy_id,
        }
        page = await self.client.get(
            'strategy/order-list',
            strategyId=req.strategy_id,
            symbol=req.symbol,
            strategyType=result['type'],
            **({'cursor': req.cursor} if req.cursor else {}),
        )
        orders = [child(r, query, result['side']) for r in rows(page.get('list'))]
        ids = [
            text(r.get('orderId'))
            for r in orders
            if r.get('orderId') or r['nativeStatus'] not in ('3', '6')
        ]
        if len(set(ids)) != len(ids):
            raise ValueError('Duplicate Bybit child')
        return result | {'children': orders, 'nextCursor': next_cursor(req, page.get('nextCursor'))}
