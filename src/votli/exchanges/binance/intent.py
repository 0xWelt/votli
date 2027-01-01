"""Translate one order intent to one native Binance operation. Never synthesize legs."""

from typing import TYPE_CHECKING
from uuid import uuid4

from votli.core.errors import UnsupportedError
from votli.core.values import Row, positive
from votli.exchanges.binance.client import check_deadline
from votli.exchanges.binance.fields import identifier
from votli.products.derivatives import models as dm
from votli.products.derivatives.models import side
from votli.products.receipts import identify


if TYPE_CHECKING:
    from votli.core import models as m


STP_MODES: tuple[dm.SelfTradePrevention, ...] = ('expire_maker', 'expire_taker', 'expire_both')
UNPROTECTED = 'Binance 没有等价的开仓附带止盈止损，未发送订单'
CAUTION = {
    'open': '无附带止盈止损，成交后无本单保护。',
    'batch': '每笔均无附带保护。交易所并发处理，可能部分受理或成交，不回滚。',
    'amend': '仅改普通限价开仓单。交易所会重新排队，状态变化可能使原单撤销。',
    'cancel': '仅撤指定普通委托，已成交部分无法撤销。',
    'cancel-algo': '仅撤指定条件单，可能失去已有保护。',
    'close': '仅按指定数量平仓，不会调整任何其他订单。',
    'protect': '单个独立条件单，触发后市价平仓。没有 OCO 关系，也不绑定某一笔开仓。',
}


