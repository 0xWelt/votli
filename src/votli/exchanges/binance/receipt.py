"""Report observed native outcomes. Ambiguity always needs a read, never another write."""

import re
from typing import TYPE_CHECKING

from votli.core.events import receipt_exit
from votli.core.values import Row, number, positive
from votli.exchanges.binance import fields
from votli.exchanges.binance.intent import CAUTION
from votli.products.receipts import references, trade_prefix


if TYPE_CHECKING:
    from votli.exchanges.binance.client import Reply


KEYS = {
    'clOrdId': 'clientOrderId',
    'ordId': 'orderId',
    'algoClOrdId': 'clientAlgoId',
    'algoId': 'algoId',
}
# Only deterministic validation and exchange rejects. In particular, never
# interpret a server timeout, unknown code or duplicate client ID as a failure.
REJECTIONS = {
    -1002,
    -1013,
    -1021,
    -1022,
    -1100,
    -1101,
    -1102,
    -1103,
    -1104,
    -1105,
    -1106,
    -1111,
    -1116,
    -1117,
    -1118,
    -1119,
    -1121,
    -1130,
    -2010,
    -2011,
    -2013,
    -2014,
    -2015,
    -2016,
    -2017,
    -2018,
    -2019,
    -2020,
    -2021,
    -2022,
    -2023,
    -2024,
    -2025,
    -2026,
    -2027,
    -2028,
    -4001,
    -4002,
    -4003,
    -4004,
    -4005,
    -4013,
    -4014,
    -4016,
    -4023,
    -4024,
    -4061,
    -4105,
    -4106,
    -4107,
    -4164,
}
RAW_KEYS = frozenset(
    [
        'symbol',
        'side',
        'positionSide',
        'status',
        'type',
        'origType',
        'timeInForce',
        'clientOrderId',
        'orderId',
        'origQty',
        'price',
        'executedQty',
        'cumQty',
        'cumQuote',
        'avgPrice',
        'reduceOnly',
        'closePosition',
        'stopPrice',
        'workingType',
        'priceProtect',
        'priceMatch',
        'selfTradePreventionMode',
        'goodTillDate',
        'updateTime',
        'algoId',
        'clientAlgoId',
        'algoType',
        'orderType',
        'quantity',
        'triggerPrice',
        'algoStatus',
        'createTime',
        'triggerTime',
        'code',
    ]
)


def reference(item: Row) -> tuple[str, str]:
    key = next(k for k in KEYS if k in item)
    return KEYS[key], str(item[key])


def rejected(row: Row, status: int) -> bool:
    code = row.get('code')
    if status not in (200, 400, 401, 403) or not re.fullmatch('-[0-9]{4,6}', str(code)):
        return False
    if 'duplicate' in str(row.get('msg', '')).lower():
        return False
    return int(str(code)) in REJECTIONS and set(row) <= {'code', 'msg', 'symbol', *KEYS.values()}


def compatible(row: Row, item: Row) -> bool:
    key, value = reference(item)
    if str(row.get(key, '')) != value or row.get('symbol', item['instId']) != item['instId']:
        return False
    if key in ('orderId', 'algoId'):
        client = 'clientOrderId' if key == 'orderId' else 'clientAlgoId'
        if 'sourceClientId' in item and row.get(client) != item['sourceClientId']:
            return False
    return True


