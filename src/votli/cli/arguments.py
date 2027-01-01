"""Typer bindings generated from the same request fields used by every exchange."""

import sys
from functools import cache
from inspect import Parameter, Signature
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, Never

import typer
from typer.main import get_command

from votli import ALL_VENUES, PRODUCTS, REGISTRY, __version__
from votli import models as m
from votli.cex.runtime import UnsupportedError
from votli.cex.spot import models as s
from votli.exchange import InvalidRequestError


if TYPE_CHECKING:
    from votli.exchange import Exchange


COMMANDS = {
    'adjust_isolated_margin': '为指定方向逐仓仓位增加或减少保证金，只输入正数',
    'place_batch_algo_orders': '原生批量只减仓策略单，各单独立，不互撤',
    'amend_batch_orders': '原生批量改单，重复 --order ID PRICE TOTAL，保留原值用 -',
    'place_trailing_stop': '原生追踪止损，只用于平仓。回撤比例与价差二选一',
    'get_max_order_size': '查询交易所按当前账户状态估算的最大开仓量',
    'get_fee_rates': '按产品查询账户原生费率与返佣方向，不预估实际手续费',
    'get_open_interest': '查合约未平仓量，保留交易所原始统计口径和时间',
    'get_recent_trades': '市场公开成交，保留主动方和原生数量，默认 20 笔',
    'get_order_book': '原生订单簿快照，--limit 指定每侧档数，默认 5',
    'close_position': '按指定持仓方向原生市价全平，不指定数量',
    'cancel_all_orders': '按指定产品代码及订单类别原生全撤，可能包括保护单',
    'place_trigger_order': '预览独立的价格触发开仓或平仓，明确触发方向及成交方式',
    'get_position_mode': '查询当前持仓模式及原生作用范围',
    'set_position_mode': '预览切换持仓模式，显式指定影响范围',
    'get_margin_mode': '查询保证金模式与实际作用范围',
    'set_margin_mode': '设置原生保证金模式，账户范围须显式指定',
    'get_leverage': '查询合约的原生杠杆设置',
    'set_leverage': '设置杠杆，默认仅预览，核对保证金模式和影响方向',
    'get_funding_rate': '最新原生资金费率和下一结算时间',
    'get_funding_rate_history': '最近的资金费率结算记录，按时间升序',
    'get_candles': '原生 K 线，按 UTC 开始时间升序，查询周期和上限见 capabilities',
    'get_mark_price': '查询交易所原生标记价',
    'get_index_price': '查询交易所原生指数价',
    'skill': '管理 Votli 用户级 Agent Skill',
    'login': '选择交易所并更新明文配置，--venue 跳过选择',
    'logout': '选择并移除该所本地配置，--venue 跳过选择',
    'capabilities': '离线列出适配器能力、命令与限制，--venue 仅查指定交易所',
    'status': '查看所有交易所本地配置状态，--venue 仅查指定交易所，不联网',
    'get_instruments': '列出当前可识别的产品，可按 --base 精确筛选或用 --search 搜索代码',
    'get_instrument': '合约规格、原生单位与精度',
    'get_ticker': '公开行情',
    'get_permissions': '核验认证及交易所提供的权限信息',
    'get_balance': '查询结算资产余额',
    'get_positions': '当前持仓',
    'get_position_history': '历史仓位，自动分页',
    'get_bills': '账单，自动分页',
    'place_order': '限价或市价开平仓，未指定保护时无附带保护',
    'place_ladder': '本地计算等距档位，原生批量限价开仓',
    'place_batch_orders': '逐笔指定限价开仓',
    'cancel_order': '按订单号撤单',
    'amend_order': '改限价或总数量',
    'get_open_orders': '普通挂单和待触发策略委托',
    'get_open_algo_orders': '待触发策略委托',
    'get_algo_order': '按策略标识查详情',
    'place_algo_order': '为持仓创建固定数量止盈或止损',
    'amend_algo_order': '修改单个固定数量市价止盈或止损',
    'cancel_algo_order': '按策略标识撤销指定委托',
    'get_order': '订单详情',
    'get_algo_order_history': '按创建时间查询最近七天的策略委托，触发与实际成交须分别核对',
    'get_order_history': '普通委托历史，按创建时间查询最近七天，保留交易所状态和留存限制',
    'get_fill_history': '历史成交，自动分页',
    'get_fills': '最近成交',
}
HELP = {
    'time_in_force': '限价单有效期，默认 gtc，与 --post-only 互斥',
    'order_price_type': '选择 maxSizePriceTypes 中的原生报价类型，如 limit。上限不代表剩余可开量',
    'reduce_only': '要求只减仓，须显式选择平仓方向。双向模式的原生规则见 capabilities',
    'direction': 'add 追加，reduce 减少',
    'amount': '逐仓保证金变动的正数金额，单位为结算资产',
    'callback_pct': '回撤百分数，1 表示 1%',
    'callback_distance': '回撤价差，使用原生价格单位',
    'activation_price': '启动跟踪的价格',
    'full_position': '明确按整个仓位跟踪，数量随仓位变化',
    'protect_full_position': '确认随单保护覆盖整仓，包括已有持仓。仅支持市价单，默认按标记价触发市价平仓',
    'trigger_price': '条件单触发价，须与委托价格分开指定',
    'trigger_direction': 'up 上穿，down 下穿',
    'algo_type': '选择止盈、止损或原生双保护类型。与 --trigger、--trailing 互斥',
    'trailing': '使用追踪止损专用接口核对原生策略 ID',
    'self_trade_prevention': '自成交防护模式，须确认账户有批量委托资格',
    'price_match': '跟踪委托触发后的原生最优成交档位',
    'trigger': '选择独立触发单，查询和撤销时须匹配原策略类型',
    'post_only': '仅挂单，适用于整组限价单，可能被拒绝或自动取消',
    'submit': '通过预检后直接实盘提交，不再二次确认',
    'check': '仅核验公开规格和行情',
    'asset': '选择账户资产，如 BTC',
    'unit': '原生数量单位，详见 vt capabilities',
    'side': 'buy 买入，sell 卖出',
    'order_kind': '必选。按交易标的全撤普通单、策略单、独立触发单、止盈止损或所有类型，以 cancelAllKinds 为准',
    'order_type': 'limit 需指定 --price，market 不带价格',
    'position_mode': '订单要求的当前账户模式，默认 hedge。one-way 不会自动切换账户',
    'leverage': '目标杠杆倍数，使用正十进制数',
    'position_side': 'long 或 short，平仓指持仓方向',
    'margin_mode': 'cross 或 isolated',
    'tp_limit': '止盈触发后的限价，默认市价',
    'sl_limit': '止损触发后的限价，默认市价',
    'tp_pct': '止盈幅度百分数，1 至 10 档',
    'sl_pct': '止损幅度百分数',
    'tp_quantities': '分档数量，合计须等于总量',
    'order': '逐笔重复指定 PRICE QUANTITY',
    'order_ids': '普通订单编号列表',
    'quantity': '原生数量，改单为新总量',
    'start_time': '含起点的 UTC 毫秒时间戳，与 --end-time 一起提供',
    'end_time': '不含终点的 UTC 毫秒时间戳，与 --start-time 一起提供',
    'export_dir': '历史记录仅导出到私有目录',
}
MULTI = {'--bracket', '--tp-pct', '--tp-quantities', '--order', '--order-ids'}


