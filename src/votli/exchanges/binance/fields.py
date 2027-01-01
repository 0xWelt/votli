"""Project only typed, allowlisted USDⓈ-M fields. Quantities remain in native units."""

import re
from decimal import Decimal

from votli.core.values import Row, number, positive


SIDES = {'BUY': 'buy', 'SELL': 'sell'}
DIRECTIONS = {'LONG': 'long', 'SHORT': 'short', 'BOTH': 'net'}
MARGINS = {'CROSSED': 'cross', 'ISOLATED': 'isolated'}
TRIGGERS = {'CONTRACT_PRICE': 'last', 'MARK_PRICE': 'mark'}
TYPES = {
    'LIMIT',
    'MARKET',
    'STOP',
    'STOP_MARKET',
    'TAKE_PROFIT',
    'TAKE_PROFIT_MARKET',
    'TRAILING_STOP_MARKET',
    'LIQUIDATION',
}
STATES = {
    'NEW': 'live',
    'PARTIALLY_FILLED': 'partially_filled',
    'FILLED': 'filled',
    'CANCELED': 'canceled',
    'REJECTED': 'rejected',
    'EXPIRED': 'expired',
    'EXPIRED_IN_MATCH': 'expired_in_match',
    'PENDING_CANCEL': 'pending_cancel',
}
ALGO_STATES = {
    'NEW': 'live',
    'TRIGGERING': 'triggering',
    'TRIGGERED': 'triggered',
    'FINISHED': 'finished',
    'CANCELED': 'canceled',
    'REJECTED': 'rejected',
    'EXPIRED': 'expired',
}


def client_id(value: str) -> str:
    if not re.fullmatch(r'[A-Za-z0-9.:/_-]{1,36}', value):
        raise ValueError('无效的 Binance 客户端标识')
    return value


def milliseconds(value: object) -> int:
    if not isinstance(value, (int, str)) or not re.fullmatch('[1-9][0-9]{12}', str(value)):
        raise ValueError('无效的毫秒时间戳')
    return int(value)


def identifier(value: object, *, zero: bool = False) -> str:
    if zero and str(value) == '0':
        return '0'
    if not isinstance(value, (int, str)) or not re.fullmatch('[1-9][0-9]{0,19}', str(value)):
        raise ValueError('Binance 标识格式异常')
    return str(value)


