"""Typer bindings generated from the same request fields used by every exchange."""

from functools import cache
from inspect import Parameter, Signature
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal

import typer
from typer.main import get_command

from votli import ALL_VENUES
from votli.cli import details
from votli.cli.protocol import LOCAL_ACTIONS, fail
from votli.core import models as m
from votli.products.derivatives import models as dm
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.spot import models as s
from votli.products.strategies import PlaceIcebergOrder, PlaceTwapOrder
from votli.registry import PRODUCT_NAMES, adapter_for


if TYPE_CHECKING:
    from votli.core.capabilities import Features
    from votli.core.values import Row


type OrderOptions = DerivativeCapabilities | s.Capabilities


COMMANDS = {
    'adjust_isolated_margin': '为指定方向逐仓仓位增加或减少保证金，只输入正数',
    'place_batch_algo_orders': '原生批量只减仓策略单，各单独立，不互撤',
    'amend_batch_orders': '原生批量改单，重复 --order ID PRICE TOTAL，保留原值用 -',
    'place_trailing_stop': '原生追踪止损，只用于平仓。回撤比例与价差二选一',
    'get_max_order_size': '查询交易所按当前账户状态估算的最大开仓量',
    'get_fee_rates': '按产品查询账户原生费率与返佣方向，不预估实际手续费',
    'get_greeks': '按币种查询账户希腊值，省略 --asset 查全部',
    'get_option_summary': '查询单份期权的希腊值、波动率及远期价格',
    'get_long_short_ratio': '查询多空统计，样本和周期默认选各自列出的第一项',
    'get_position_tiers': '查询公开风险档位，核对范围、计量单位和保证金要求',
    'get_open_interest': '查合约未平仓量，保留交易所原始统计口径和时间',
    'get_recent_trades': '市场公开成交，保留主动方和原生数量，默认 20 笔',
    'watch_trades': '订阅公开成交，输出逐行 JSON，默认最多 1 条或 30 秒',
    'watch_orders': '跟踪普通订单。挂单快照不计入更新条数',
    'watch_fills': '跟踪个人成交，按合约和成交 ID 去重',
    'watch_algo_orders': '跟踪条件单、OCO 和触发单。策略触发后须另查生成订单',
    'watch_positions': '跟踪指定合约的持仓变化。未推送某个方向不能证明该方向持仓为零',
    'watch_balance': '跟踪指定资产或结算币种的余额变化，缺少明细时不推断为零',
    'watch_ticker': '订阅交易所原生行情，具体字段依频道而定，默认最多 1 条或 30 秒',
    'watch_mark_price': '订阅合约原生标记价格及交易所时间',
    'watch_index_price': '订阅合约对应的原生指数价格，输出指数编号和交易所时间',
    'watch_funding_rate': '订阅当前资金费率和该期结算时间',
    'watch_candles': '订阅原生实时 K 线，保留交易所收盘标记',
    'watch_open_interest': '订阅原生未平仓量，保留交易所报告的数量和单位',
    'watch_liquidations': '订阅交易所原生强平事件，推送不代表完整统计',
    'watch_order_book': '订阅连续盘口，--limit 指定每侧原生档数',
    'get_order_book': '原生订单簿快照，--limit 指定每侧档数，默认 5',
    'close_position': '按指定持仓方向原生市价全平，不指定数量',
    'cancel_all_orders': '按指定产品代码及订单类别原生全撤，可能包括保护单',
    'place_trigger_order': '预览独立的价格触发开仓或平仓，明确触发方向及成交方式',
    'get_position_mode': '查询当前持仓模式及原生作用范围',
    'set_position_mode': '预览切换持仓模式，显式指定影响范围',
    'get_leverage_brackets': '查询指定合约的账户杠杆阶梯，保留金额或基础资产单位',
    'get_margin_mode': '查询保证金模式与实际作用范围',
    'set_margin_mode': '设置原生保证金模式，账户范围须显式指定',
    'get_leverage': '查询合约的原生杠杆设置',
    'set_leverage': '设置杠杆，默认仅预览，核对保证金模式和影响方向',
    'get_funding_rate': '最新原生资金费率和下一结算时间',
    'get_funding_rate_history': '最近的资金费率结算记录，按时间升序',
    'get_candles': '原生 K 线，按 UTC 开始时间升序',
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
    'cancel_strategy': '停止单个执行策略，已成交部分不受影响',
    'place_iceberg_order': '交易所原生固定价冰山单，可成交为挂单方或吃单方',
    'place_twap_order': '提交交易所原生时间加权策略，按秒设置执行时长',
    'get_strategies': '按品种和类型查找执行策略编号，候选结果须逐笔核对',
    'get_strategy': '按执行策略编号核对原生状态和关联子单',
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
    'duration': '执行秒数，范围见 twap.seconds',
    'strategy_id': '交易所执行策略编号',
    'strategy_client_id': '客户执行策略编号，与 --strategy-id 二选一',
    'child_order_id': '核对指定子单的成交和手续费',
    'history_page': '历史策略搜索页，从 1 开始',
    'cursor': '使用上次返回的下一页游标',
    'self_trade_prevention': '自成交防护模式，按当前委托类型和有效期核对',
    'price_match': '跟踪委托触发后的原生最优成交档位',
    'trigger': '选择独立触发单，查询和撤销时须匹配原策略类型',
    'post_only': '仅挂单，适用于整组限价单，可能被拒绝或自动取消',
    'submit': '通过预检后直接实盘提交，不再二次确认',
    'wait': '与 --submit 同用。提交前确认订阅，提交后逐笔核对，超时不会撤单或重发',
    'timeout': '等待回报秒数，默认 30，范围 1 至 300。后续只读补查另计',
    'check': '仅核验公开规格和行情',
    'precheck': '明确请求交易所签名预检，不提交委托。与 --check 和 --submit 互斥',
    'asset': '选择账户资产，如 BTC',
    'unit': '原生数量单位',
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
    'client_id': '客户端订单编号，沿用交易所原生格式',
    'from_ts': '起始时间，Unix 秒',
    'to_ts': '结束时间，Unix 秒',
    'bill_type': '原生账单变动类型，省略时不筛选',
    'offset': '从零开始的记录偏移量，翻页时保持时间和类型不变',
    'start_time': '含起点的 UTC 毫秒时间戳，与 --end-time 一起提供',
    'end_time': '不含终点的 UTC 毫秒时间戳，与 --start-time 一起提供',
    'export_dir': '历史记录仅导出到私有目录',
    'max_events': '最多接收的有效更新数，缺口事件不计入',
    'follow': '持续订阅，与 --duration 和 --max-events 互斥',
}
MULTI = {'--bracket', '--tp-pct', '--tp-quantities', '--order', '--order-ids', '--client-ids'}