def native_number(value: object) -> str:
    text = format(positive(value), 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def ordinary(
    args: dm.PlaceBatchOrders | dm.PlaceOrder, size: m.Amount, price: m.Amount | None
) -> Row:
    match = args.price_match if isinstance(args, dm.PlaceOrder) else None
    item: Row = {
        'instId': args.symbol,
        'tdMode': args.margin_mode,
        'posSide': 'net' if args.one_way else args.position_side,
        'side': args.side,
        'sz': native_number(size),
        'ordType': 'market' if price is None and match is None else 'limit',
    }
    if args.one_way and args.action == 'close':
        item['reduceOnly'] = True
    if price is not None:
        item['px'] = native_number(price)
    elif match is not None:
        item['priceMatch'] = match.upper()
    if item['ordType'] == 'limit':
        item['timeInForce'] = 'GTX' if args.post_only else args.tif.upper()
        if isinstance(args, dm.PlaceOrder) and args.good_till_date is not None:
            check_deadline(args.good_till_date)
            item['goodTillDate'] = args.good_till_date
        if args.self_trade_prevention is not None:
            item['selfTradePreventionMode'] = args.self_trade_prevention.upper()
        elif item['timeInForce'] in ('GTC', 'IOC'):
            item['selfTradePreventionMode'] = 'EXPIRE_TAKER'
    return item


def protect(args: dm.PlaceAlgoOrder) -> Row:
    if args.tp is not None and args.sl is not None:
        raise UnsupportedError('Binance USDⓈ-M 不支持等价 OCO，未生成独立的两张单')
    if args.tp is None and args.sl is None:
        raise ValueError('须明确提供一个止盈或止损价')
    if (args.tp is None and args.tp_type) or (args.sl is None and args.sl_type):
        raise ValueError('触发依据缺少对应触发价')
    tp = args.tp is not None
    leg = 'tp' if tp else 'sl'
    return {
        'instId': args.symbol,
        'tdMode': args.margin_mode,
        'posSide': 'net' if args.one_way else args.position_side,
        'side': side(args.position_side, opening=False),
        'sz': native_number(args.quantity),
        **({'reduceOnly': True} if args.one_way else {}),
        'ordType': 'conditional',
        'nativeType': 'TAKE_PROFIT_MARKET' if tp else 'STOP_MARKET',
        leg + 'TriggerPx': native_number(args.tp if tp else args.sl),
        leg + 'TriggerPxType': (args.tp_type if tp else args.sl_type) or 'last',
    }


def entry(args: dm.PlaceOrder | dm.PlaceBatchOrders) -> list[Row]:
    if isinstance(args, dm.PlaceOrder):
        flags = (args.tp, args.sl, args.tp_pct, args.sl_pct, args.trigger_type, args.tp_quantities)
        if any(value is not None for value in flags):
            raise UnsupportedError(UNPROTECTED)
        return [ordinary(args, args.quantity, args.price)]
    if any(len(order) != 2 for order in args.order):
        raise UnsupportedError('Binance 原生批量开仓每笔只接受 PRICE SIZE，不能附带保护')
    if not 2 <= len(args.order) <= 5:
        raise UnsupportedError('单次原生批量开仓仅接受 2 至 5 笔，不自动拆分')
    return [ordinary(args, size, price) for price, size in args.order]


def targets(args: dm.WriteRequest) -> list[Row]:
    symbol = args.symbol
    if isinstance(args, dm.PlaceLadder):
        raise UnsupportedError('Binance 没有等价原生阶梯委托，未拆成普通订单')
    if isinstance(args, dm.AmendAlgoOrder):
        raise UnsupportedError('Binance 没有原地修改策略的接口，未撤销或重建')
    if isinstance(args, (dm.PlaceOrder, dm.PlaceBatchOrders)) and args.action in ('open', 'batch'):
        return entry(args)
    if isinstance(args, dm.PlaceOrder) and args.action == 'close':
        return [ordinary(args, args.quantity, args.price)]
    if isinstance(args, dm.PlaceAlgoOrder):
        return [protect(args)]
    if isinstance(args, dm.CancelAlgoOrder):
        return [
            {
                'instId': symbol,
                'algoId': identifier(args.algo_id),
                **({'trigger': True} if args.trigger else {}),
            }
        ]
    if isinstance(args, dm.CancelOrder):
        if not 1 <= len(args.order_ids) <= 10:
            raise UnsupportedError('一次只能原生撤销 1 至 10 笔普通委托，不拆分')
        if len(set(args.order_ids)) != len(args.order_ids):
            raise ValueError('不能重复指定订单')
        return [{'instId': symbol, 'ordId': identifier(key)} for key in args.order_ids]
    if isinstance(args, dm.AmendOrder):
        return [amendment(args)]
    raise UnsupportedError('未知 Binance 交易操作')


def identified(args: dm.WriteRequest) -> list[Row]:
    client = args.client_id if isinstance(args, dm.PlaceOrder) else None
    return identify(targets(args), client or uuid4().hex)


def preview(args: dm.WriteRequest, items: list[Row], terms: Row) -> Row:
    warning = CAUTION[args.action] + '受理不代表成交或变更生效，市价可能滑点。'
    if isinstance(args, dm.AmendOrder):
        warning += '修改会重置自成交保护。'
    if items[0].get('selfTradePreventionMode') in ('EXPIRE_MAKER', 'EXPIRE_BOTH'):
        warning += '自成交保护可能使同交易组已有挂单的未成交部分失效。'
    if 'priceMatch' in items[0]:
        warning += '交易所按接单时的盘口定价，预览档位价格仅供参考。'
    if not terms:
        warning += '离线未查产品、行情或账户。'
    elif isinstance(args, dm.AmendOrder):
        warning += '仅核验已给参数，提交前须核对原订单。'
    data: Row = {
        'venue': 'binance',
        'action': args.action,
        'instId': args.symbol,
        'sizeUnit': args.symbol.partition('_')[0][:-4],
        'status': 'preview',
        'environment': 'live' if args.submit else 'public' if terms else 'offline',
        'productChecked': bool(terms),
        'terms': terms,
        'count': len(items),
        'warning': warning,
    }
    if args.action in ('open', 'batch'):
        data['attachedProtection'] = ['none'] * len(items)
    if len(items) == 1:
        data['order'] = items[0]
    else:
        data['orders'] = items
    if 'sz' in items[0]:
        data['totalSz'] = format(sum(positive(i['sz']) for i in items), 'f')
    return data


def amendment(args: dm.AmendOrder) -> Row:
    change: Row = {'instId': args.symbol, 'ordId': identifier(args.order_id)}
    if args.price is None and args.quantity is None:
        raise ValueError('须指定新价格或新总量')
    if args.price is not None:
        change['newPx'] = native_number(args.price)
    if args.quantity is not None:
        change['newSz'] = native_number(args.quantity)
    return change