def token(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch('[A-Z][A-Z0-9_]{0,45}', value):
        raise ValueError('Binance 类别字段异常')
    return value


def choice(value: object, mapping: dict[str, str]) -> str:
    if not isinstance(value, str) or value not in mapping:
        raise ValueError('Binance 状态或方向未识别')
    return mapping[value]


def amount(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'-?[0-9]{1,18}(?:\.[0-9]{1,18})?', value):
        raise ValueError('Binance 金额或数量格式异常')
    return value


def flag(value: object) -> bool:
    if value is not True and value is not False:
        raise ValueError('Binance 布尔字段异常')
    return value


def balance(raw: Row) -> Row:
    return {
        'ccy': token(raw.get('asset')),
        'cashBal': amount(raw.get('balance')),
        'availBal': amount(raw.get('availableBalance')),
    }


def position(raw: Row, *, settle: str = 'USDT') -> Row:
    side = choice(raw.get('positionSide'), DIRECTIONS)
    qty = Decimal(amount(raw.get('positionAmt')))
    if (
        (qty < 0 and side == 'long')
        or (qty > 0 and side == 'short')
        or raw.get('marginAsset', settle) != settle
    ):
        raise ValueError('Binance 仓位方向、结算币种与数量不符')
    entry = number(raw.get('entryPrice'))
    mark = number(raw.get('markPrice'))
    if qty and not (entry and mark):
        raise ValueError('Binance 非空持仓价格无效')
    return {
        'posSide': side,
        'pos': format(qty if side == 'net' else abs(qty), 'f'),
        'avgPx': raw['entryPrice'],
        'markPx': raw['markPrice'],
        'upl': amount(raw.get('unRealizedProfit')),
        **({'isolatedWallet': amount(raw['isolatedWallet'])} if 'isolatedWallet' in raw else {}),
    }


def execution(raw: Row) -> Row:
    positive(raw.get('price'))
    positive(raw.get('qty'))
    return {
        'ordId': identifier(raw.get('orderId')),
        'tradeId': identifier(raw.get('id'), zero=True),
        'side': choice(raw.get('side'), SIDES),
        'posSide': choice(raw.get('positionSide'), DIRECTIONS),
        'fillPx': raw['price'],
        'fillSz': raw['qty'],
        'commission': amount(raw.get('commission')),
        'commissionAsset': token(raw.get('commissionAsset')),
        'fillPnl': amount(raw.get('realizedPnl')),
        'ts': str(milliseconds(raw.get('time'))),
    }


def income(raw: Row) -> Row:
    row: Row = {
        'billId': identifier(raw.get('tranId'), zero=True),
        'type': token(raw.get('incomeType')),
        'balChg': amount(raw.get('income')),
        'ccy': token(raw.get('asset')),
        'ts': str(milliseconds(raw.get('time'))),
    }
    if raw.get('tradeId') not in ('', None):
        row['tradeId'] = identifier(raw['tradeId'], zero=True)
    return row


def order(raw: Row, *, strategy: bool = False) -> Row:
    kind = raw.get('orderType' if strategy else 'type')
    if not isinstance(kind, str) or kind not in TYPES:
        raise ValueError('Binance 订单类型无效')
    client = raw.get('clientAlgoId' if strategy else 'clientOrderId')
    result: Row = {
        'side': choice(raw.get('side'), SIDES),
        'posSide': choice(raw.get('positionSide'), DIRECTIONS),
        'ordType': kind.lower(),
        'uTime': str(milliseconds(raw.get('updateTime'))),
        'closePosition': flag(raw.get('closePosition')),
        'reduceOnly': flag(raw.get('reduceOnly')),
        'algoClOrdId' if strategy else 'clOrdId': client_id(
            client if isinstance(client, str) else ''
        ),
    }
    if strategy:
        result.update(strategy_fields(raw, kind))
    else:
        qty = number(raw.get('origQty'))
        done = number(raw.get('executedQty'))
        number(raw.get('price'))
        if done > qty or (not qty and not result['closePosition']):
            raise ValueError('Binance 委托数量与成交数量不符')
        result.update(
            ordId=identifier(raw.get('orderId')),
            state=choice(raw.get('status'), STATES),
            px=raw['price'],
            sz=raw['origQty'],
            accFillSz=raw['executedQty'],
        )
        if kind == 'LIMIT' and not number(raw['price']) and raw.get('priceMatch', 'NONE') == 'NONE':
            raise ValueError('Binance 限价单缺少有效价格')
        if 'avgPrice' in raw:
            number(raw['avgPrice'])
            result['avgPx'] = raw['avgPrice']
    for name in ('timeInForce', 'priceMatch', 'selfTradePreventionMode'):
        if name in raw:
            result[name] = token(raw[name])
    if raw.get('timeInForce') == 'GTD':
        deadline = raw.get('goodTillDate')
        if type(deadline) is not int or not 0 < deadline < 253402300799000 or deadline % 1000:
            raise ValueError('Invalid order expiration')
        result['goodTillDate'] = deadline
    if 'origType' in raw:
        result['origType'] = token(raw['origType'])
    if 'priceProtect' in raw:
        result['priceProtect'] = flag(raw['priceProtect'])
    return result


def strategy_fields(raw: Row, kind: str) -> Row:
    if raw.get('algoType') != 'CONDITIONAL' or kind not in TYPES - {
        'LIMIT',
        'MARKET',
        'LIQUIDATION',
    }:
        raise ValueError('Binance 策略种类异常')
    if not number(raw.get('quantity')) and not raw.get('closePosition'):
        raise ValueError('Binance 策略数量异常')
    basis = choice(raw.get('workingType'), TRIGGERS)
    row: Row = {
        'algoId': identifier(raw.get('algoId')),
        'state': choice(raw.get('algoStatus'), ALGO_STATES),
        'sz': raw['quantity'],
        'triggerType': basis,
    }
    actual = raw.get('actualOrderId')
    if actual not in ('', None) and identifier(actual, zero=True) != '0':
        row['actualOrdId'] = str(actual)
    if kind != 'TRAILING_STOP_MARKET':
        leg = 'tp' if kind.startswith('TAKE_PROFIT') else 'sl'
        positive(raw.get('triggerPrice'))
        row[leg + 'TriggerPx'] = raw['triggerPrice']
        row[leg + 'TriggerPxType'] = basis
        if not kind.endswith('_MARKET'):
            number(raw.get('price'))
            row[leg + 'OrdPx'] = raw['price']
    for name in (
        'tpTriggerPrice',
        'slTriggerPrice',
        'tpPrice',
        'slPrice',
        'activatePrice',
        'activationPrice',
        'priceRate',
        'callbackRate',
        'actualQty',
        'actualPrice',
    ):
        if name in raw and raw[name] not in (None, ''):
            number(raw[name])
            row[name] = raw[name]
    return row