def ordinary(action: str, expected: Row, actual: Row) -> Row:
    size = positive(expected.get('newSz', expected.get('sz')))
    done = number(actual['accFillSz'])
    if done < number(expected.get('accFillSz', '0')):
        raise ValueError('变更回执中已成交量倒退')
    state = actual['state']
    if actual['ordType'] != expected['ordType'] or size != positive(actual['sz']):
        raise ValueError('订单类型或数量不符')
    if action == 'cancel':
        if state != 'canceled':
            raise ValueError('撤单状态不符')
    else:
        correct = 'filled' if done == size else 'partially_filled' if done else 'live'
        tif = expected.get('timeInForce')
        if tif == 'FOK' and 0 < done < size:
            raise ValueError('Unexpected partial fill on FOK')
        stp_expiry = state == 'expired_in_match' and 'selfTradePreventionMode' in expected
        immediate_expiry = tif in ('IOC', 'FOK') and state in (
            'expired',
            'expired_in_match',
            'canceled',
        )
        if done < size and (stp_expiry or immediate_expiry):
            correct = state
        if state != correct or (action != 'close' and actual['reduceOnly']):
            raise ValueError('受理状态与成交数量不符')
    price = expected.get('newPx', expected.get('px'))
    if price is not None and positive(actual['px']) != positive(price):
        raise ValueError('回执价格不符')
    if actual.get('priceMatch', 'NONE') != expected.get('priceMatch', 'NONE') and action in (
        'open',
        'close',
        'batch',
    ):
        raise ValueError('回执盘口定价模式不符')
    for key in ('selfTradePreventionMode', 'timeInForce', 'goodTillDate'):
        if key in expected and actual.get(key) != expected[key]:
            raise ValueError('回执生命周期或自成交保护不符')
    return {'ordId': actual['ordId'], 'state': state, 'accFillSz': actual['accFillSz']}


def accepted(action: str, item: Row, raw: Row) -> Row:
    if action == 'cancel-algo':
        if str(raw.get('code')) != '200' or raw.get('msg') != 'success':
            raise ValueError('策略撤销结果不明')
        return {'algoId': item['algoId']}
    if 'code' in raw or 'symbol' not in raw or 'msg' in raw:
        raise ValueError('回执矛盾或缺少标的')
    actual = fields.order(raw, strategy=action == 'protect')
    if actual['closePosition'] or any(actual[k] != item[k] for k in ('side', 'posSide')):
        raise ValueError('回执方向不符')
    if item.get('reduceOnly') is True and actual['reduceOnly'] is not True:
        raise ValueError('Unconfirmed reduce-only receipt')
    if action != 'protect':
        return ordinary(action, item, actual)
    leg = 'tp' if 'tpTriggerPx' in item else 'sl'
    if (
        actual['state'] != 'live'
        or actual['ordType'] != str(item['nativeType']).lower()
        or actual.get('priceProtect') is not False
        or 'actualOrdId' in actual
        or positive(actual['sz']) != positive(item['sz'])
        or positive(actual[leg + 'TriggerPx']) != positive(item[leg + 'TriggerPx'])
        or actual[leg + 'TriggerPxType'] != item[leg + 'TriggerPxType']
    ):
        raise ValueError('策略参数与回执不符')
    return {'algoId': actual['algoId'], 'state': actual['state']}


def raw_fields(raw: Row) -> Row:
    result: Row = {}
    for key in RAW_KEYS:
        value = raw.get(key)
        if isinstance(value, (bool, int)) or (
            isinstance(value, str) and re.fullmatch(r'[\w.:/-]{1,80}', value, re.ASCII)
        ):
            result[key] = value
    msg = raw.get('msg')
    if isinstance(msg, str) and re.fullmatch(r'[A-Za-z0-9 .,_()%-]{1,180}', msg):
        result['msg'] = msg
    return result


def anonymous(row: Row) -> bool:
    return not set(row) & set(KEYS.values()) and 'symbol' not in row


def find_match(rows: list[Row], item: Row, position: int, *, ordered: bool) -> int | None:
    key, value = reference(item)
    matches = [i for i, r in enumerate(rows) if str(r.get(key, '')) == value]
    if len(matches) == 1 and compatible(rows[matches[0]], item):
        return matches[0]
    if not matches and ordered and anonymous(rows[position]):
        return position
    return None


