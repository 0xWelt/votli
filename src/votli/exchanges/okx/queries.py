"""Read only the requested market or account slice. Never echo raw responses."""

import re
from decimal import Decimal

from votli.core.values import Row, number, positive
from votli.exchanges.okx import client as okx
from votli.exchanges.okx.order import check_size, instrument_type, price, product_terms, protection
from votli.products.derivatives import models as dm
from votli.products.derivatives import options
from votli.products.derivatives.positions import net_size
from votli.products.receipts import remaining


ORDER_FIELDS = 'ordId clOrdId side posSide tdMode ordType px sz accFillSz avgPx state uTime'
PROTECTION_FIELDS = (
    'tpTriggerPx slTriggerPx tpOrdPx slOrdPx tpTriggerPxType slTriggerPxType failCode '
    'tpTriggerRatio slTriggerRatio'
)
FIELDS = {
    'ticker': 'last bidPx askPx ts',
    'balance': 'ccy cashBal availBal eq frozenBal',
    'positions': 'mgnMode posSide pos availPos avgPx markPx upl margin',
    'pending': ORDER_FIELDS,
    'detail': ORDER_FIELDS,
    'fills': 'ordId clOrdId tradeId side posSide fillPx fillSz fee feeCcy ts',
}


async def product(symbol: str, action: str) -> Row:
    row = okx.one(await okx.get(okx.INSTRUMENTS, instType=instrument_type(symbol), instId=symbol))
    return product_terms(symbol, row, action=action)


async def verify_mode(args: dm.WriteRequest, auth: okx.Auth) -> Row:
    config = okx.one(await okx.get(okx.CONFIG, auth))
    await check_mode(args, auth, config)
    return config


async def check_mode(args: dm.WriteRequest, auth: okx.Auth, config: Row) -> None:
    if config.get('posMode') != ('net_mode' if args.one_way else 'long_short_mode'):
        raise ValueError('账户持仓模式不符，未修改账户模式')
    if (
        args.one_way
        and isinstance(args, (dm.PlaceOrder, dm.PlaceBatchOrders, dm.PlaceLadder))
        and args.action != 'close'
    ):
        await check_entry(args.symbol, auth, args.position_side, args.margin_mode)


def valid_field(key: str, value: str) -> bool:
    if key in ('clOrdId', 'algoClOrdId', 'attachAlgoClOrdId'):
        return bool(re.fullmatch('[A-Za-z0-9]{1,32}', value))
    if key in ('ordId', 'algoId', 'tradeId', 'ts', 'cTime', 'uTime', 'failCode'):
        return bool(re.fullmatch('[0-9]{1,32}', value))
    if key in ('feeCcy', 'ccy'):
        return bool(re.fullmatch('[A-Z0-9]{1,24}', value))
    if key in (
        'side',
        'posSide',
        'tdMode',
        'ordType',
        'state',
        'mgnMode',
        'tpTriggerPxType',
        'slTriggerPxType',
    ):
        return value in {
            'buy',
            'sell',
            'long',
            'short',
            'net',
            'isolated',
            'cross',
            'limit',
            'market',
            'post_only',
            'fok',
            'ioc',
            'optimal_limit_ioc',
            'live',
            'partially_filled',
            'filled',
            'canceled',
            'mmp_canceled',
            'last',
            'mark',
            'index',
        }
    return bool(re.fullmatch(r'-?[0-9]{1,32}(?:\.[0-9]{1,32})?', value))


def pick(row: Row, fields: str) -> Row:
    return {
        key: value
        for key in fields.split()
        if isinstance(value := row.get(key), str) and valid_field(key, value)
    }


def summary(row: Row, action: str) -> Row:
    result = pick(row, FIELDS[action])
    if action in ('pending', 'detail'):
        result.update(pick(row, PROTECTION_FIELDS))
        if row.get('instType') == 'OPTION':
            if row.get('ordType') in ('mmp', 'mmp_and_post_only', 'op_fok'):
                result['ordType'] = row['ordType']
            if row.get('tdMode') == 'cash':
                result['tdMode'] = 'cash'
            if row.get('pxType') in ('px', 'pxUsd', 'pxVol'):
                result.update(pick(row, 'pxUsd pxVol'))
                result['pxType'] = row['pxType']
    attached = row.get('attachAlgoOrds')
    if action in ('pending', 'detail') and isinstance(attached, list):
        result['attachAlgoOrds'] = [
            pick(a, PROTECTION_FIELDS + ' sz attachAlgoClOrdId')
            for a in attached
            if isinstance(a, dict)
        ]
    return result


def matches(r: Row, symbol: str) -> bool:
    kind = instrument_type(symbol)
    base = symbol.partition('-')[0]
    if r.get('instId') != symbol or r.get('instType', kind) != kind:
        return False
    if (
        kind == 'FUTURES'
        and r.get('instFamily', symbol.rsplit('-', 1)[0]) != symbol.rsplit('-', 1)[0]
    ):
        return False
    if kind == 'OPTION':
        code = options.series('okx', symbol)
        return (
            r.get('instFamily', code.family) == code.family
            and r.get('settleCcy', code.premium) == code.premium
            and r.get('optType', symbol[-1]) == symbol[-1]
            and ('stk' not in r or positive(r['stk']) == code.strike)
        )
    if kind == 'FUTURES' or symbol.endswith('-USD-SWAP'):
        return r.get('settleCcy', base) == base
    return True


async def scoped(path: str, symbol: str, auth: okx.Auth | None = None, **params: str) -> list[Row]:
    rows = await okx.get(path, auth, instId=symbol, **params)
    if any(not matches(r, symbol) for r in rows):
        raise ValueError('响应标的与请求不一致')
    return rows


