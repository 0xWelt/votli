from tests.fixtures import bitget as bg
from tests.fixtures import bybit as by
from tests.fixtures import gate as gt
from tests.fixtures.binance import ALGO, ORDER
from tests.fixtures.public import SYMBOLS


def command(venue: str, kind: str) -> str:
    return f'--venue {venue} trade cancel-all-orders --symbol {SYMBOLS[venue]} --order-kind {kind}'


def snapshot(v: str, kind: str, *, empty: bool = False) -> object:
    algo = kind != 'ordinary'
    if v == 'binance':
        return [] if empty else [ALGO if algo else ORDER]
    if v == 'gate':
        return [] if empty else [gt.PLAN if algo else gt.ORDER]
    if v == 'bitget':
        record = bg.PLAN | {'planType': 'normal_plan'} if algo else bg.ORDER
        return bg.reply({'entrustedList': [] if empty else [record]})
    return by.page() if empty else by.page(by.TRIGGER if algo else by.ORDER)


def accepted(v: str, kind: str) -> object:
    if v == 'binance':
        return {'code': 200, 'msg': 'The operation of cancel all open order is done.'}
    if v == 'gate':
        return [
            (gt.ORDER if kind == 'ordinary' else gt.PLAN)
            | {'status': 'finished', 'finish_as': 'cancelled'}
        ]
    if v == 'bitget':
        return bg.reply({'successList': [{'orderId': '123'}], 'failureList': []})
    return by.reply({'success': '1', 'list': [{'orderId': 'abc-123'}]})
