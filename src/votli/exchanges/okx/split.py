"""Read back native split TP/SL without issuing any follow-up trade."""

from decimal import ROUND_HALF_UP, Decimal

from votli.core.errors import RejectedError
from votli.core.values import Row, number, positive
from votli.exchanges.okx import algos, queries
from votli.exchanges.okx import client as okx
from votli.exchanges.okx.order import product_name
from votli.products.receipts import trade_prefix


NOTICE = (
    'OKX 按本单实际成交均价计算动态涨跌幅，最新成交价触发市价平仓，可能滑点。'
    '分批止盈须主单完全成交后才委托保护。受理不代表成交，未核实保护时须查单，勿重复提交。'
)


def legs(item: Row) -> list[Row]:
    attached = item.get('attachAlgoOrds')
    if not isinstance(attached, list) or not attached:
        raise ValueError('缺少分档保护')
    return attached


def triggers(leg: Row, average: Decimal) -> dict[str, Decimal]:
    return {
        side: average * (1 + Decimal(str(leg[side + 'TriggerRatio'])))
        for side in ('tp', 'sl')
        if side + 'TriggerRatio' in leg
    }


def check_spacing(item: Row, last: Decimal, tick: Decimal) -> None:
    # Fail closed if two projected triggers could share a price tick.
    previous = last
    for leg in legs(item):
        for side, trigger in triggers(leg, last).items():
            reference = previous if side == 'tp' else last
            if abs(reference - trigger) < tick or trigger < tick:
                raise ValueError('比例保护按最新价估算不足一个价格步长')
            previous = trigger


def reported_price(value: object) -> Decimal:
    """Read an exchange-computed price at the same precision as query results."""
    if not isinstance(value, str) or not queries.valid_field('avgPx', value) or Decimal(value) <= 0:
        raise ValueError('回报价格无效')
    return Decimal(value)


def matches_trigger(trigger: Decimal, target: Decimal, tick: Decimal) -> bool:
    if trigger == target:
        return True
    if trigger % tick == 0:
        return abs(trigger - target) < tick
    # OKX can round a computed trigger to 16 decimal places after a multi-fill.
    unit = Decimal('1e-16')
    return tick > unit and trigger == target.quantize(unit, rounding=ROUND_HALF_UP)


def verify_leg(item: Row, leg: Row, actual: Row, average: Decimal, terms: Row) -> None:
    targets = triggers(leg, average)
    expected = {
        'tdMode': item['tdMode'],
        'side': 'buy' if item['side'] == 'sell' else 'sell',
        'posSide': item['posSide'],
        'state': 'live',
        'ordType': 'oco' if len(targets) == 2 else 'conditional',
        'reduceOnly': 'true',
    }
    if (
        any(actual.get(k) != v for k, v in expected.items())
        or actual.get('failCode') not in (None, '0')
        or actual.get('closeFraction')
        or number(actual.get('actualSz', '0'))
        or positive(actual.get('sz')) != positive(leg.get('sz', item['sz']))
    ):
        raise ValueError('策略状态、方向或数量不符')
    if any(side + 'TriggerPx' in actual for side in ('tp', 'sl') if side not in targets):
        raise ValueError('保护方向与委托不一致')
    tick = positive(terms['tickSz'])
    for side, target in targets.items():
        trigger = reported_price(actual.get(side + 'TriggerPx'))
        ratio = actual.get(side + 'TriggerRatio')
        if (
            actual.get(side + 'TriggerPxType') != 'last'
            or actual.get(side + 'OrdPx') != '-1'
            or (
                isinstance(ratio, str)
                and Decimal(ratio) != Decimal(str(leg[side + 'TriggerRatio']))
            )
            or not matches_trigger(trigger, target, tick)
            or (trigger - average) * (target - average) <= 0
        ):
            raise ValueError('触发价与成交均价不符')


async def reconcile(auth: okx.Auth, item: Row, receipt: Row, terms: Row) -> None:
    """Preserve the accepted receipt even if the read-only snapshot is unavailable."""
    symbol = str(item['instId'])
    prefix = trade_prefix('okx', product_name(symbol))
    receipt.update(
        protectionStatus='unverified',
        lookup=f'{prefix} get-order --symbol {symbol} --order-id {receipt["ordId"]}',
        protectionLookup=f'{prefix} get-open-orders --symbol {symbol} --limit 100',
    )
    try:
        row = await queries.detail(symbol, auth, ordId=str(receipt['ordId']))
        if any(row.get(k) != item[k] for k in ('clOrdId', 'side', 'posSide', 'tdMode', 'ordType')):
            return
        detail = queries.summary(row, 'detail')
        receipt['execution'] = detail
        configured = detail.get('attachAlgoOrds')
        if detail.get('failCode') not in (None, '0') or (
            isinstance(configured, list)
            and any(leg.get('failCode') not in (None, '0') for leg in configured)
        ):
            receipt['protectionStatus'] = 'failed'
            return
        if (
            row.get('state') != 'filled'
            or positive(row.get('accFillSz')) != positive(item['sz'])
            or positive(row.get('sz')) != positive(item['sz'])
        ):
            return
        average = reported_price(row.get('avgPx'))
        orders = await algos.pending(symbol, auth)
        if algos.full_groups(orders, 100):
            return
        matched: list[Row] = []
        for leg in legs(item):
            actual = okx.one(
                [r for r in orders if r.get('algoClOrdId') == leg['attachAlgoClOrdId']]
            )
            verify_leg(item, leg, actual, average, terms)
            matched.append(actual)
        profits = [reported_price(row['tpTriggerPx']) for row in matched if 'tpTriggerPx' in row]
        if len(set(profits)) == len(profits):
            receipt.update(protectionStatus='live', protections=matched)
    except RejectedError, ValueError, OSError, KeyboardInterrupt:
        return