def fail(message: str = '参数无效。') -> Never:
    raise InvalidRequestError(message)


def normalize(args: list[str]) -> list[str]:
    """Group multi-value options without interpreting token contents as options."""
    out = []
    seen = set()
    i = 0
    while i < len(args):
        value = args[i]
        i += 1
        flag, sep, attached = value.partition('=')
        if flag.startswith('--'):
            if flag in seen and flag != '--order':
                fail('选项重复，请只指定一次')
            seen.add(flag)
            if flag in {
                '--reduce-only',
                '--trigger',
                '--trailing',
                '--full-position',
                '--protect-full-position',
                '--post-only',
                '--cancel-on-pause',
                '--submit',
                '--check',
                '--ordinary-only',
                '--help',
            }:
                if sep:
                    fail()
            elif not sep and i < len(args) and args[i].startswith('--'):
                fail()
        if flag not in MULTI:
            out.append(value)
            continue
        parts = [attached] if sep else []
        while i < len(args) and not args[i].startswith(('--', '-h')):
            parts.append(args[i])
            i += 1
        if not parts or any(not v or any(c.isspace() for c in v) for v in parts):
            fail()
        out.append(flag + '=' + ' '.join(parts))
    return out


def amend_description(caps: m.Capabilities) -> str:
    label = COMMANDS['amend_order'] if caps.partial_amend else '须同时提供新价格和新总量'
    if caps.amend_unfilled_only:
        label += '，仅限尚未成交的挂单'
    if caps.amend_replaces_order:
        label += '，交易所将撤销原订单并异步重建'
    return label


