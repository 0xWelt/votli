import time

from votli.core import transport

from tests.fixtures import bitget as bg
from tests.fixtures import bybit as by
from tests.fixtures import gate as gt
from tests.fixtures.binance import ALGO, MARGIN, POSITION, product, quote
from tests.fixtures.binance_orders import CONFIG
from tests.fixtures.okx_algos import ACK, POS
from tests.fixtures.public import SYMBOLS
from tests.helpers import CLIENT_ID, ID, PERPETUAL_ADAPTERS, PRODUCT


def command(venue: str, *, close: bool = False, limit: bool = False) -> str:
    qty = '1' if venue in ('okx', 'gate') else '0.002'
    trigger = {'okx': '110', 'gate': '2100'}.get(venue, '105000')
    unit = PERPETUAL_ADAPTERS[venue].capabilities.native_unit.value
    kind = f'limit --price {trigger}' if limit else 'market'
    side = 'buy' if close else 'sell'
    reducing = ' --reduce-only' if close else ''
    return f'--venue {venue} trade place-trigger-order --symbol {SYMBOLS[venue]} --side {side} --position-side short --margin-mode cross --unit {unit} --quantity {qty} --order-type {kind} --trigger-price {trigger} --trigger-type mark --trigger-direction up{reducing}'


def quotes(venue: str, *, moved: bool = False) -> list[object]:
    price = '110000' if moved else '100000'
    if venue == 'okx':
        return [
            {'code': '0', 'data': [PRODUCT | {'maxTriggerSz': '100'}]},
            {
                'code': '0',
                'data': [
                    {
                        'instId': ID,
                        'markPx': '110' if moved else '100',
                        'ts': str(time.time_ns() // 1_000_000),
                    }
                ],
            },
        ]
    if venue == 'binance':
        return [
            {
                'symbols': [
                    product(
                        orderTypes=[
                            'STOP',
                            'TAKE_PROFIT',
                            'TAKE_PROFIT_MARKET',
                            'STOP_MARKET',
                            'LIMIT',
                            'MARKET',
                        ]
                    )
                ]
            },
            quote(markPrice=price),
        ]
    if venue == 'gate':
        return [gt.PRODUCT, [gt.TICKER | {'mark_price': '2200' if moved else '2001'}]]
    if venue == 'bitget':
        return [bg.reply([bg.PRODUCT]), bg.reply([bg.TICKER | {'markPrice': price}])]
    return [by.page(by.PRODUCT), by.page(by.TICKER | {'markPrice': price})]


def prepare(venue: str, *, close: bool) -> list[object]:
    if venue == 'okx':
        ok = {'code': '0', 'data': []}
        return [ok | {'data': [{'posMode': 'long_short_mode'}]}] + (
            [ok, ok, ok, ok | {'data': [POS]}, ok] if close else []
        )
    if venue == 'binance':
        return [CONFIG, MARGIN] + ([[POSITION], [], [], [POSITION]] if close else [])
    if venue == 'bitget':
        return [bg.reply(bg.KEY), bg.reply(bg.ACCOUNT)] + ([bg.reply([bg.POS])] if close else [])
    if venue == 'bybit':
        return [by.reply(by.KEY), by.reply({'marginMode': 'REGULAR_MARGIN'}), by.page(by.POSITION)]
    return [gt.ACCOUNT, gt.SHORT]


def accepted(venue: str, *, close: bool) -> object:
    return {
        'okx': {'code': '0', 'data': [ACK]},
        'binance': ALGO
        | {
            'clientAlgoId': CLIENT_ID,
            'side': 'BUY' if close else 'SELL',
            'orderType': 'STOP_MARKET' if close else 'TAKE_PROFIT_MARKET',
            'triggerPrice': '105000',
        },
        'bybit': by.accepted(),
        'bitget': bg.reply({'clientOid': 'order1', 'orderId': '123'}),
        'gate': transport.Response(201, b'{"id":123}'),
    }[venue]
