"""Build exactly one native REST request from already validated native intents."""

from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.exchanges.binance import client as api
from votli.exchanges.binance.fields import identifier


if TYPE_CHECKING:
    from votli.core.values import Row


def ordinary(item: Row, *, batch: bool = False) -> Row:
    result: Row = {
        'symbol': item['instId'],
        'side': str(item['side']).upper(),
        'type': str(item['ordType']).upper(),
        'positionSide' if batch else 'position_side': 'BOTH'
        if item['posSide'] == 'net'
        else str(item['posSide']).upper(),
        'quantity': item['sz'],
        'newClientOrderId' if batch else 'new_client_order_id': item['clOrdId'],
    }
    if item.get('reduceOnly') is True and item['posSide'] == 'net':
        result['reduceOnly' if batch else 'reduce_only'] = 'true'
    if item['ordType'] == 'limit':
        if 'priceMatch' in item:
            result['price_match'] = item['priceMatch']
        else:
            result['price'] = item['px']
        result['timeInForce' if batch else 'time_in_force'] = item['timeInForce']
        if 'goodTillDate' in item:
            result['good_till_date'] = item['goodTillDate']
        if 'selfTradePreventionMode' in item:
            result['selfTradePreventionMode' if batch else 'self_trade_prevention_mode'] = item[
                'selfTradePreventionMode'
            ]
    return result


def build(action: str, items: list[Row]) -> tuple[api.Endpoint, Row]:
    item = items[0]
    symbol = item['instId']
    if any(r['instId'] != symbol for r in items):
        raise ValueError('Binance 单次请求不能混用合约')
    if action == 'batch' and 2 <= len(items) <= 5:
        # Keep exact decimals as strings. The generated numeric model also adds
        # a default reduceOnly field, forbidden in Hedge Mode.
        return api.BATCH, {'batch_orders': [ordinary(r, batch=True) for r in items]}
    if action == 'cancel' and 2 <= len(items) <= 10:
        return api.CANCEL_BATCH, {
            'symbol': symbol,
            'order_id_list': [int(identifier(r['ordId'])) for r in items],
        }
    if len(items) != 1:
        raise ValueError('不支持此批次的数量')
    return single(action, item)


def single(action: str, item: Row) -> tuple[api.Endpoint, Row]:
    symbol = item['instId']
    if action in ('open', 'close'):
        return api.PLACE, ordinary(item)
    if action == 'cancel':
        return api.CANCEL, {'symbol': symbol, 'order_id': int(identifier(item['ordId']))}
    if action == 'amend':
        return api.AMEND, {
            'symbol': symbol,
            'order_id': int(identifier(item['ordId'])),
            'side': str(item['side']).upper(),
            'price': item['newPx'],
            'quantity': item['newSz'],
        }
    if action == 'protect':
        leg = 'tp' if 'tpTriggerPx' in item else 'sl'
        source = {'last': 'CONTRACT_PRICE', 'mark': 'MARK_PRICE'}[str(item[leg + 'TriggerPxType'])]
        return api.PROTECT, {
            'algo_type': 'CONDITIONAL',
            **({'reduce_only': 'true'} if item['posSide'] == 'net' else {}),
            'symbol': symbol,
            'side': str(item['side']).upper(),
            'position_side': 'BOTH' if item['posSide'] == 'net' else str(item['posSide']).upper(),
            'type': item['nativeType'],
            'quantity': item['sz'],
            'trigger_price': item[leg + 'TriggerPx'],
            'client_algo_id': item['algoClOrdId'],
            'working_type': source,
        }
    if action == 'cancel-algo':
        return api.CANCEL_ALGO, {'algo_id': int(identifier(item['algoId']))}
    raise UnsupportedError('未接入此 Binance 交易操作')