def normalize(args: list[str], *, repeat_symbol: bool = False) -> list[str]:
    """Group multi-value options without interpreting token contents as options."""
    out = []
    seen = set()
    i = 0
    while i < len(args):
        value = args[i]
        i += 1
        flag, sep, attached = value.partition('=')
        if flag.startswith('--'):
            if (
                flag in seen
                and flag not in ('--order', '--statuses')
                and not (repeat_symbol and flag == '--symbol')
            ):
                fail('选项重复，请只指定一次')
            seen.add(flag)
            if flag in {
                '--reduce-only',
                '--follow',
                '--wait',
                '--trigger',
                '--trailing',
                '--full-position',
                '--protect-full-position',
                '--price-protect',
                '--post-only',
                '--cancel-on-pause',
                '--submit',
                '--check',
                '--precheck',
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


def amend_description(caps: DerivativeCapabilities) -> str:
    label = COMMANDS['amend_order'] if caps.partial_amend else '须同时提供新价格和新总量'
    if caps.amend_unfilled_only:
        label += '，仅限尚未成交的挂单'
    if caps.amend_replaces_order:
        label += '，交易所将撤销原订单并异步重建'
    return label


def command_help(action: str, model: type[m.Request], caps: Features, fields: Row) -> str:
    if not caps.supports(model):
        return '不支持此操作'
    label = (
        description(action, model, caps)
        if isinstance(caps, (DerivativeCapabilities, s.Capabilities))
        else model.__doc__ or COMMANDS.get(action)
    )
    sections = (label, details.batch_help(action, fields), details.transport_help(caps, model))
    return '\n\n'.join(filter(None, sections))


def description(action: str, model: type[m.Request], caps: OrderOptions) -> str:
    if isinstance(caps, s.Capabilities):
        if action == 'amend_order' and caps.amend_replaces_order:
            return '交易所原生撤单换单，原单可能已撤而新单失败，需核对两单'
        return {
            'get_open_algo_orders': '查询指定类型的现货策略单',
            'get_algo_order': '核对单笔现货策略单',
            'get_algo_order_history': '按组编号或最近状态变更时间查询现货订单组，时间范围最长 24 小时',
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
            'cancel_order': '按订单号撤销普通现货单',
            'place_batch_orders': '批量现货限价单',
            'amend_batch_orders': '批量修改现货限价单',
        }.get(action, COMMANDS[action])
    if action == 'get_bills' and 'offset' in model.model_fields:
        return '查询整户期权账单，按偏移量翻页，时间使用 Unix 秒'
    label = COMMANDS[action]
    if model is dm.PlaceOrder and not caps.attached_protection:
        label = (
            '原生限价或市价开平仓，无附带保护' if caps.market_order else '原生限价委托，无附带保护'
        )
    elif (model is dm.PlaceAlgoOrder and caps.oco) or (
        model is dm.AmendAlgoOrder and caps.amend_oco
    ):
        label += '，也支持 OCO'
    elif model is dm.AmendOrder:
        label = amend_description(caps)
    elif model is dm.GetMaxOrderSize and caps.max_size_scope == 'order_price_type':
        label = '按报价类型查询单笔开仓和平仓上限'
    elif model is dm.PlaceBatchOrders and caps.batch_account:
        label += f'，仅限 {caps.batch_account} 账户'
    return label


def common_hint(model: type[m.Request], name: str, caps: OrderOptions) -> str | None:
    hint = HELP.get(name)
    if name == 'client_id' and issubclass(model, m.ClientReference):
        return '自定义主单编号，须使用新的唯一值，省略时自动生成'
    if name in ('tp_limit', 'sl_limit') and (
        (model in (dm.PlaceOrder, s.PlaceOrder) and caps.attached_limit_required)
        or (
            isinstance(caps, DerivativeCapabilities)
            and model is dm.PlaceAlgoOrder
            and caps.position_limit_required
        )
        or (
            isinstance(caps, s.Capabilities)
            and model is s.PlaceAlgoOrder
            and caps.exit_order_types == ('limit',)
        )
    ):
        hint = '指定相应触发价时必填，仅支持触发后限价'
    if isinstance(caps, s.Capabilities):
        return hint
    if model is dm.PlaceOrder and name == 'order_type' and caps.limit_price_matches:
        return 'limit 需指定 --price 或 --price-match，market 不带价格'
    if name == 'base' and caps.catalog_base_required:
        hint = '必填，选择期权标的资产，例如 BTC'
    if name == 'unit':
        hint = (
            '指定数量时必填'
            if caps.explicit_unit or caps.native_unit.requires_explicit
            else '未指定时按原生合约张数计算'
        )
    if name == 'order_type' and model in (dm.PlaceOrder, s.PlaceOrder) and not caps.market_order:
        hint = '仅限价委托，须指定 --price'
    if name == 'position_mode' and caps.position_modes == ('hedge',):
        hint = '仅支持 hedge，不会切换账户模式'
    if name == 'position_mode' and caps.position_modes == ('one-way',):
        hint = '须显式指定 one-way，不会切换账户模式'
    if name == 'margin_mode' and model is dm.PlaceOrder and caps.precheck_margin_modes:
        hint = (
            '委托可用 '
            + ', '.join(caps.order_margin_modes)
            + '。--precheck 可用 '
            + ', '.join(caps.precheck_margin_modes)
        )
    elif name == 'margin_mode' and len(caps.order_margin_modes) == 1:
        hint = caps.order_margin_modes[0] + '，使用该产品原生保证金账户，不切换模式'
    if name == 'leverage' and model in (dm.PlaceOrder, dm.PlaceTriggerOrder, dm.PlaceBatchOrders):
        hint = (
            '整批开仓使用相同的正整数杠杆'
            if model is dm.PlaceBatchOrders
            else '开仓必填正整数杠杆，平仓省略'
        )
    return hint


def field_help(model: type[m.Request], name: str, caps: OrderOptions) -> str | None:
    hint = common_hint(model, name, caps)
    if issubclass(model, m.Watch) and name == 'duration':
        hint = '最多等待秒数，1 至 86400'
    if model is PlaceIcebergOrder:
        hint = {
            'price': '所有子单使用的固定限价',
            'order_count': f'拆分笔数，上限 {caps.iceberg_max_children}，与 --sub-size 互斥',
            'sub_size': '每笔显示数量，与 --order-count 互斥',
            'unit': '数量与子单均为基础币',
            'position_mode': '当前持仓模式，不切换账户',
        }.get(name, hint)
    if model is PlaceTwapOrder:
        return {
            'position_mode': '当前持仓模式，不切换账户',
            'interval': '子单间隔秒数，默认 30，须整除执行时长',
            'strategy_client_id': '唯一客户策略编号，省略时自动生成',
            'order_type': '子单类型，仅限价策略指定 --price',
            'unit': '策略总量使用基础币',
        }.get(name, hint)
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
        (dm.PlaceOrder, 'price_match'): '按对手方或同侧盘口定价，与 --price 互斥',
        (s.PlaceOrder, 'tp_type'): '现货止盈触发依据',
        (s.PlaceOrder, 'sl_type'): '现货止损触发依据',
        (s.GetAlgoOrderHistory, 'from_id'): '起始订单组编号，不能同时使用时间范围',
        (s.GetAlgoOrder, 'algo_type'): '现货策略类型，须与原委托一致',
        (s.GetOpenAlgoOrders, 'algo_type'): '现货策略类型',
        (s.CancelAlgoOrder, 'algo_type'): '现货策略类型，须与原委托一致',
        (s.AmendOrder, 'quantity'): '新总量，含已成交部分',
        (s.AmendOrder, 'unit'): '修改数量须指定 base',
    }.get((model, name), hint)
    if name == 'order' and model in (dm.AmendBatchOrders, s.AmendBatchOrders):
        return 'ID PRICE TOTAL。' + ('保留原值用 -' if caps.partial_amend else '价格和总量均必填')
    if (
        name == 'order'
        and model in (dm.PlaceBatchOrders, s.PlaceBatchOrders)
        and caps.batch_protection
    ):
        return HELP[name] + (
            '，可追加 TP SL [TP_LIMIT SL_LIMIT]，缺项用 -'
            if model is s.PlaceBatchOrders
            else '，可追加 TP SL'
        )
    if isinstance(caps, s.Capabilities):
        return hint
    if name in ('tp_type', 'sl_type') and model is dm.PlaceOrder and caps.shared_attached_trigger:
        return '止盈止损共用同一触发依据，双保护的两项须一致'
    if model is dm.PlaceTrailingStop and name == 'trigger_type':
        hint = (
            '跟踪参考价。native 表示由交易所决定'
            if 'native' in caps.trailing_trigger_types
            else '跟踪参考价'
        )
    if model is dm.PlaceTriggerOrder:
        hint = {
            'validity_hours': '触发委托有效小时数',
            'trigger_type': '触发参考价',
            'order_type': '触发后的委托方式',
            'position_mode': '条件平仓支持的持仓模式为 ' + ', '.join(caps.trigger_close_modes),
        }.get(name, hint)
    if model is dm.SetPositionMode and name == 'position_mode':
        hint = '目标持仓模式，影响范围由 --scope 和交易所决定'
    if model is dm.SetLeverage:
        hint = {
            'margin_mode': '选择已生效的保证金模式，不会自动切换',
            'position_mode': '按当前持仓模式核对设置范围',
            'position_side': '多空共用同一设置'
            if caps.leverage_sides() == ('both',)
            else '默认 both，逐仓双向设置的作用范围见 isolatedHedgeLeverage',
        }.get(name, hint)
    if name == 'order' and model is dm.PlaceBatchAlgoOrders:
        suffix = ' [LIMIT]' if caps.position_limit_protection else ''
        hint = f'tp|sl TRIGGER QUANTITY{suffix}'
    return hint


