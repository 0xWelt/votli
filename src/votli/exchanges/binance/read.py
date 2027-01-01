"""Symbol-scoped Binance reads shared by the CLI and transaction preflight."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.values import Row, number
from votli.exchanges.binance import client as api
from votli.exchanges.binance import fields, history
from votli.products.derivatives import models as dm


if TYPE_CHECKING:
    from votli.exchanges.binance.client import BinanceAuth


def one(rows: list[Row]) -> Row:
    if len(rows) != 1:
        raise ValueError('Binance 未返回唯一记录')
    return rows[0]


def unique(rows: list[Row], key: str) -> list[Row]:
    if len({row[key] for row in rows}) != len(rows):
        raise ValueError('Binance 返回重复标识')
    return rows


async def margin(auth: BinanceAuth, symbol: str) -> str:
    config = one(api.rows((await api.get(api.SYMBOL, auth, symbol=symbol)), symbol))
    return fields.choice(config.get('marginType'), fields.MARGINS)


async def positions(auth: BinanceAuth, symbol: str) -> list[Row]:
    raw = api.rows((await api.get(api.POSITIONS, auth, symbol=symbol)), symbol)
    rows = unique(
        [fields.position(r, settle=symbol.partition('_')[0][-4:]) for r in raw], 'posSide'
    )
    if len(rows) > 1 and any(r['posSide'] == 'net' for r in rows):
        raise ValueError('Binance 持仓模式不一致')
    return rows


async def detail(
    auth: BinanceAuth,
    symbol: str,
    *,
    strategy: bool = False,
    inverse: bool = False,
    order_id: str | None = None,
    client_id: str | None = None,
) -> Row:
    if bool(order_id) == bool(client_id):
        raise ValueError('必须指定唯一的订单标识')
    params: Row = {} if strategy else {'symbol': symbol}
    if order_id:
        params['algo_id' if strategy else 'order_id'] = int(fields.identifier(order_id))
        expected = 'algoId' if strategy else 'ordId'
    else:
        params['client_algo_id' if strategy else 'orig_client_order_id'] = fields.client_id(
            client_id or ''
        )
        expected = 'algoClOrdId' if strategy else 'clOrdId'
    endpoint = (
        (api.CM_ALGO if strategy else api.CM_ORDER)
        if inverse
        else (api.ALGO if strategy else api.ORDER)
    )
    result = await api.get(endpoint, auth, **params)
    row = fields.order(api.row(result, symbol), strategy=strategy)
    if row[expected] != (order_id or client_id):
        raise ValueError('Binance 订单标识与查询不符')
    return row


async def pending(
    auth: BinanceAuth, symbol: str, *, strategy: bool = False, inverse: bool = False
) -> list[Row]:
    endpoint = (
        (api.CM_ALGOS if strategy else api.CM_PENDING)
        if inverse
        else (api.ALGOS if strategy else api.PENDING)
    )
    raw = api.rows(await api.get(endpoint, auth, symbol=symbol), symbol)
    rows = unique(
        [fields.order(r, strategy=strategy) for r in raw], 'algoId' if strategy else 'ordId'
    )
    unique(rows, 'algoClOrdId' if strategy else 'clOrdId')
    for row in rows:
        if strategy:
            if row['state'] != 'live' or 'actualOrdId' in row:
                raise ValueError('Binance 策略正在触发或状态异常，请重新核查')
        else:
            done = number(row['accFillSz'])
            if row['state'] != ('partially_filled' if done else 'live') or done >= number(
                row['sz']
            ):
                raise ValueError('Binance 挂单状态或已成交数量异常')
    return sorted(rows, key=lambda row: str(row['uTime']), reverse=True)


async def open_orders(args: m.GetOpenOrders | dm.GetOpenAlgoOrders, auth: BinanceAuth) -> Row:
    limit = args.limit
    result: Row = {}
    capped = []
    if isinstance(args, m.GetOpenOrders):
        orders = await pending(auth, args.symbol)
        if len(orders) > limit:
            capped.append('ordinary')
        result.update(data=orders[:limit], ordinaryCount=min(len(orders), limit))
        if args.ordinary_only:
            return result | {'possiblyTruncated': capped, 'warning': '仅普通委托，未查询策略单。'}
    all_algos = await pending(auth, args.symbol, strategy=True)
    if len(all_algos) > limit:
        capped.append('algos')
    algos = all_algos[:limit]
    result['algos' if isinstance(args, m.GetOpenOrders) else 'data'] = algos
    counts: dict[str, int] = {}
    for row in algos:
        key = str(row['ordType'])
        counts[key] = counts.get(key, 0) + 1
    return result | {
        'algoCounts': counts,
        'possiblyTruncated': capped,
        'warning': '普通单和策略单分别查询，按更新时间各自截取。条件单相互独立，不代表已成交或足额保护。',
    }


def validate(args: dm.ReadRequest) -> None:
    if isinstance(args, m.Archive) and args.kind == 'positions':
        raise UnsupportedError('Binance 没有等价历史仓位接口，不根据成交重建')
    if isinstance(args, m.Recent) and not 1 <= args.limit <= 100:
        raise ValueError('查询数量为 1 至 100')
    if isinstance(args, (m.GetOrder, dm.GetAlgoOrder)):
        order_id = args.order_id if isinstance(args, m.GetOrder) else args.algo_id
        if order_id:
            fields.identifier(order_id)


async def query(args: dm.ReadRequest, auth: BinanceAuth, *, settle: str, product: str) -> Row:
    action = args.action
    result: Row = {'venue': 'binance', 'action': action}
    if isinstance(args, m.GetBalance):
        raw = api.rows(await api.get(api.BALANCE, auth))
        row = one([r for r in raw if r.get('asset') == settle])
        return result | {'data': [fields.balance(row)]}
    symbol = args.symbol
    result.update(instId=symbol, sizeUnit=symbol.partition('_')[0][:-4])
    if isinstance(args, m.Archive):
        result['settle'] = settle
        return result | await history.fetch(auth, symbol, args.kind, product=product, settle=settle)
    if isinstance(args, (m.GetOpenOrders, dm.GetOpenAlgoOrders)):
        return result | (await open_orders(args, auth))
    if isinstance(args, m.GetPositions):
        rows = await positions(auth, symbol)
        mode = (await margin(auth, symbol)) if rows else None
        result.update(
            data=[row | {'mgnMode': mode} for row in rows],
            warning='持仓和保证金模式分别查询，未推算可平数量。',
        )
    elif isinstance(args, m.GetOrder):
        result['data'] = [
            (await detail(auth, symbol, order_id=args.order_id, client_id=args.client_id))
        ]
    elif isinstance(args, dm.GetAlgoOrder):
        result['data'] = [
            (
                await detail(
                    auth,
                    symbol,
                    strategy=True,
                    order_id=args.algo_id,
                    client_id=args.algo_client_id,
                )
            )
        ]
    elif isinstance(args, m.GetFills):
        rows = api.rows((await api.get(api.FILLS, auth, symbol=symbol, limit=args.limit)), symbol)
        if len(rows) > args.limit:
            raise ValueError('Binance 成交数量超过请求上限')
        data = unique([fields.execution(r) for r in rows], 'tradeId')
        result.update(
            data=sorted(data, key=lambda row: str(row['ts']), reverse=True),
            possiblyTruncated=['fills'] if len(data) == args.limit else [],
            warning='仅最近七天内的最新成交。commission 沿用 Binance 原始符号。',
        )
    else:
        raise UnsupportedError('未接入该 Binance 查询')
    return result
