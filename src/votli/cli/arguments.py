"""Typer bindings generated from the same request fields used by CEX."""

import sys
from functools import cache
from inspect import Parameter, Signature
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, Never

import typer
from typer.main import get_command

from votli import __version__
from votli import models as m
from votli.cex.base import OPERATIONS, InvalidRequestError


if TYPE_CHECKING:
    from votli.cex.base import CEX


COMMANDS = {
    'skill': '管理 Votli 用户级 Agent Skill',
    'configure': '仅新建所选交易所的用户级明文配置',
    'login': '选择交易所并更新明文配置，--venue 跳过选择',
    'logout': '选择并移除该所本地配置，--venue 跳过选择',
    'capabilities': '离线列出适配器能力、命令与限制，--venue 仅查指定交易所',
    'status': '查看所有交易所本地配置状态，--venue 仅查指定交易所，不联网',
    'get_instrument': '合约规格、原生单位与精度',
    'get_ticker': '公开行情',
    'get_permissions': '核验认证、权限与持仓模式',
    'get_balance': 'USDT 余额',
    'get_positions': '当前持仓',
    'get_position_history': '历史仓位，自动分页',
    'get_bills': '账单，自动分页',
    'place_order': '限价或市价开平仓，未指定保护时无附带保护',
    'place_ladder': '等距限价开仓',
    'place_batch_orders': '逐笔指定限价开仓',
    'cancel_order': '按订单号撤单',
    'amend_order': '改限价或总数量',
    'get_open_orders': '普通挂单和待触发策略委托',
    'get_open_algo_orders': '待触发策略委托',
    'get_algo_order': '按策略标识查详情',
    'place_algo_order': '为持仓创建固定数量止盈、止损或 OCO',
    'amend_algo_order': '修改固定数量市价止盈止损或 OCO，须完整指定同类型参数',
    'cancel_algo_order': '按 algoId 撤销指定平仓止盈止损或 OCO',
    'get_order': '订单详情',
    'get_fill_history': '历史成交，自动分页',
    'get_fills': '最近成交',
}
BINANCE = {
    'get_position_history': '不支持原生历史仓位',
    'get_bills': '近 89 天所选合约的收入流水',
    'place_order': '原生限价或市价开平仓，无附带保护',
    'place_ladder': '不支持原生阶梯',
    'place_batch_orders': '原生批量限价开仓，2 至 5 笔，无附带保护',
    'cancel_order': '按订单号撤单，至多 10 笔',
    'amend_order': '修改普通限价开仓单的价格或总量',
    'place_algo_order': '单个原生市价止盈或止损，不支持 OCO',
    'amend_algo_order': '不支持原地修改策略',
    'cancel_algo_order': '按策略号撤销单个条件平仓单',
}

HELP = {
    'submit': '通过预检后直接实盘提交，不再二次确认',
    'check': '仅核验公开规格和行情',
    'unit': 'OKX 默认 contract；Binance 数量必须指定 base',
    'no_protection': '明确同意 Binance 无附带保护',
    'side': 'buy 买入，sell 卖出',
    'order_type': 'limit 需指定 --price，market 不带价格',
    'position_side': 'long 或 short，平仓指持仓方向',
    'margin_mode': 'cross 或 isolated',
    'tp_pct': '止盈幅度百分数，1 至 10 档',
    'sl_pct': '止损幅度百分数',
    'tp_quantities': '分档数量，合计须等于总量',
    'order': '逐笔重复指定 PRICE QUANTITY，OKX 可追加 TP SL',
    'order_ids': '普通订单编号列表',
    'quantity': '原生数量，改单为新总量',
    'export_dir': '历史记录仅导出到私有目录',
}
MULTI = {'--tp-pct', '--tp-quantities', '--order', '--order-ids'}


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
                '--submit',
                '--check',
                '--no-protection',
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


