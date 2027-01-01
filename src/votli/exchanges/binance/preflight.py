"""Authorise one native action against fresh exchange state, without changing settings."""

import time
from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.values import Row, number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import market, read, request
from votli.exchanges.binance.intent import CAUTION, native_number, targets
from votli.products.derivatives import models as dm
from votli.products.derivatives.models import side
from votli.products.derivatives.positions import net_size
from votli.products.receipts import identify, remaining


if TYPE_CHECKING:
    from decimal import Decimal

    from votli.exchanges.binance.client import BinanceAuth


async def verify_mode(
    auth: BinanceAuth, symbol: str, requested: object, *, one_way: bool = False
) -> None:
    config = api.row(await api.get(api.CONFIG, auth))
    if config.get('dualSidePosition') is not (not one_way):
        raise UnsupportedError('Binance 持仓模式不符，未修改账户模式')
    if config.get('canTrade') is not True:
        raise ValueError('无法确认 Binance 账户可交易')
    if requested is not None:
        if requested == 'isolated' and config.get('multiAssetsMargin') is not False:
            raise UnsupportedError('逐仓须确认单资产模式，未修改设置')
        if (await read.margin(auth, symbol)) != requested:
            raise ValueError('指定保证金模式与合约设置不一致，未修改设置')


def check_mode(rows: list[Row], *, net: bool) -> None:
    if any(row['posSide'] not in (('net',) if net else ('long', 'short')) for row in rows):
        raise ValueError('Binance position mode mismatch')


async def check_net_entry(auth: BinanceAuth, symbol: str, item: Row) -> None:
    account_positions = await read.positions(auth, symbol)
    check_mode(account_positions, net=True)
    for position in account_positions:
        net_size(position['pos'], 'long' if item['side'] == 'buy' else 'short')


async def capacity(auth: BinanceAuth, symbol: str, item: Row) -> None:
    positions = await read.positions(auth, symbol)
    net = item['posSide'] == 'net'
    check_mode(positions, net=net)
    pos = read.one([r for r in positions if r['posSide'] == item['posSide']])
    available = (
        net_size(pos['pos'], 'long' if item['side'] == 'sell' else 'short')
        if net
        else positive(pos['pos'])
    )
    ordinary = await read.pending(auth, symbol)
    strategies = await read.pending(auth, symbol, strategy=True)
    available = after_reservations(available, ordinary + strategies, item, net=net)
    # An intervening fill can shrink both the position and the open list.
    fresh = await read.positions(auth, symbol)
    check_mode(fresh, net=net)
    after = read.one([r for r in fresh if r['posSide'] == item['posSide']])
    if number(str(after['pos']).removeprefix('-')) != number(
        str(pos['pos']).removeprefix('-')
    ) or str(after['pos']).startswith('-') != str(pos['pos']).startswith('-'):
        raise ValueError('核验期间仓位数量变化，未发送')
    if positive(item['sz']) > available:
        raise ValueError('扣除普通单与独立策略平仓余量后，剩余仓位不足')


def after_reservations(available: Decimal, orders: list[Row], item: Row, *, net: bool) -> Decimal:
    check_mode(orders, net=net)
    for row in orders:
        if row['posSide'] != item['posSide'] or row['side'] != item['side']:
            continue
        if row['closePosition']:
            raise ValueError('已有动态全平委托，无法核实可用数量')
        available -= remaining(row) if 'ordId' in row else positive(row['sz'])
    return available


def amendment(current: Row, change: Row) -> Row:
    if (
        current['ordType'] != 'limit'
        or current.get('origType') != 'LIMIT'
        or current.get('timeInForce') != 'GTC'
        or current.get('priceMatch') != 'NONE'
        or (
            current['posSide'] != 'net'
            and current['side'] != side(str(current['posSide']), opening=True)
        )
        or current['reduceOnly']
        or current['closePosition']
    ):
        raise UnsupportedError('Binance 只改普通 GTC 限价开仓单')
    remaining(current)
    px = native_number(change.get('newPx', current['px']))
    size = native_number(change.get('newSz', current['sz']))
    if positive(size) <= number(current['accFillSz']):
        raise ValueError('修改后总量必须大于已成交量')
    if positive(px) == positive(current['px']) and positive(size) == positive(current['sz']):
        raise ValueError('价格和数量均未变动')
    return change | {'newPx': px, 'newSz': size}