def parse_options(model: type[m.Request], caps: Features, values: dict[str, object]) -> m.Request:
    if caps.symbol_list(model):
        symbols = values['symbol']
        if not isinstance(symbols, list) or not symbols:
            fail()
        values['symbol'] = symbols[0] if len(symbols) == 1 else tuple(symbols)
    for key in ('order_ids', 'client_ids'):
        ids = values.get(key)
        if isinstance(ids, str):
            values[key] = tuple(ids.split(' '))
    if isinstance(caps, (DerivativeCapabilities, s.Capabilities)):
        for key in ('tp_pct', 'tp_quantities', 'bracket'):
            raw = values.get(key)
            if isinstance(raw, str):
                values[key] = tuple(raw.split(' '))
    if 'order' in model.model_fields:
        orders = values.get('order')
        if not isinstance(orders, list) or not orders:
            fail()
        values['order'] = tuple(tuple(v.split(' ')) for v in orders)
    return model.model_validate(values)


def register(
    app: typer.Typer,
    action: str,
    model: type[m.Request],
    *,
    caps: Features,
    fields: Row | None = None,
) -> None:
    if fields is None:
        fields = caps.describe()
    multiple = caps.symbol_list(model)

    def parse(**values: object) -> m.Request:
        return parse_options(model, caps, values)

    params = []
    for name, field in model.model_fields.items():
        if multiple and name == 'symbol':
            hint = '原生订阅标的'
            if (limit := caps.max_symbols(model)) > 1:
                hint += f'，可重复 --symbol，最多 {limit} 个'
            params.append(
                Parameter(
                    name,
                    Parameter.KEYWORD_ONLY,
                    default=typer.Option(
                        ..., '--symbol', help=hint, hidden=not caps.visible(model, name)
                    ),
                    annotation=list[str],
                )
            )
            continue
        required = field.is_required() or (
            isinstance(caps, (DerivativeCapabilities, s.Capabilities))
            and caps.required(model, name)
        )
        default = ... if required else field.default
        if model is m.WatchOrderBook and name == 'limit':
            default = caps.watch_depth
        annotation: Any = (
            str | None if model is m.WatchLiquidations and name == 'symbol' else field.annotation
        )
        detail = details.option_help(action, model, name, caps, fields)
        if not isinstance(caps, (DerivativeCapabilities, s.Capabilities)):
            binding = typer.Option(
                default,
                '--' + name.replace('_', '-'),
                help=detail
                or field.description
                or (HELP.get(name) if name in ('check', 'submit') else None),
                hidden=not caps.visible(model, name),
            )
            params.append(
                Parameter(
                    name,
                    Parameter.KEYWORD_ONLY,
                    default=binding,
                    annotation={'order_ids': str, 'client_ids': str, 'order': list[str]}.get(
                        name, annotation
                    ),
                )
            )
            continue
        if name == 'unit' and isinstance(caps, DerivativeCapabilities):
            annotation = (
                Literal['base'] if caps.native_unit == m.QuantityUnit.BASE else Literal['contract']
            )
        elif (
            isinstance(caps, DerivativeCapabilities)
            and model is dm.PlaceOrder
            and name == 'trigger_type'
            and caps.dynamic_protection
        ):
            annotation = Literal['last']
        elif name == 'order':
            annotation = list[str]
        elif '--' + name.replace('_', '-') in MULTI or annotation in (m.Amount, m.Amount | None):
            annotation = str
        hint = detail or field_help(model, name, caps)
        allowed = caps.choices(model, name)
        # Still parse unsupported inputs so callers get a structured capability error.
        binding = typer.Option(
            default,
            '--' + name.replace('_', '-'),
            help=hint,
            hidden=not caps.visible(model, name),
            metavar='<' + '|'.join(map(str, allowed)) + '>' if allowed else None,
            show_default=not (allowed and default not in allowed),
        )
        params.append(
            Parameter(name, Parameter.KEYWORD_ONLY, default=binding, annotation=annotation)
        )
    # Expose only this operation's fields to Typer, never arbitrary **kwargs.
    vars(parse)['__signature__'] = Signature(params)
    label = command_help(action, model, caps, fields)
    app.command(action.replace('_', '-'), help=label, hidden=not caps.supports(model))(parse)