def description(action: str, model: type[m.Request], caps: m.Capabilities) -> str:
    if not caps.supports(model):
        return '不支持此操作'
    if isinstance(caps, s.Capabilities):
        if action == 'amend_order' and caps.amend_replaces_order:
            return '交易所原生撤单换单，原单可能已撤而新单失败，需核对两单'
        return {
            'get_open_algo_orders': '查询指定类型的现货策略单',
            'get_algo_order': '核对单笔现货策略单',
            'cancel_algo_order': '撤销一笔现货策略单',
            'place_algo_order': '独立现货止盈止损，方向是实际买卖方向，仅用基础币数量',
            'place_order': '现货买卖，显式指定基础币或计价币数量',
            'get_balance': '查询现货账户资产',
            'get_instrument': '现货交易对规格',
            'get_instruments': '搜索现货交易对',
            'get_open_orders': '查询现货普通挂单',
            'get_ticker': '现货行情',
            'cancel_all_orders': '按指定现货交易对发送一次原生全撤请求',
            'amend_order': '仅支持降低独立限价单总数量，保留排队优先级'
            if caps.amend_reduction_only
            else '修改普通现货限价单，数量是含成交部分的新总量',
            'cancel_order': f'按订单号撤销普通现货单，最多 {caps.cancel_limit} 笔'
            if caps.cancel_limit is not None
            else '按订单号撤销普通现货单，未公布数量上限',
            'place_batch_orders': f'批量现货限价单，2 至 {caps.batch_limit} 笔',
            'amend_batch_orders': f'批量修改现货限价单，2 至 {caps.amend_batch_limit} 笔',
        }.get(action, COMMANDS[action])
    label = COMMANDS[action]
    if model is m.PlaceOrder and not caps.attached_protection:
        label = (
            '原生限价或市价开平仓，无附带保护' if caps.market_order else '原生限价委托，无附带保护'
        )
    elif (model is m.PlaceAlgoOrder and caps.oco) or (model is m.AmendAlgoOrder and caps.amend_oco):
        label += '，也支持 OCO'
    elif model is m.AmendOrder:
        label = amend_description(caps)
    elif model is m.GetMaxOrderSize and caps.max_size_scope == 'order_price_type':
        label = '按报价类型查询单笔开仓和平仓上限'
    elif model is m.PlaceBatchOrders:
        label += (
            '，至少 2 笔，交易所未公布上限'
            if caps.batch_limit is None
            else f'，2 至 {caps.batch_limit} 笔'
        )
        if caps.batch_account:
            label += f'，仅限 {caps.batch_account} 账户'
    elif model is m.CancelOrder:
        label += (
            f'，至多 {caps.cancel_limit} 笔'
            if caps.cancel_limit is not None
            else '，未公布数量上限'
        )
    return label


def visible(model: type[m.Request], name: str, caps: m.Capabilities) -> bool:
    if not caps.supports(model):
        return False
    flags: dict[tuple[type[m.Request], str], bool] = {
        (s.PlaceOrder, 'bracket'): isinstance(caps, s.Capabilities) and caps.buy_bracket,
        (s.AmendOrder, 'price'): not (
            isinstance(caps, s.Capabilities) and caps.amend_reduction_only
        ),
        (m.PlaceTriggerOrder, 'leverage'): caps.entry_leverage_required,
        (m.PlaceBatchOrders, 'leverage'): caps.entry_leverage_required,
        (m.PlaceTriggerOrder, 'validity_hours'): bool(caps.trigger_validity_hours),
        (m.GetAlgoOrder, 'algo_type'): bool(caps.algo_lookup_types),
        (m.CancelAlgoOrder, 'algo_type'): bool(caps.algo_lookup_types),
        (m.GetBalance, 'asset'): caps.balance_asset_required,
        (m.PlaceBatchOrders, 'self_trade_prevention'): bool(caps.batch_stp_modes),
        (m.GetOrder, 'client_id'): caps.order_client_lookup,
        (m.PlaceOrder, 'reduce_only'): caps.reduce_only,
        (m.PlaceOrder, 'protect_full_position'): caps.attached_full_position,
    }
    if (model, name) in flags:
        return flags[model, name]
    if model is m.PlaceTrailingStop:
        return {
            'full_position': caps.trailing_scope == 'position',
            'quantity': caps.trailing_scope == 'quantity',
            'unit': caps.trailing_scope == 'quantity',
            'callback_pct': 'pct' in caps.trailing_callbacks,
            'callback_distance': 'distance' in caps.trailing_callbacks,
            'trigger_type': len(caps.trailing_trigger_types) > 1
            or 'native' in caps.trailing_trigger_types,
            'price_match': bool(caps.trailing_price_matches),
        }.get(name, True)
    if model is m.GetMaxOrderSize:
        return (
            name in ('symbol', caps.max_size_scope)
            or (name == 'price' and caps.max_size_scope != 'order_price_type')
            or (name == 'leverage' and caps.max_size_scope in ('margin_mode', 'price_leverage'))
        )
    if name == 'trigger' and model in (m.GetOpenAlgoOrders, m.GetAlgoOrder):
        return caps.trigger_filter
    return protection_field(model, name, caps)


