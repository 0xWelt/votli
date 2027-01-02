"""Per-command transport metadata and help, without loading the venue catalog."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.capabilities import OrderFeatures
from votli.core.routing import SOURCES


if TYPE_CHECKING:
    from votli.core.capabilities import Features
    from votli.core.values import Row


def transport_fields(caps: Features, model: type[m.Request]) -> Row:
    """Describe a supported operation using the same routes as automatic selection."""
    fields: Row = {}
    if issubclass(model, m.WaitForOrders) and caps.visible(model, 'wait'):
        fields['wait'] = {'submit': 'rest', 'updates': 'ws', 'timeoutSeconds': 30}
    if issubclass(model, m.Watch):
        fields['stream'] = True
        if caps.symbol_list(model):
            fields['maxSymbols'] = caps.max_symbols(model)
        if model is m.WatchLiquidations:
            fields['nativeScope'] = caps.liquidation_scope
        if model is m.WatchCandles:
            fields['intervals'] = list(caps.stream_intervals)
        fields['transports'] = ['ws']
    elif model in SOURCES and (age := caps.max_age_ms(SOURCES[model])):
        fields['transports'] = ['rest', 'ws']
        fields['maxAgeMs'] = age
    if model in (m.GetOrderBook, m.WatchOrderBook) and caps.stream_depths:
        fields['wsDepths'] = list(
            caps.stream_depths if model is m.WatchOrderBook else caps.snapshot_depths
        )
        if model is m.WatchOrderBook:
            fields['defaultDepth'] = caps.watch_depth
    return fields


def choices(values: object) -> str:
    if isinstance(values, list):
        return '|'.join(map(str, values))
    return str(values) if values else ''


def transport_help(caps: Features, model: type[m.Request]) -> str:
    info = transport_fields(caps, model)
    if 'wait' in info:
        return '模块前可选 --transport auto|rest。REST 提交，--wait 仅限 auto，使用 WS 核对回报。'
    if info.get('stream'):
        return '模块前可选 --transport auto|ws。仅支持 WS 订阅。'
    if age := info.get('maxAgeMs'):
        depths = choices(info.get('wsDepths'))
        limit = f'，仅限 {depths} 档' if depths else ''
        return (
            f'模块前可选 --transport auto|rest|ws。auto 可复用 {age} ms 内的同步 WS 数据{limit}。'
        )
    return '模块前可选 --transport auto|rest。'


BATCH_LIMITS = {
    'place_batch_orders': 'batch_limit',
    'place_ladder': 'batch_limit',
    'amend_batch_orders': 'amend_batch_limit',
    'place_batch_algo_orders': 'algo_batch_limit',
    'cancel_order': 'cancel_limit',
    'cancel_all_orders': 'cancel_all_limit',
}
READ_LIMITS = {
    'get_recent_trades': 'recent_trades_limit',
    'get_candles': 'candle_limit',
    'get_funding_rate_history': 'funding_history_limit',
    'get_long_short_ratio': 'long_short_limit',
}


def batch_help(action: str, fields: Row) -> str:
    key = BATCH_LIMITS.get(action)
    if not key or key not in fields or fields[key] == 0:
        return ''
    limit = fields[key]
    if action == 'cancel_all_orders':
        return f'单次最多 {limit} 笔。' if limit else ''
    if action == 'cancel_order' and limit == 1:
        return '仅支持单笔撤单。'
    minimum = 1 if action == 'cancel_order' else 2
    if limit is None:
        bound = '上限由账户决定' if fields.get('batch_limit_by_account') else '上限未公布'
        return f'至少 {minimum} 笔，{bound}。'
    return f'每批 {minimum} 至 {limit} 笔。'


def unit_help(fields: Row) -> str:
    """Use only the unit combinations declared for the selected product."""
    native = fields.get('native_unit')
    buy = fields.get('market_buy_units', fields.get('market_buy_unit'))
    sell = fields.get('market_sell_units', fields.get('market_sell_unit'))
    if not buy and not sell:
        return ''
    limit = choices(fields.get('limit_units', native))
    buy_units, sell_units = choices(buy or native), choices(sell or native)
    if limit == buy_units == sell_units:
        return f'仅支持 {limit}'
    return f'限价单 {limit}，市价买入 {buy_units}，市价卖出 {sell_units}'


def option_help(
    action: str, model: type[m.Request], field: str, caps: Features, fields: Row
) -> str:
    if (
        field == 'unit'
        and action in ('place_order', 'place_batch_orders')
        and 'order_type' in model.model_fields
    ):
        return unit_help(fields)
    # OrderFeatures already exposes stream options as typed choices.
    if not isinstance(caps, OrderFeatures):
        if model is m.WatchOrderBook and field == 'limit' and caps.stream_depths:
            return 'WS 每侧可选 ' + '|'.join(map(str, caps.stream_depths)) + ' 档'
        if model is m.WatchCandles and field == 'interval':
            return '|'.join(caps.stream_intervals)
    if field == 'interval' and action == 'get_candles':
        return choices(fields.get('candle_intervals'))
    return limit_help(action, fields) if field == 'limit' else ''


def limit_help(action: str, fields: Row) -> str:
    if action == 'get_order_book':
        if levels := choices(fields.get('book_depths')):
            return f'REST 每侧可选 {levels} 档'
        if maximum := fields.get('book_limit'):
            return f'REST 每侧最多 {maximum} 档'
    if (key := READ_LIMITS.get(action)) and (limit := fields.get(key)):
        return f'最多 {limit} 条'
    return ''
