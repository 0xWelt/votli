"""Local decimal checks and order construction. Amounts are strings on the wire."""

import re
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.values import Row, positive
from votli.products.derivatives.models import side
from votli.products.market.expiry import calendar
from votli.products.market.expiry import expiry as contract_expiry


if TYPE_CHECKING:
    from votli.core.models import Amount


INSTRUMENT = 'ANTHROPIC-USDT-SWAP'
ALIASES = ('ANTUSDT', 'ANTHROPICUSDT', INSTRUMENT)


def instrument(symbol: str) -> str:
    if symbol in ALIASES:
        return INSTRUMENT
    if not re.fullmatch('[A-Z0-9]{1,24}-USDT-SWAP', symbol) or symbol.split('-', maxsplit=1)[0] in (
        'ANT',
        'XANT',
    ):
        raise ValueError('需要精确的 USDT 永续合约代码')
    return symbol


def inverse_symbol(symbol: str) -> str:
    if not re.fullmatch('[A-Z0-9]{1,24}-USD-SWAP', symbol):
        raise ValueError('Expected an OKX inverse swap')
    return symbol


def delivery_symbol(symbol: str) -> str:
    if not re.fullmatch('[A-Z0-9]{1,24}-USD-[0-9]{6}', symbol):
        raise ValueError('Expected an OKX inverse delivery contract')
    calendar(symbol[-6:])
    return symbol


def instrument_type(symbol: str) -> str:
    if symbol.endswith(('-C', '-P')):
        return 'OPTION'
    return 'SWAP' if symbol.endswith('-SWAP') else 'FUTURES'


def product_name(symbol: str) -> str:
    if instrument_type(symbol) == 'FUTURES':
        return 'coin_futures'
    return 'coin_perpetual' if symbol.endswith('-USD-SWAP') else 'usdt_perpetual'


def product_terms(symbol: str, product: Row, *, action: str = 'open') -> Row:
    rule = product.get('ruleType')
    if (
        rule not in ('normal', 'pre_market')
        or not isinstance(product.get('instCategory'), str)
        or not product['instCategory']
    ):
        raise ValueError('无法确认合约类型')
    if (
        rule == 'pre_market'
        and action in ('open', 'batch', 'ladder', 'amend')
        and (product.get('preMktSwTime') != '' or product.get('upcChg') != [])
    ):
        raise ValueError('盘前合约转换或规格变更状态不明确，暂停开仓')
    base = symbol.partition('-')[0]
    inverse = product_name(symbol).startswith('coin_')
    kind = instrument_type(symbol)
    required = {
        'instId': symbol,
        'instType': kind,
        'ctValCcy': 'USD' if inverse else base,
        'ctType': 'inverse' if inverse else 'linear',
        'settleCcy': base if inverse else 'USDT',
        'state': 'live',
    }
    for key, value in required.items():
        if product.get(key) != value:
            raise ValueError(f'合约不可用或不匹配，检查 {key}')
    terms: Row = {'ruleType': rule, 'instCategory': product['instCategory']}
    expiry = product.get('expTime')
    if kind == 'FUTURES':
        delivery_symbol(symbol)
        if rule != 'normal' or product.get('instFamily') != symbol.rsplit('-', 1)[0]:
            raise ValueError('Unexpected OKX futures family')
        terms['expTime'] = str(contract_expiry(expiry, symbol[-6:]))
    elif expiry != '':
        if (
            not isinstance(expiry, str)
            or not re.fullmatch('[0-9]{13}', expiry)
            or int(expiry) <= time.time_ns() // 1_000_000
        ):
            raise ValueError('合约已到期或 expTime 无效')
        if action not in ('cancel', 'close', 'cancel-algo'):
            raise ValueError('合约已公告下架时间，仅允许撤单或平仓')
        terms['expTime'] = expiry
    for key in ('ctVal', 'ctMult', 'tickSz', 'lotSz', 'minSz', 'maxLmtSz', 'maxMktSz', 'maxStopSz'):
        positive(product.get(key))
        terms[key] = product[key]
    if positive(terms['minSz']) % positive(terms['lotSz']):
        raise ValueError('最小张数与步长不一致')
    return terms


def check_size(
    size: object,
    terms: Row,
    *,
    market: bool = False,
    protected: bool = False,
    limit_only: bool = False,
) -> None:
    sz = positive(size)
    if not terms:
        return
    if sz < positive(terms['minSz']) or sz % positive(terms['lotSz']):
        raise ValueError('张数不满足 minSz 或 lotSz')
    limits = ['maxMktSz' if market else 'maxLmtSz']
    if protected:
        limits.extend(['maxLmtSz' if limit_only else 'maxMktSz', 'maxStopSz'])
    for key in limits:
        if key in terms and sz > positive(terms[key]):
            raise ValueError(f'张数超过 {key}')


def price(value: object, terms: Row) -> Decimal:
    n = positive(value)
    if terms and n % positive(terms['tickSz']):
        raise ValueError('价格必须对齐 tickSz')
    return n