def protection_field(model: type[m.Request], name: str, caps: m.Capabilities) -> bool:
    if model is s.PlaceAlgoOrder and isinstance(caps, s.Capabilities):
        return {
            'bracket': bool(caps.bracket_sides),
            'tp_limit': 'limit' in caps.exit_order_types,
            'sl_limit': 'limit' in caps.exit_order_types,
        }.get(name, True)
    if name == 'trailing':
        return caps.trailing_filter
    if name in ('tp_limit', 'sl_limit'):
        return (
            caps.attached_limit_protection
            if model in (m.PlaceOrder, s.PlaceOrder)
            else model is m.PlaceAlgoOrder and caps.position_limit_protection
        )
    if model in (m.PlaceOrder, s.PlaceOrder):
        return {
            'leverage': caps.entry_leverage_required,
            'tp_type': bool(caps.attached_trigger_types),
            'sl_type': bool(caps.attached_trigger_types),
            'tp': caps.attached_protection,
            'sl': caps.attached_protection,
            'tp_pct': caps.dynamic_protection,
            'sl_pct': caps.dynamic_protection,
            'trigger_type': caps.dynamic_protection,
            'tp_quantities': caps.split_take_profit,
        }.get(name, True)
    return name != 'algo_client_id' or caps.algo_client_lookup


def leverage_sides(caps: m.Capabilities) -> tuple[str, ...]:
    if caps.leverage_write_modes == ('cross',) or caps.isolated_hedge_leverage == 'shared':
        return ('both',)
    return ('long', 'short', 'both')


def common_hint(model: type[m.Request], name: str, caps: m.Capabilities) -> str | None:
    hint = HELP.get(name)
    if name in ('tp_limit', 'sl_limit') and (
        (model in (m.PlaceOrder, s.PlaceOrder) and caps.attached_limit_required)
        or (model is m.PlaceAlgoOrder and caps.position_limit_required)
        or (
            isinstance(caps, s.Capabilities)
            and model is s.PlaceAlgoOrder
            and caps.exit_order_types == ('limit',)
        )
    ):
        hint = '指定相应触发价时必填，仅支持触发后限价'
    if name == 'base' and caps.catalog_base_required:
        hint = '必填，选择期权标的资产，例如 BTC'
    if name == 'unit' and not isinstance(caps, s.Capabilities):
        hint = (
            '指定数量时必填'
            if caps.explicit_unit or caps.native_unit.requires_explicit
            else '未指定时按原生合约张数计算'
        )
    if name == 'order_type' and model in (m.PlaceOrder, s.PlaceOrder) and not caps.market_order:
        hint = '仅限价委托，须指定 --price'
    if name == 'position_mode' and caps.position_modes == ('hedge',):
        hint = '仅支持 hedge，不会切换账户模式'
    if name == 'position_mode' and caps.position_modes == ('one-way',):
        hint = '须显式指定 one-way，不会切换账户模式'
    if name == 'margin_mode' and len(caps.order_margin_modes) == 1:
        hint = caps.order_margin_modes[0] + '，使用该产品原生保证金账户，不切换模式'
    if name == 'leverage' and model in (m.PlaceOrder, m.PlaceTriggerOrder, m.PlaceBatchOrders):
        hint = (
            '整批开仓使用相同的正整数杠杆'
            if model is m.PlaceBatchOrders
            else '开仓必填正整数杠杆，平仓省略'
        )
    return hint