def register(app: typer.Typer, action: str, model: type[m.Request], *, binance: bool) -> None:
    def parse(**values: object) -> m.Request:
        for key in ('order_ids', 'tp_pct', 'tp_quantities'):
            raw = values.get(key)
            if isinstance(raw, str):
                values[key] = tuple(raw.split(' '))
        if model is m.PlaceBatchOrders:
            orders = values.get('order')
            if not isinstance(orders, list) or not orders:
                fail()
            values['order'] = tuple(tuple(v.split(' ')) for v in orders)
        return model.model_validate(values)

    params = []
    for name, field in model.model_fields.items():
        if name == 'no_protection' and not binance:
            continue
        default = ... if field.is_required() else field.default
        annotation: Any = field.annotation
        if name == 'unit':
            annotation = Literal['base'] if binance else Literal['contract']
        elif name == 'trigger_type' and not binance:
            annotation = Literal['last']
        elif name == 'order':
            annotation = list[str]
        elif '--' + name.replace('_', '-') in MULTI or annotation in (m.Amount, m.Amount | None):
            annotation = str
        binding = typer.Option(default, '--' + name.replace('_', '-'), help=HELP.get(name))
        params.append(
            Parameter(name, Parameter.KEYWORD_ONLY, default=binding, annotation=annotation)
        )
    # Expose only this operation's fields to Typer, never arbitrary **kwargs.
    vars(parse)['__signature__'] = Signature(params)
    label = BINANCE.get(action, COMMANDS[action]) if binance else COMMANDS[action]
    app.command(action.replace('_', '-'), help=label)(parse)


@cache
def command(binance: bool) -> Any:
    app = typer.Typer(
        add_completion=False,
        pretty_exceptions_enable=False,
        rich_markup_mode=None,
        help='vt [--venue okx|binance] 命令。默认 OKX，交易默认预览。--skill-path 定位技能，--version 查看版本。',
        context_settings={'help_option_names': ['-h', '--help']},
    )
    for name, group in OPERATIONS.items():
        commands = typer.Typer(add_completion=False, rich_markup_mode=None)
        for action, model in group.items():
            register(commands, action, model, binance=binance)
        app.add_typer(
            commands,
            name=name,
            help={'market': '行情和合约规格', 'account': '账户和持仓', 'trade': '委托、策略和成交'}[
                name
            ],
        )

    @app.command(help=COMMANDS['skill'])
    def skill(operation: Literal['install', 'uninstall']) -> SimpleNamespace:
        if operation not in ('install', 'uninstall'):
            fail()
        return SimpleNamespace(action='skill', operation=operation)

    @app.command(help=COMMANDS['login'])
    def login(
        migrate: bool = typer.Option(
            False, '--migrate', help='从可信源码根目录迁移旧凭据，不覆盖已有配置'
        ),
    ) -> SimpleNamespace:
        return SimpleNamespace(action='login', migrate=migrate)

    @app.command(help=COMMANDS['logout'])
    def logout() -> SimpleNamespace:
        return SimpleNamespace(action='logout')

    @app.command(help=COMMANDS['capabilities'])
    def capabilities() -> SimpleNamespace:
        return SimpleNamespace(action='capabilities')

    @app.command(help=COMMANDS['status'])
    def status() -> SimpleNamespace:
        return SimpleNamespace(action='status')

    @app.command(help=COMMANDS['configure'])
    def configure() -> SimpleNamespace:
        return SimpleNamespace(action='configure')

    return get_command(app)


def arguments(venue: CEX, args: list[str]) -> SimpleNamespace | m.Request:
    if not args:
        fail()
    for flag in ('--version', '--skill-path'):
        if flag in args and args != [flag]:
            fail()
    if args == ['--version']:
        sys.stdout.write(f'Votli {__version__}\n')
        raise SystemExit(0)
    if args == ['--skill-path']:
        return SimpleNamespace(action='skill_path')
    try:
        parsed = command(venue.name == 'binance').main(
            args=normalize(args),
            prog_name='vt --venue binance' if venue.name == 'binance' else 'vt',
            standalone_mode=False,
        )
        if not isinstance(parsed, (m.Request, SimpleNamespace)):
            raise SystemExit(0)
    except typer.TyperException, ValueError:
        # Never print Click diagnostics containing the supplied values.
        fail()
    return parsed
