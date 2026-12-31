"""Private algo reads and position-bound, fixed-size TP/SL plans."""

import re
import time
from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.common import Row, positive
from votli.cex.okx import client as okx
from votli.cex.okx import queries
from votli.cex.okx.order import check_size, instrument_type, price, protection


if TYPE_CHECKING:
    from decimal import Decimal


WRITES = ('protect', 'amend-algo', 'cancel-algo')
GROUPS = ('conditional,oco', 'trigger', 'move_order_stop')
NOTICE = '独立条件单可分别触发。OCO 一边触发后另一边失效。市价可能滑点。受理后须核对策略状态、成交及剩余仓位。'
FIELDS = (
    'algoId algoClOrdId ordType state tdMode side posSide sz actualSz actualPx actualSide closeFraction reduceOnly triggerPx triggerPxType ordPx callbackRatio callbackSpread activePx cTime uTime ordId tpOrdKind '
    + queries.PROTECTION_FIELDS
)
ENUMS = {
    'ordType': ('conditional', 'oco', 'trigger', 'move_order_stop'),
    'state': (
        'live',
        'pause',
        'effective',
        'partially_effective',
        'canceled',
        'order_failed',
        'partially_failed',
        'partially_canceled',
    ),
    'actualSide': ('tp', 'sl'),
    'tpOrdKind': ('condition', 'limit'),
    'triggerPxType': ('last', 'mark', 'index'),
}


def summary(row: Row) -> Row:
    result = queries.pick(row, FIELDS)
    for key, options in ENUMS.items():
        result.pop(key, None)
        if row.get(key) in options:
            result[key] = row[key]
    flag = row.get('reduceOnly')
    if isinstance(flag, bool) or flag in ('true', 'false'):
        result['reduceOnly'] = str(flag).lower()
    if not re.fullmatch('[1-9][0-9]{0,31}', str(result.get('algoId'))) or 'ordType' not in result:
        raise ValueError('策略标识或类型无效')
    return result


async def pending(symbol: str, auth: okx.Auth, limit: int = 100) -> list[Row]:
    orders: list[Row] = []
    for group in GROUPS:
        rows = await queries.scoped(
            okx.ALGOS,
            symbol,
            auth,
            instType=instrument_type(symbol),
            ordType=group,
            limit=str(limit),
        )
        for row in rows:
            if row.get('ordType') not in group.split(','):
                raise ValueError('策略类型与查询不符')
            orders.append(summary(row))
    if len({r['algoId'] for r in orders}) != len(orders):
        raise ValueError('策略标识重复，请重新核对')
    return orders


def full_groups(orders: list[Row], limit: int) -> list[str]:
    return [g for g in GROUPS if sum(r['ordType'] in g.split(',') for r in orders) >= limit]


async def detail(symbol: str, auth: okx.Auth, **by: str) -> Row:
    row = okx.one(await okx.get(okx.ALGO, auth, **by))
    if (
        row.get('instId') != symbol
        or row.get('instType', instrument_type(symbol)) != instrument_type(symbol)
        or any(row.get(k) != v for k, v in by.items())
    ):
        raise ValueError('策略标识或合约不匹配')
    return summary(row)


def target(args: m.AlgoWrite, terms: Row) -> Row:
    if isinstance(args, m.CancelAlgoOrder):
        return {'instId': args.symbol, 'algoId': args.algo_id}
    check_size(
        args.quantity, terms, market=not args.limit_only, protected=True, limit_only=args.limit_only
    )
    if args.has_limits:
        check_size(args.quantity, terms)
    if args.tp is None and args.sl is None:
        raise ValueError('至少指定 --tp 或 --sl')
    if args.tp is not None and args.sl is not None:
        protection(args.position_side, args.tp, args.sl, None, terms)
    result: Row = {
        'instId': args.symbol,
        'tdMode': args.margin_mode,
        'posSide': 'net' if args.one_way else args.position_side,
        'side': 'buy' if args.position_side == 'short' else 'sell',
        'reduceOnly': True,
        'sz': args.quantity,
        'ordType': 'oco' if args.tp and args.sl else 'conditional',
    }
    for leg in ('tp', 'sl'):
        px = getattr(args, leg)
        source = getattr(args, leg + '_type')
        if px is None:
            if source:
                raise ValueError('触发依据缺少对应触发价')
            continue
        if isinstance(args, m.AmendAlgoOrder) and source is None:
            raise ValueError(f'改单须明确指定 --{leg}-type，避免意外改变触发依据')
        price(px, terms)
        limit = args.tp_limit if leg == 'tp' else args.sl_limit
        if limit is not None:
            price(limit, terms)
        result.update(
            {
                leg + 'TriggerPx': px,
                leg + 'TriggerPxType': source or 'last',
                leg + 'OrdPx': limit if limit is not None else '-1',
            }
        )
    return result


def amendment(args: m.AmendAlgoOrder, desired: Row) -> Row:
    payload: Row = {
        'instId': args.symbol,
        'algoId': args.algo_id,
        'newSz': args.quantity,
        'cxlOnFail': False,
    }
    for k, v in desired.items():
        if k.startswith(('tp', 'sl')):
            payload['new' + k[0].upper() + k[1:]] = v
    return payload