def field_help(model: type[m.Request], name: str, caps: m.Capabilities) -> str | None:
    hint = common_hint(model, name, caps)
    hint = {
        (
            s.PlaceOrder,
            'bracket',
        ): 'LIMIT STOP，市价买入或允许吃单的 GTC 限价买入，止损触发后由交易所重新定价',
        (
            s.PlaceAlgoOrder,
            'bracket',
        ): 'LIMIT STOP STOP_LIMIT，限价单和触发限价单互撤'
        if isinstance(caps, s.Capabilities) and caps.bracket_stop_limit
        else 'LIMIT STOP，挂出限价单，止损触发后由交易所重新定价，方向见 bracketSides',
        (s.PlaceOrder, 'tp_type'): '现货止盈触发依据',
        (s.PlaceOrder, 'sl_type'): '现货止损触发依据',
        (s.GetAlgoOrder, 'algo_type'): '现货策略类型，须与原委托一致',
        (s.GetOpenAlgoOrders, 'algo_type'): '现货策略类型',
        (s.CancelAlgoOrder, 'algo_type'): '现货策略类型，须与原委托一致',
        (s.AmendOrder, 'quantity'): '新总量，含已成交部分',
        (s.AmendOrder, 'unit'): '修改数量须指定 base',
        (
            s.PlaceOrder,
            'unit',
        ): '现货数量单位，限价单用 base，市价单见 vt --product spot capabilities',
    }.get((model, name), hint)
    if name in ('tp_type', 'sl_type') and model is m.PlaceOrder and caps.shared_attached_trigger:
        return '止盈止损共用同一触发依据，双保护的两项须一致'
    if model is m.PlaceTrailingStop and name == 'trigger_type':
        hint = (
            '跟踪参考价。native 表示由交易所决定'
            if 'native' in caps.trailing_trigger_types
            else '跟踪参考价'
        )
    if model is m.PlaceTriggerOrder:
        hint = {
            'validity_hours': '触发委托有效小时数',
            'trigger_type': '触发参考价',
            'order_type': '触发后的委托方式',
            'position_mode': '条件平仓支持的持仓模式为 ' + ', '.join(caps.trigger_close_modes),
        }.get(name, hint)
    if model is m.SetPositionMode and name == 'position_mode':
        hint = '目标持仓模式，影响范围由 --scope 和交易所决定'
    if model is m.SetLeverage:
        hint = {
            'margin_mode': '选择已生效的保证金模式，不会自动切换',
            'position_mode': '按当前持仓模式核对设置范围',
            'position_side': '多空共用同一设置'
            if leverage_sides(caps) == ('both',)
            else '默认 both，逐仓双向设置的作用范围见 isolatedHedgeLeverage',
        }.get(name, hint)
    if name == 'order' and model is m.PlaceBatchAlgoOrders:
        suffix = ' [LIMIT]' if caps.position_limit_protection else ''
        hint = f'tp|sl TRIGGER QUANTITY{suffix}，2 至 {caps.algo_batch_limit} 笔'
    elif name == 'order' and model in (m.AmendBatchOrders, s.AmendBatchOrders):
        hint = f'ID PRICE TOTAL，最多 {caps.amend_batch_limit} 笔。' + (
            '保留原值用 -' if caps.partial_amend else '价格和总量均必填'
        )
    elif name == 'order' and caps.batch_protection:
        hint = HELP[name] + (
            '，可追加 TP SL [TP_LIMIT SL_LIMIT]，缺项用 -'
            if model is s.PlaceBatchOrders
            else '，可追加 TP SL'
        )
    return hint


def choices(model: type[m.Request], name: str, caps: m.Capabilities) -> tuple[object, ...]:
    """Limit help to native values. Keep parsing separate for structured errors."""
    if name == 'position_mode' and issubclass(model, m.PositionedWrite):
        return caps.position_modes
    if name == 'margin_mode' and issubclass(
        model, (m.Directional, m.ClosePosition, m.PlaceTrailingStop)
    ):
        return caps.order_margin_modes
    if name == 'order_type' and model in (m.PlaceOrder, s.PlaceOrder):
        return tuple(
            k
            for k, enabled in [('market', caps.market_order), ('limit', caps.limit_order)]
            if enabled
        )
    if name == 'time_in_force':
        return (
            caps.batch_time_in_force
            if model in (m.PlaceBatchOrders, s.PlaceBatchOrders)
            else caps.time_in_force
        )
    return specific_choices(model, name, caps)