@cache
def command(venue: str | None, product: str = 'usdt_perpetual') -> Any:
    app = typer.Typer(
        add_completion=False,
        pretty_exceptions_enable=False,
        rich_markup_mode=None,
        help=f'vt [--venue {"|".join(ALL_VENUES)}] [--product {"|".join(PRODUCT_NAMES)}] [--transport auto|rest|ws] 命令。默认 OKX 永续，交易默认预览。--skill-path 定位技能，--version 查看版本。',
        context_settings={'help_option_names': ['-h', '--help']},
    )
    if venue is not None:
        adapter = adapter_for(venue, product)
        fields = adapter.capabilities.describe()
        for name, group in adapter.operations.items():
            commands = typer.Typer(add_completion=False, rich_markup_mode=None)
            for action, model in group.items():
                register(commands, action, model, caps=adapter.capabilities, fields=fields)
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

    @app.command(
        help='复用连接。session-status 查看连接和数据时效，--follow 持续订阅，unwatch ID 结束单个订阅，exit 退出会话'
    )
    def session(
        jsonl: bool = typer.Option(
            False,
            '--jsonl',
            help='每行输入含 id 和 argv 的 JSON 对象，独立公开查询可用数组显式并发',
        ),
    ) -> SimpleNamespace:
        return SimpleNamespace(action='session', jsonl=jsonl)

    @app.command(help=COMMANDS['capabilities'])
    def capabilities(
        module: Literal['market', 'account', 'trade'] | None = typer.Argument(
            None, help='按模块筛选，仅返回匹配的命令元数据。省略筛选条件可查完整功能与限制'
        ),
        operation: str | None = typer.Argument(
            None,
            help='例如 vt capabilities trade place-order。当前产品无匹配时 commands 为空',
        ),
    ) -> SimpleNamespace:
        return SimpleNamespace(action='capabilities', module=module, operation=operation)

    @app.command(help=COMMANDS['status'], hidden=product != 'usdt_perpetual')
    def status() -> SimpleNamespace:
        return SimpleNamespace(action='status')

    return get_command(app)


def arguments(venue: str, product: str, args: list[str]) -> SimpleNamespace | m.Request:
    if not args or '--version' in args or '--skill-path' in args:
        fail()
    try:
        prefix = 'vt' if venue == 'okx' else f'vt --venue {venue}'
        if product != 'usdt_perpetual':
            prefix += f' --product {product}'
        parser = command(None if args[0] in LOCAL_ACTIONS else venue, product)
        repeat_symbol = False
        if len(args) > 1 and args[0] == 'market':
            adapter = adapter_for(venue, product)
            model = adapter.operations.get('market', {}).get(args[1].replace('-', '_'))
            repeat_symbol = model is not None and adapter.capabilities.symbol_list(model)
        parsed = parser.main(
            args=normalize(args, repeat_symbol=repeat_symbol),
            prog_name=prefix,
            standalone_mode=False,
        )
        if not isinstance(parsed, (m.Request, SimpleNamespace)):
            raise SystemExit(0)
    except typer.TyperException, ValueError:
        # Never print Click diagnostics containing the supplied values.
        fail()
    return parsed