async def strategy_snapshot(
    auth: BinanceAuth, symbol: str, item: Row, *, net: bool = False, inverse: bool = False
) -> Row:
    row = await read.detail(
        auth, symbol, order_id=str(item['algoId']), strategy=True, inverse=inverse
    )
    check_mode([row], net=net)
    if (
        row['state'] != 'live'
        or 'actualOrdId' in row
        or row['ordType']
        not in ('stop', 'stop_market', 'take_profit', 'take_profit_market', 'trailing_stop_market')
        or (
            not item.get('trigger')
            and (
                not row['reduceOnly']
                if net
                else row['side'] != side(str(row['posSide']), opening=False)
            )
        )
    ):
        raise UnsupportedError('仅撤销待触发策略，独立触发单需要 --trigger')
    orders = await read.pending(auth, symbol, strategy=True, inverse=inverse)
    listed = read.one([r for r in orders if r['algoId'] == item['algoId']])
    # Query and list responses have distinct optional metadata.
    keys = (
        'algoClOrdId',
        'ordType',
        'side',
        'posSide',
        'state',
        'sz',
        'closePosition',
        'reduceOnly',
        'uTime',
        'priceProtect',
        'slTriggerPx',
        'slOrdPx',
        'slTriggerPxType',
        'tpTriggerPx',
        'tpOrdPx',
        'activatePrice',
        'callbackRate',
        'triggerType',
        'tpTriggerPxType',
    )
    if any(row.get(k) != listed.get(k) for k in keys):
        raise ValueError('Binance 策略详情与待触发列表不符')
    return row


async def snapshots(
    auth: BinanceAuth,
    symbol: str,
    action: str,
    items: list[Row],
    *,
    net: bool = False,
    inverse: bool = False,
) -> list[Row]:
    if action == 'cancel-algo':
        return [(await strategy_snapshot(auth, symbol, items[0], net=net, inverse=inverse))]
    if action == 'amend':
        rows = [
            await read.detail(auth, symbol, order_id=str(i['ordId']), inverse=inverse)
            for i in items
        ]
    else:
        pending = await read.pending(auth, symbol, inverse=inverse)
        rows = [
            read.one([row for row in pending if row['ordId'] == item['ordId']]) for item in items
        ]
    check_mode(rows, net=net)
    return rows


async def changing(
    auth: BinanceAuth,
    symbol: str,
    action: str,
    items: list[Row],
    *,
    net: bool = False,
    inverse: bool = False,
) -> list[Row]:
    current = await snapshots(auth, symbol, action, items, net=net, inverse=inverse)
    prepared = []
    for old, change in zip(current, items, strict=True):
        if action == 'cancel-algo':
            prepared.append(change | {'sourceClientId': old['algoClOrdId']})
            continue
        updated = amendment(old, change) if action == 'amend' else change
        expected = {k: old[k] for k in ('side', 'posSide', 'ordType', 'sz', 'px', 'accFillSz')}
        prepared.append(updated | expected | {'sourceClientId': old['clOrdId']})
    emit(venue='binance', action=action, current=current, change=prepared, warning=CAUTION[action])
    if (await snapshots(auth, symbol, action, items, net=net, inverse=inverse)) != current:
        raise ValueError('Binance 订单在复核期间变化，未发送')
    return prepared


def stable(terms: Row) -> Row:
    return {
        k: v
        for k, v in terms.items()
        if k
        not in ('triggerReference', 'markPrice', 'quoteTime', 'priceMatchReference', 'bookTime')
    }


async def prepare(
    auth: BinanceAuth, args: dm.WriteRequest, items: list[Row], terms: Row
) -> tuple[list[Row], api.Endpoint, Row]:
    start = time.monotonic()
    symbol = args.symbol
    action = args.action
    seed = str(items[0].get('clOrdId') or items[0].get('algoClOrdId', ''))
    if isinstance(args, dm.PlaceOrder) and args.client_id is not None and seed != args.client_id:
        raise ValueError('Unexpected Binance client ID')
    if identify(targets(args), seed) != items:
        raise ValueError('Binance 预览与交易参数不符')
    (await verify_mode(auth, symbol, items[0].get('tdMode'), one_way=args.one_way))
    if action in ('close', 'protect'):
        (await capacity(auth, symbol, items[0]))
    if action in ('cancel', 'amend', 'cancel-algo'):
        items = await changing(auth, symbol, action, items, net=args.one_way)
    if args.one_way and action in ('open', 'batch', 'amend'):
        await check_net_entry(auth, symbol, items[0])
    fresh = await market.check(symbol, action, items)
    if stable(fresh) != stable(terms):
        raise ValueError('Binance 产品规格已变化，请重新核对')
    if time.monotonic() - start > 10:
        raise ValueError('Binance 提交前复核超过 10 秒，请重新核对')
    endpoint, params = request.build(action, items)
    return items, endpoint, params