def specific_choices(model: type[m.Request], name: str, caps: m.Capabilities) -> tuple[object, ...]:
    if name == 'algo_type':
        return caps.cash_algo_types if isinstance(caps, s.Capabilities) else caps.algo_lookup_types
    if name in ('tp_type', 'sl_type'):
        if isinstance(caps, s.Capabilities) and model is s.PlaceAlgoOrder:
            return caps.exit_trigger_types
        if model in (m.PlaceOrder, s.PlaceOrder):
            return caps.attached_trigger_types
        if issubclass(model, m.PlaceAlgoOrder):
            return caps.position_trigger_types
    if isinstance(caps, s.Capabilities) and name == 'unit' and model is s.PlaceOrder:
        return tuple(
            dict.fromkeys((*caps.limit_units, *caps.market_buy_units, *caps.market_sell_units))
        )
    return {
        (m.PlaceBatchAlgoOrders, 'trigger_type'): caps.position_trigger_types,
        (m.PlaceBatchOrders, 'self_trade_prevention'): caps.batch_stp_modes,
        (m.SetLeverage, 'margin_mode'): caps.leverage_write_modes,
        (m.SetLeverage, 'position_side'): leverage_sides(caps),
        (m.CancelAllOrders, 'order_kind'): caps.cancel_all_kinds,
        (m.PlaceTriggerOrder, 'order_type'): caps.trigger_order_types,
        (m.PlaceTriggerOrder, 'trigger_type'): caps.trigger_price_types,
        (m.PlaceTriggerOrder, 'validity_hours'): caps.trigger_validity_hours,
        (m.PlaceTrailingStop, 'price_match'): caps.trailing_price_matches,
        (m.PlaceTrailingStop, 'trigger_type'): caps.trailing_trigger_types,
    }.get((model, name), ())


def register(app: typer.Typer, action: str, model: type[m.Request], *, caps: m.Features) -> None:

    def parse(**values: object) -> m.Request:
        if isinstance(caps, m.Capabilities):
            for key in ('order_ids', 'tp_pct', 'tp_quantities', 'bracket'):
                raw = values.get(key)
                if isinstance(raw, str):
                    values[key] = tuple(raw.split(' '))
            if model in (
                s.PlaceBatchOrders,
                s.AmendBatchOrders,
                m.PlaceBatchOrders,
                m.PlaceBatchAlgoOrders,
                m.AmendBatchOrders,
            ):
                orders = values.get('order')
                if not isinstance(orders, list) or not orders:
                    fail()
                values['order'] = tuple(tuple(v.split(' ')) for v in orders)
        return model.model_validate(values)

    params = []
    for name, field in model.model_fields.items():
        if not isinstance(caps, m.Capabilities):
            binding = typer.Option(
                ... if field.is_required() else field.default,
                '--' + name.replace('_', '-'),
                help=field.description or (HELP.get(name) if name in ('check', 'submit') else None),
                hidden=not caps.visible(model, name),
            )
            params.append(
                Parameter(
                    name, Parameter.KEYWORD_ONLY, default=binding, annotation=field.annotation
                )
            )
            continue
        default = (
            ...
            if field.is_required()
            or (name == 'order_price_type' and caps.max_size_scope == name)
            or (name == 'self_trade_prevention' and caps.batch_stp_modes)
            or (
                model is m.PlaceBatchOrders
                and name == 'leverage'
                and caps.entry_leverage_required
                and caps.supports(model)
            )
            or (name == 'validity_hours' and caps.trigger_validity_hours and caps.supports(model))
            or (
                model is m.PlaceTrailingStop
                and (
                    (name == 'price_match' and caps.trailing_price_matches)
                    or (name == 'trigger_type' and caps.trailing_trigger_types == ('native',))
                )
            )
            else field.default
        )
        annotation: Any = field.annotation
        if name == 'unit' and model is not s.PlaceOrder:
            annotation = (
                Literal['base'] if caps.native_unit == m.QuantityUnit.BASE else Literal['contract']
            )
        elif model is m.PlaceOrder and name == 'trigger_type' and caps.dynamic_protection:
            annotation = Literal['last']
        elif name == 'order':
            annotation = list[str]
        elif '--' + name.replace('_', '-') in MULTI or annotation in (m.Amount, m.Amount | None):
            annotation = str
        hint = field_help(model, name, caps)
        allowed = choices(model, name, caps)
        # Still parse unsupported inputs so callers get a structured capability error.
        binding = typer.Option(
            default,
            '--' + name.replace('_', '-'),
            help=hint,
            hidden=not visible(model, name, caps),
            metavar='<' + '|'.join(map(str, allowed)) + '>' if allowed else None,
            show_default=not (allowed and default not in allowed),
        )
        params.append(
            Parameter(name, Parameter.KEYWORD_ONLY, default=binding, annotation=annotation)
        )
    # Expose only this operation's fields to Typer, never arbitrary **kwargs.
    vars(parse)['__signature__'] = Signature(params)
    if isinstance(caps, m.Capabilities):
        label = description(action, model, caps)
    elif caps.supports(model):
        label = model.__doc__ or COMMANDS.get(action)
    else:
        label = '不支持此操作'
    app.command(action.replace('_', '-'), help=label, hidden=not caps.supports(model))(parse)