def classify(action: str, items: list[Row], reply: Reply) -> tuple[list[Row], object]:
    results = references(items, 'unknown')
    data = reply.data
    if isinstance(data, dict) and anonymous(data):
        if rejected(data, reply.status):
            for result in results:
                result.update(status='rejected', code=str(data['code']))
        return results, raw_fields({k: v for k, v in data.items() if k in ('code', 'msg')})
    if (len(items) == 1 and not isinstance(data, dict)) or (
        len(items) > 1 and not isinstance(data, list)
    ):
        return results, None
    rows = data if isinstance(data, list) else [data]
    if len(rows) > len(items) or not all(isinstance(row, dict) for row in rows):
        return results, None
    safe: list[object] = ['[REDACTED]'] * len(rows)
    # Native batch placement and amendment preserve row order. Only allow an anonymous reject
    # by index when the list is complete and every identified sibling agrees.
    ordered = (
        action in ('batch', 'amend')
        and len(rows) == len(items)
        and all(
            compatible(r, i) or (rejected(r, reply.status) and anonymous(r))
            for r, i in zip(rows, items, strict=True)
        )
    )
    for n, (item, result) in enumerate(zip(items, results, strict=True)):
        index = find_match(rows, item, n, ordered=ordered)
        if index is None:
            continue
        row = rows[index]
        if rejected(row, reply.status):
            if ('clOrdId' in item and 'orderId' in row) or (
                'algoClOrdId' in item and 'algoId' in row
            ):
                continue
            safe[index] = raw_fields(row)
            result.update(status='rejected', code=str(row['code']))
        elif reply.status == 200:
            safe[index] = raw_fields(row)
            try:
                details = accepted(action, item, row)
            except ValueError, KeyError:
                continue
            if (
                'ordId' in details
                and sum(str(r.get('orderId')) == details['ordId'] for r in rows) != 1
            ):
                continue
            result.update(details, status='accepted')
    return results, safe if isinstance(data, list) else safe[0]


def lookup(symbol: str, row: Row, *, product: str = 'usdt_perpetual') -> str:
    cmd, option, key = next(
        x
        for x in (
            ('get-algo-order', '--algo-id', 'algoId'),
            ('get-algo-order', '--algo-client-id', 'algoClOrdId'),
            ('get-order', '--order-id', 'ordId'),
            ('get-order', '--client-id', 'clOrdId'),
        )
        if x[2] in row
    )
    return f'{trade_prefix("binance", product)} {cmd} --symbol {symbol} {option} {row[key]}'


def report(
    action: str, items: list[Row], reply: Reply | None, *, product: str = 'usdt_perpetual'
) -> tuple[Row, int]:
    symbol = str(items[0]['instId'])
    results, raw = (
        classify(action, items, reply)
        if reply is not None
        else (references(items, 'unknown'), None)
    )
    statuses = {r['status'] for r in results}
    status = results[0]['status'] if len(statuses) == 1 else 'partial'
    warning = CAUTION[action] + '受理不代表成交或变更生效。请复查委托、成交、剩余持仓和保护。'
    if 'unknown' in statuses:
        status = 'unknown'
        warning = '提交结果未知，禁止直接重试。请先按 lookup 查单，再复查成交、持仓与保护。'
    for row in results:
        if row['status'] == 'unknown':
            row['lookup'] = lookup(symbol, row, product=product)
    result: Row = {
        'venue': 'binance',
        'environment': 'live',
        'action': action,
        'instId': symbol,
        'sizeUnit': symbol.partition('_')[0][:-4],
        'status': status,
        'warning': warning,
    }
    if reply is not None:
        result['httpStatus'] = reply.status
    if raw is not None:
        result['rawResponse'] = raw
    if len(results) == 1:
        result.update(results[0])
    else:
        result['results'] = results
    if (
        status != 'unknown'
        and action in ('open', 'batch')
        and items[0]['ordType'] == 'limit'
        and items[0].get('timeInForce') not in ('FOK', 'IOC')
    ):
        ids = [
            str(r['ordId'])
            for r in results
            if r['status'] == 'accepted' and r.get('state') in ('live', 'partially_filled')
        ]
        if ids:
            result['cancelPreview'] = (
                f'{trade_prefix("binance", product)} cancel-order --symbol {symbol} --order-ids '
                + ' '.join(ids)
            )
    return result, receipt_exit(status)