async def check_prices(item: Row) -> None:
    refs: dict[str, Decimal] = {}
    for leg in ('tp', 'sl'):
        if leg + 'TriggerPx' not in item:
            continue
        kind = str(item[leg + 'TriggerPxType'])
        if kind not in refs:
            symbol = str(item['instId'])
            if kind == 'mark':
                row = okx.one(
                    await queries.scoped(okx.MARK, symbol, instType=instrument_type(symbol))
                )
            else:
                row = okx.one(await queries.scoped(okx.TICKER, symbol))
            if abs(time.time_ns() // 1_000_000 - positive(row.get('ts'))) > 10000:
                raise ValueError('策略参考行情已过期')
            refs[kind] = positive(row.get('markPx' if kind == 'mark' else 'last'))
        above = (leg == 'tp') == (item['side'] == 'sell')
        trigger = positive(item[leg + 'TriggerPx'])
        if (above and trigger <= refs[kind]) or (not above and trigger >= refs[kind]):
            raise ValueError(f'{leg} 触发价已越过 {kind} 行情')


async def existing(args: m.AmendAlgoOrder | m.CancelAlgoOrder, auth: okx.Auth) -> Row:
    old = await detail(args.symbol, auth, algoId=args.algo_id)
    if isinstance(args, m.CancelAlgoOrder) and args.trigger:
        if (
            old.get('state') != 'live'
            or old.get('ordType') != 'trigger'
            or old.get('posSide') not in (('net',) if args.one_way else ('long', 'short'))
        ):
            raise ValueError('Expected a pending OKX trigger')
        return old
    if (
        old.get('state') != 'live'
        or old['ordType']
        not in (
            ('conditional', 'oco', 'move_order_stop')
            if isinstance(args, m.CancelAlgoOrder)
            else ('conditional', 'oco')
        )
        or not (
            (
                old.get('posSide') == 'net'
                and old.get('reduceOnly') == 'true'
                and old.get('side') in ('buy', 'sell')
            )
            if args.one_way
            else (old.get('side'), old.get('posSide')) in (('buy', 'short'), ('sell', 'long'))
        )
        or old.get('tdMode') not in ('cross', 'isolated')
    ):
        raise ValueError('仅允许操作待触发的平仓止盈止损或 OCO')
    if isinstance(args, m.AmendAlgoOrder):
        if old.get('tpTriggerRatio') or old.get('slTriggerRatio'):
            raise ValueError('不支持修改比例保护')
        desired = target(args, {})
        if any(
            old.get(k) != desired[k] for k in ('ordType', 'side', 'posSide', 'tdMode')
        ) or old.get('closeFraction'):
            raise ValueError('仅支持同方向、同模式、同类型固定张数改单')
        positive(old.get('sz'))
        for leg in ('tp', 'sl'):
            key = leg + 'TriggerPx'
            if (key in old) != (key in desired) or (key in old and old.get(leg + 'OrdPx') != '-1'):
                raise ValueError('不能增删保护腿或改写限价保护')
    return old


def verify_pending(current: Row, snapshot: Row) -> None:
    # The pending list and detail endpoints expose different metadata.
    fields = 'state ordType tdMode side posSide sz closeFraction reduceOnly tpOrdKind uTime'
    keys = (fields + ' ' + queries.PROTECTION_FIELDS).split()
    if any(current.get(k) != snapshot.get(k) for k in keys if k != 'failCode'):
        raise ValueError('待触发列表与策略详情不一致，请重新核对')


async def check_capacity(
    args: m.PlaceAlgoOrder | m.PlaceTriggerOrder | m.PlaceTrailingStop,
    auth: okx.Auth,
    item: Row,
    old: Row | None,
) -> None:
    orders = await pending(args.symbol, auth)
    if full_groups(orders, 100):
        raise ValueError('策略页已满，无法核对可用数量')
    total = positive(item['sz'])
    found = False
    for r in orders:
        if old and r['algoId'] == old['algoId']:
            verify_pending(r, old)
            found = True
            continue
        if (
            r.get('tdMode') not in ('isolated', 'cross')
            or r.get('side') not in ('buy', 'sell')
            or r.get('posSide') not in (('net',) if args.one_way else ('long', 'short'))
        ):
            raise ValueError('策略方向不明确')
        if any(r[k] != item[k] for k in ('tdMode', 'posSide', 'side')):
            continue
        if r.get('closeFraction') or r.get('state') != 'live':
            raise ValueError('存在动态数量或异常状态的平仓策略')
        # An OCO is one row. Independent stops can each execute on a reversal.
        total += positive(r.get('sz'))
    if old and not found:
        raise ValueError('目标策略已不在待触发列表')
    (await queries.check_close(args.symbol, auth, item | {'sz': format(total, 'f')}))
    (await check_prices(item))


def outcome(item: Row, response: Row) -> Row:
    """Require an exact ID match. Contradictions and timeouts are never retried."""
    top = okx.code(response.get('code'))
    rows = response.get('data')
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError('策略回执笔数异常')
    row = rows[0]
    key = 'algoId' if 'algoId' in item else 'algoClOrdId'
    status = okx.code(row.get('sCode'))
    if row.get(key) != item[key] or top in okx.UNCERTAIN or status in okx.UNCERTAIN:
        raise ValueError('策略回执不确定')
    result: Row = {key: item[key], 'code': top, 'sCode': status}
    if top == '1' and status != '0' and (key == 'algoId' or not row.get('algoId')):
        return result | {'status': 'rejected'}
    aid = row.get('algoId')
    if (
        top != '0'
        or status != '0'
        or not isinstance(aid, str)
        or not re.fullmatch('[1-9][0-9]{0,31}', aid)
    ):
        raise ValueError('策略回执矛盾')
    return result | {'status': 'accepted', 'algoId': aid}
