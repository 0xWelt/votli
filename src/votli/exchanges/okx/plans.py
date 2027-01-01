"""Build order previews and route trade requests."""

from votli.core import models as m
from votli.core.values import Row, positive
from votli.exchanges.okx import algos
from votli.exchanges.okx import client as okx
from votli.exchanges.okx.order import RatioProtection, check_size, ladder, order, price
from votli.products.derivatives import models as dm


def targets(args: dm.WriteRequest, terms: Row) -> list[Row]:
    items = build(args, terms)
    if isinstance(args, dm.PlaceOrder) and (args.tp is not None or args.sl is not None):
        legs = items[0]['attachAlgoOrds']
        if not isinstance(legs, list) or len(legs) != 1 or not isinstance(legs[0], dict):
            raise ValueError('Expected one native fixed protection')
        if args.has_limits:
            check_size(args.quantity, terms)
        for name, source, limit in (
            ('tp', args.tp_type, args.tp_limit),
            ('sl', args.sl_type, args.sl_limit),
        ):
            if source:
                legs[0][name + 'TriggerPxType'] = source
            if limit is not None:
                price(limit, terms)
                legs[0][name + 'OrdPx'] = limit
    if isinstance(args, m.LimitPolicy) and (args.post_only or args.tif != 'gtc'):
        for item in items:
            item['ordType'] = 'post_only' if args.post_only else args.tif
    if args.one_way and isinstance(args, (dm.PlaceOrder, dm.PlaceBatchOrders, dm.PlaceLadder)):
        for item in items:
            item['posSide'] = 'net'
            if args.action == 'close':
                item['reduceOnly'] = True
    return items


def build(args: dm.WriteRequest, terms: Row) -> list[Row]:
    symbol = args.symbol
    if isinstance(args, dm.AlgoWrite):
        desired = algos.target(args, terms)
        return [algos.amendment(args, desired) if isinstance(args, dm.AmendAlgoOrder) else desired]
    if isinstance(args, dm.CancelOrder):
        if not 1 <= len(args.order_ids) <= 20 or len(set(args.order_ids)) != len(args.order_ids):
            raise ValueError('须指定 1 至 20 个不重复的 ordId')
        return [{'instId': symbol, 'ordId': v} for v in args.order_ids]
    if isinstance(args, dm.AmendOrder):
        return [amendment(args, terms)]
    if isinstance(args, dm.PlaceOrder) and args.action == 'close':
        return [
            order(
                symbol,
                args.position_side,
                args.margin_mode,
                args.quantity,
                args.price,
                terms,
                opening=False,
            )
        ]
    if (
        isinstance(args, dm.PlaceOrder)
        and args.action == 'open'
        and (args.tp_pct is not None or args.sl_pct is not None)
    ):
        split = RatioProtection(
            tuple(args.tp_pct or ()), tuple(args.tp_quantities or ()), args.sl_pct
        )
        return [
            order(
                symbol,
                args.position_side,
                args.margin_mode,
                args.quantity,
                args.price,
                terms,
                opening=True,
                targets=split,
            )
        ]
    if isinstance(args, dm.PlaceBatchOrders):
        if not 2 <= len(args.order) <= 20:
            raise ValueError('批量开仓须提供 2 至 20 笔')
        levels = [(*row, None, None) if len(row) == 2 else row for row in args.order]
    elif isinstance(args, dm.PlaceLadder):
        lot = args.lot or terms.get('lotSz')
        if not lot or not isinstance(lot, str):
            raise ValueError('请明确 --lot 或使用 --check 核对产品')
        if terms and positive(lot) != positive(terms['lotSz']):
            raise ValueError('指定步长与合约不符')
        levels = [
            (px, sz, args.tp, args.sl)
            for px, sz in ladder(args.start, args.end, args.count, args.quantity, lot)
        ]
    else:
        levels = [(args.price, args.quantity, args.tp, args.sl)]
    return [
        order(
            symbol,
            args.position_side,
            args.margin_mode,
            sz,
            px,
            terms,
            opening=True,
            targets=None if tp is None and sl is None else (tp, sl),
            limit_only=isinstance(args, dm.PlaceOrder) and args.limit_only,
        )
        for px, sz, tp, sl in levels
    ]


def route(action: str, count: int) -> str:
    if action in algos.WRITES:
        return {'protect': okx.ALGO, 'amend-algo': okx.AMEND_ALGO, 'cancel-algo': okx.CANCEL_ALGO}[
            action
        ]
    if action == 'cancel':
        return okx.CANCEL if count == 1 else okx.CANCEL_BATCH
    if action == 'amend':
        return okx.AMEND
    return okx.ORDER if count == 1 else okx.BATCH


def amendment(args: dm.AmendOrder, terms: Row) -> Row:
    item: Row = {'instId': args.symbol, 'ordId': args.order_id, 'cxlOnFail': False}
    if args.quantity is not None:
        check_size(args.quantity, terms)
        item['newSz'] = args.quantity
    if args.price is not None:
        price(args.price, terms)
        item['newPx'] = args.price
    if args.quantity is None and args.price is None:
        raise ValueError('需要新的限价或总张数')
    return item


def protection_mode(item: Row) -> str:
    legs = item.get('attachAlgoOrds')
    if not isinstance(legs, list):
        return 'none'
    return (
        '_'.join(
            side
            for side in ('tp', 'sl')
            if any(side + 'TriggerPx' in leg or side + 'TriggerRatio' in leg for leg in legs)
        )
        or 'none'
    )