@cache
def command(venue: str, product: str = 'usdt_perpetual') -> Any:
    adapter = PRODUCTS[product][venue]
    app = typer.Typer(
        add_completion=False,
        pretty_exceptions_enable=False,
        rich_markup_mode=None,
        help=f'vt [--venue {"|".join(ALL_VENUES)}] [--product {"|".join(PRODUCTS)}] 命令。默认 OKX 永续，交易默认预览。--skill-path 定位技能，--version 查看版本。',
        context_settings={'help_option_names': ['-h', '--help']},
    )
    for name, group in adapter.operations.items():
        commands = typer.Typer(add_completion=False, rich_markup_mode=None)
        for action, model in group.items():
            register(commands, action, model, caps=adapter.capabilities)
        app.add_typer(
            commands,
            name=name,
            help={'market': '行情和产品规格', 'account': '账户', 'trade': '委托和成交'}[name],
        )

    @app.command(help=COMMANDS['skill'], hidden=product != 'usdt_perpetual')
    def skill(operation: Literal['install', 'uninstall']) -> SimpleNamespace:
        if operation not in ('install', 'uninstall'):
            fail()
        return SimpleNamespace(action='skill', operation=operation)

    @app.command(help=COMMANDS['login'], hidden=product != 'usdt_perpetual')
    def login() -> SimpleNamespace:
        return SimpleNamespace(action='login')

    @app.command(help=COMMANDS['logout'], hidden=product != 'usdt_perpetual')
    def logout() -> SimpleNamespace:
        return SimpleNamespace(action='logout')

    @app.command(help=COMMANDS['capabilities'])
    def capabilities() -> SimpleNamespace:
        return SimpleNamespace(action='capabilities')

    @app.command(help=COMMANDS['status'], hidden=product != 'usdt_perpetual')
    def status() -> SimpleNamespace:
        return SimpleNamespace(action='status')

    return get_command(app)


def arguments(venue: Exchange, args: list[str]) -> SimpleNamespace | m.Request:
    if not args:
        fail()
    if len(args) >= 2 and REGISTRY.action(args[0], args[1]):
        op = args[1].replace('-', '_')
        if op not in venue.operations.get(args[0], {}):
            raise UnsupportedError('Unavailable for the selected product', capability=op)
    for flag in ('--version', '--skill-path'):
        if flag in args and args != [flag]:
            fail()
    if args == ['--version']:
        sys.stdout.write(f'Votli {__version__}\n')
        raise SystemExit(0)
    if args == ['--skill-path']:
        return SimpleNamespace(action='skill_path')
    try:
        prefix = 'vt' if venue.name == 'okx' else f'vt --venue {venue.name}'
        if venue.product != 'usdt_perpetual':
            prefix += f' --product {venue.product}'
        parsed = command(venue.name, venue.product).main(
            args=normalize(args),
            prog_name=prefix,
            standalone_mode=False,
        )
        if not isinstance(parsed, (m.Request, SimpleNamespace)):
            raise SystemExit(0)
    except typer.TyperException, ValueError:
        # Never print Click diagnostics containing the supplied values.
        fail()
    return parsed
