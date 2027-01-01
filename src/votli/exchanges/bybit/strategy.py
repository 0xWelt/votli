"""Bybit UTA execution strategies carry product-specific categories and paged children."""

from decimal import Decimal
from functools import cached_property
from typing import TYPE_CHECKING
from uuid import UUID

from votli.core.rest import Call, fields, one, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.bybit import market, read
from votli.exchanges.bybit.client import ORIGIN, Client, get, records
from votli.exchanges.bybit.trade import rejected, verify_margin, verify_position
from votli.products.strategies import (
    PlaceIcebergOrder,
    Placement,
    Support,
    Twap,
    next_cursor,
    progress,
)
from votli.products.strategy_orders import Execution


if TYPE_CHECKING:
    from votli.products.derivatives.models import Instrument as Contract
    from votli.products.spot.models import Instrument as Cash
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
            'side reduceOnly limitPrice duration interval createdTimeE3 updatedTimeE3 executedAvgPrice executedStartTimeE3 executedEndTimeE3 terminateType',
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


def iceberg_rules(req: PlaceIcebergOrder, spec: Contract | Cash) -> Row:
    if not spec.minimum or not spec.limit_max or not spec.min_notional:
        raise ValueError('Unverified Bybit iceberg limits')
    spot = spec.product == 'spot'
    total = positive(req.quantity)
    price = positive(req.price)
    if req.sub_size is not None:
        largest = positive(req.sub_size)
        if largest % spec.step:
            raise ValueError('Invalid Bybit child increment')
        smallest = total % largest or largest
    else:
        count = req.order_count
        if not count:
            raise ValueError('Missing split count')
        steps = total // spec.step
        smallest = (steps // count) * spec.step
        largest = smallest + (spec.step if steps % count else 0)
    total_max = spec.limit_max * (100 if spot else 500)
    child_max = spec.limit_max * (1 if spot else 5)
    if (
        total > total_max
        or largest > child_max
        or smallest < spec.minimum
        or smallest * price < spec.min_notional
    ):
        raise ValueError('Bybit iceberg quantity outside limits')
    return {
        'totalMaximum': format(total_max, 'f'),
        'childMaximum': format(child_max, 'f'),
        'childMinimum': format(spec.minimum, 'f'),
    }


class BybitStrategy(Execution[Placement]):
    iceberg_max_children = 200
    venue = 'bybit'
    support = Support(types=('twap', 'iceberg'), children='cursor')

    twap = Twap(seconds=(300, 86400), types=('market',), intervals=(5, 10, 15, 30, 60, 120))

    def verify_parent(self, req: Placement, current: Row) -> None:
        super().verify_parent(req, current)
        if self.product != 'spot' and current.get('reduceOnly') is not req.closing:
            raise ValueError('Unexpected Bybit reduce-only mode')
        if isinstance(req, PlaceIcebergOrder):
            if positive(current.get('limitPrice')) != positive(req.price):
                raise ValueError('Bybit iceberg price mismatch')
        elif current.get('duration') != req.duration or current.get('interval') != (
            req.interval or 30
        ):
            raise ValueError('Bybit execution terms mismatch')

    def payload(self, req: Placement) -> Row:
        data: Row = {
            'category': CATEGORIES[self.product],
            'symbol': req.symbol,
            'side': req.side.title(),
            'size': req.quantity,
            'strategyType': req.kind,
        }
        if isinstance(req, PlaceIcebergOrder):
            data['limitPrice'] = req.price
            if req.sub_size is not None:
                data['subSize'] = req.sub_size
            else:
                data['orderCount'] = req.order_count
        else:
            interval = req.interval or 30
            if req.duration % interval:
                raise ValueError('TWAP interval must divide duration')
            data.update(duration=req.duration, interval=interval, isRandom=False)
        if self.product == 'spot':
            data['leverageType'] = 0
        else:
            data.update(
                reduceOnly=req.closing,
                positionIdx=0
                if req.position_mode == 'one-way'
                else 1
                if req.position_side == 'long'
                else 2,
            )
        return data

    async def check(self, req: Placement, spec: Contract | Cash) -> Row:
        if isinstance(req, PlaceIcebergOrder):
            return iceberg_rules(req, spec)
        if self.product == 'spot':
            page = await get(Call('/v5/market/tickers', {'symbol': req.symbol, 'category': 'spot'}))
            ticker = one(records(page, 'spot'))
            if ticker.get('symbol') != req.symbol or page.get('category') != 'spot':
                raise ValueError('Unexpected Bybit cash ticker')
        else:
            ticker = await market.ticker(req.symbol)
        last = positive(ticker.get('lastPrice'))
        count = req.duration // (req.interval or 30)
        qty = positive(req.quantity)
        if not spec.minimum or not spec.min_notional or not spec.market_max:
            raise ValueError('Unverified Bybit size rules')
        cap = spec.market_max if self.product == 'spot' else spec.market_max / 2
        if (
            qty < spec.minimum * count
            or qty * last < spec.min_notional * count * Decimal('1.1')
            or qty > cap * count
        ):
            raise ValueError('TWAP child quantity outside Bybit limits')
        return {'lastPrice': str(last), 'childCount': count, 'childMaximum': format(cap, 'f')}

    async def check_active(self, req: PlaceIcebergOrder) -> None:
        seen: set[str] = set()
        for status in (2, 5, 6):
            page = await self.client.get(
                'strategy/list', strategyType='iceberg', status=str(status), pageSize=50
            )
            if page.get('nextCursor'):
                raise ValueError('Incomplete Bybit iceberg list')
            for item in rows(page.get('list')):
                sid = strategy_id(item.get('strategyId'))
                if (
                    sid in seen
                    or item.get('strategyType') != 'iceberg'
                    or item.get('status') != status
                ):
                    raise ValueError('Inconsistent Bybit iceberg list')
                if (
                    text(item.get('symbol')) == req.symbol
                    and text(item.get('category')) == CATEGORIES[self.product]
                ):
                    raise ValueError('Existing iceberg for this market')
                seen.add(sid)
        if len(seen) >= 10:
            raise ValueError('Bybit iceberg limit reached')

    async def authorize(self, req: Placement, payload: Row) -> None:
        spot = self.product == 'spot'
        if (await read.permissions(self.client, spot=spot))['canTrade'] is not True:
            raise ValueError('Bybit order permission unavailable')
        if isinstance(req, PlaceIcebergOrder):
            await self.check_active(req)
        if not spot:
            await verify_margin(self.client, text(req.margin_mode))
            await verify_position(
                self.client,
                req.symbol,
                int(str(payload['positionIdx'])),
                text(req.position_side),
                positive(req.quantity) if req.closing else None,
            )

    async def create(self, payload: Row) -> Row:
        status, raw = await Call('/v5/strategy/create', method='POST', payload=payload).send(
            ORIGIN, self.client.sign
        )
        data = row(raw)
        code = data.get('retCode')
        if status != 200 or type(code) is not int or code != 0:
            ack = rejected(code)
            return (
                {'status': 'unknown'}
                if status >= 500 or data.get('result')
                else {'status': ack.status, 'code': ack.code}
            )
        result = row(data.get('result'))
        if result.get('result') is not None:
            raise ValueError('Unexpected Bybit execution result')
        return {'status': 'accepted', 'strategyId': strategy_id(result.get('strategyId'))}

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