def protection(direction: str, tp: object, sl: object, reference: object, terms: Row) -> None:
    high, low = (tp, sl) if direction == 'long' else (sl, tp)
    upper = price(high, terms) if high is not None else None
    lower = price(low, terms) if low is not None else None
    ref = positive(reference) if reference is not None else None
    if (upper is not None and lower is not None and lower >= upper) or (
        ref is not None
        and ((upper is not None and upper <= ref) or (lower is not None and lower >= ref))
    ):
        raise ValueError('开多须止损 < 入场价 < 止盈，开空须止盈 < 入场价 < 止损')


def percent(value: Amount) -> Decimal:
    ratio = positive(value) / 100
    if ratio % Decimal('0.0001'):
        raise ValueError('涨跌幅百分数最多两位小数')
    return ratio


@dataclass(frozen=True)
class RatioProtection:
    profits: tuple[Amount, ...]
    sizes: tuple[Amount, ...]
    loss: Amount | None

    def attachments(self, direction: str, size: Amount, terms: Row) -> list[Row]:
        ratios = [percent(v) for v in self.profits]
        if (not ratios and self.loss is None) or len(ratios) > 10 or ratios != sorted(set(ratios)):
            raise ValueError('止盈幅度须为严格递增的 1 至 10 档')
        sign = 1 if direction == 'long' else -1
        stop = -sign * percent(self.loss) if self.loss is not None else None
        if (stop is not None and stop <= -1) or (ratios and sign * ratios[-1] <= -1):
            raise ValueError('向下触发的跌幅必须小于 100%')
        legs: list[Row] = [
            {
                'tpTriggerRatio': format(sign * ratio, 'f'),
                'tpTriggerPxType': 'last',
                'tpOrdKind': 'condition',
                'tpOrdPx': '-1',
            }
            for ratio in ratios
        ]
        sl: Row = (
            {}
            if stop is None
            else {
                'slTriggerRatio': format(stop, 'f'),
                'slTriggerPxType': 'last',
                'slOrdPx': '-1',
            }
        )
        if not legs:
            if self.sizes:
                raise ValueError('缺少止盈幅度')
            return [sl]
        if len(legs) == 1:
            if self.sizes:
                raise ValueError('单档止盈覆盖本单全部张数，不接受 --tp-quantities')
            return [legs[0] | sl]
        if len(self.sizes) != len(legs) or sum(map(positive, self.sizes)) != positive(size):
            raise ValueError('须逐档指定 --tp-quantities，合计等于总张数')
        for leg, part in zip(legs, self.sizes, strict=True):
            check_size(part, terms, market=True, protected=True)
            leg['sz'] = part
        # Only TP legs accept sz. The single SL stays at its original trigger.
        if not sl:
            return legs
        return [*legs, sl | {'amendPxOnTriggerType': '0'}]


def order(
    symbol: str,
    direction: str,
    margin: str,
    size: Amount,
    px: Amount | None,
    terms: Row,
    *,
    opening: bool,
    targets: tuple[Amount | None, Amount | None] | RatioProtection | None = None,
    limit_only: bool = False,
) -> Row:
    if direction not in ('long', 'short') or margin not in ('isolated', 'cross'):
        raise ValueError('方向或保证金模式不支持')
    check_size(size, terms, market=px is None, protected=targets is not None, limit_only=limit_only)
    payload: Row = {
        'instId': symbol,
        'tdMode': margin,
        'posSide': direction,
        'sz': size,
        'side': side(direction, opening=opening),
        'ordType': 'market' if px is None else 'limit',
        'stpMode': 'cancel_taker',
    }
    if px is not None:
        price(px, terms)
        payload['px'] = px
    if isinstance(targets, RatioProtection):
        if px is not None:
            raise ValueError('比例保护仅支持市价开仓')
        payload['attachAlgoOrds'] = targets.attachments(direction, size, terms)
    elif targets is not None:
        tp, sl = targets
        protection(direction, tp, sl, px, terms)
        leg: Row = {}
        for name, trigger in (('tp', tp), ('sl', sl)):
            if trigger is not None:
                leg[name + 'TriggerPx'] = trigger
                leg[name + 'TriggerPxType'] = 'last'
                leg[name + 'OrdPx'] = '-1'
        payload['attachAlgoOrds'] = [leg]
    return payload


def ladder(
    start: Amount, end: Amount, count: int, total: Amount, lot: str
) -> list[tuple[str, str]]:
    if not 2 <= count <= 20:
        raise ValueError('阶梯须为 2 至 20 笔')
    first, last, quantity, step = map(positive, (start, end, total, lot))
    if first == last or quantity % step:
        raise ValueError('价格区间须非零，总张数须为步长的整数倍')
    units, extra = divmod(int(quantity / step), count)
    if not units:
        raise ValueError('总张数不足以覆盖所有档位')
    # No rounding on repeating decimal intervals, even when offline.
    scale = Decimal(10) ** 18
    distance = (last - first) * scale
    if distance % (count - 1):
        raise ValueError('区间无法按十进制等距划分')
    delta = distance / (count - 1) / scale
    return [
        (format(first + i * delta, 'f'), format(step * (units + (i < extra)), 'f'))
        for i in range(count)
    ]