async def detail(symbol: str, auth: okx.Auth, **identifier: str) -> Row:
    row = okx.one(await scoped(okx.ORDER, symbol, auth, **identifier))
    if not identifier or any(row.get(k) != v for k, v in identifier.items()):
        raise ValueError('订单标识不匹配')
    return row


async def balance(auth: okx.Auth, asset: str = 'USDT') -> Row:
    details = okx.one(await okx.get(okx.BALANCE, auth, ccy=asset)).get('details')
    if isinstance(details, list):
        return okx.one([d for d in details if isinstance(d, dict) and d.get('ccy') == asset])
    raise ValueError('余额响应格式错误')


async def check_entry(symbol: str, auth: okx.Auth, direction: str, margin: str) -> None:
    positions = await scoped(okx.POSITIONS, symbol, auth)
    for r in positions:
        if r.get('posSide') != 'net' or r.get('mgnMode') not in ('cross', 'isolated'):
            raise ValueError('Unexpected OKX net position')
        if r['mgnMode'] == margin:
            net_size(r.get('pos'), direction)


async def check_close(symbol: str, auth: okx.Auth, item: Row) -> None:
    direction, margin = item['posSide'], item['tdMode']
    positions = await scoped(okx.POSITIONS, symbol, auth)
    row = okx.one(
        [r for r in positions if r.get('posSide') == direction and r.get('mgnMode') == margin]
    )
    intent = 'long' if item['side'] == 'sell' else 'short'
    size = net_size(row.get('pos'), intent) if direction == 'net' else positive(row.get('pos'))
    available = row.get('availPos')
    if available not in (None, ''):
        size_cap = (
            net_size(available, intent)
            if direction == 'net' and str(available).startswith('-')
            else number(available)
        )
    else:
        size_cap = size
    # OKX only documents availPos for MARGIN and OPTION. Verify SWAP reservations independently.
    size -= await reserved(symbol, auth, direction, margin, item['side'])
    if positive(item['sz']) > min(size, size_cap):
        raise ValueError('可平张数不足')


async def reserved(
    symbol: str, auth: okx.Auth, direction: object, margin: object, side: object
) -> Decimal:
    frozen = Decimal(0)
    pending = await scoped(okx.PENDING, symbol, auth, instType=instrument_type(symbol), limit='100')
    if len(pending) >= 100:
        raise ValueError('挂单页已满，无法确认全部冻结量')
    for order in pending:
        if (
            order.get('posSide') not in (('net',) if direction == 'net' else ('long', 'short'))
            or order.get('tdMode') not in ('cross', 'isolated')
            or order.get('side') not in ('buy', 'sell')
        ):
            raise ValueError('挂单字段不完整，无法确认可平量')
        if order['posSide'] == direction and order['tdMode'] == margin and order['side'] == side:
            frozen += remaining(order)
    return frozen


async def amend_snapshot(
    symbol: str, auth: okx.Auth, item: Row, terms: Row, *, one_way: bool = False
) -> Row:
    row = await detail(symbol, auth, ordId=str(item['ordId']))
    remaining(row)
    direction = row.get('posSide')
    if one_way:
        if direction != 'net' or str(row.get('reduceOnly')).lower() != 'false':
            raise ValueError('Only net limit entries can be amended')
        direction = 'long' if row.get('side') == 'buy' else 'short'
        await check_entry(symbol, auth, direction, str(row.get('tdMode')))
    if (
        direction not in ('long', 'short')
        or row.get('tdMode') not in ('cross', 'isolated')
        or row.get('side') != ('buy' if direction == 'long' else 'sell')
        or row.get('ordType') != 'limit'
    ):
        raise ValueError('仅支持修改匹配方向的限价开仓单')
    attached = row.get('attachAlgoOrds')
    if attached is None or attached == []:
        attached = [row]
    if not isinstance(attached, list) or len(attached) != 1 or not isinstance(attached[0], dict):
        raise ValueError('需要一组可核对的附带止盈止损')
    algo = attached[0]
    protected = check_attached(row, algo)
    if any(
        row.get(k) not in (None, '', algo.get(k))
        for k in PROTECTION_FIELDS.split()
        if k != 'failCode'
    ):
        raise ValueError('保护字段不一致')
    total = item.get('newSz', row.get('sz'))
    px = item.get('newPx', row.get('px'))
    check_size(total, terms, protected=protected)
    if positive(total) <= number(row.get('accFillSz')):
        raise ValueError('新总张数必须大于累计成交张数')
    if price(px, terms) == price(row.get('px'), terms) and positive(total) == positive(
        row.get('sz')
    ):
        raise ValueError('没有实际变更')
    protection(
        str(direction), algo.get('tpTriggerPx') or None, algo.get('slTriggerPx') or None, px, terms
    )
    return summary(row, 'detail')


def check_attached(row: Row, algo: Row) -> bool:
    if any(
        source.get(key) not in (None, '')
        for source in (row, algo)
        for key in ('tpTriggerRatio', 'slTriggerRatio')
    ):
        raise ValueError('不支持修改附带比例保护的订单')
    if algo.get('failCode') not in ('', '0', None):
        raise ValueError('附带保护失败')
    protected = False
    for leg in ('tp', 'sl'):
        if algo.get(leg + 'TriggerPx') not in (None, ''):
            protected = True
            if algo.get(leg + 'OrdPx') != '-1' or algo.get(leg + 'TriggerPxType') != 'last':
                raise ValueError('附带保护与支持的模式不符')
        elif algo.get(leg + 'OrdPx') not in (None, '') or algo.get(leg + 'TriggerPxType') not in (
            None,
            '',
        ):
            raise ValueError('附带保护字段不完整')
    if not protected and algo is not row:
        raise ValueError('无法核对附带保护')
    return protected
