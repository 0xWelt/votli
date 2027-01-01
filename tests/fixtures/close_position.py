from tests.fixtures import bitget as bg
from tests.fixtures import bybit as by
from tests.fixtures import gate as gt
from tests.fixtures.okx_algos import POS
from tests.fixtures.public import SYMBOLS


def command(v: str, *, net: bool = False) -> str:
    return (
        f'--venue {v} trade close-position --symbol {SYMBOLS[v]} --position-side short --margin-mode cross'
        + (' --position-mode one-way' if net else '')
    )


def config(v: str, *, net: bool) -> list[object]:
    if v == 'bybit':
        return [by.reply(by.KEY), by.reply({'marginMode': 'REGULAR_MARGIN'})]
    if v == 'bitget':
        return [
            bg.reply(bg.KEY),
            bg.reply(bg.ACCOUNT | {'posMode': 'one_way_mode' if net else 'hedge_mode'}),
        ]
    if v == 'gate':
        return [
            gt.ACCOUNT | {'position_mode': 'single' if net else 'dual', 'in_dual_mode': not net}
        ]
    return [{'code': '0', 'data': [{'posMode': 'net_mode' if net else 'long_short_mode'}]}]


def position(v: str, *, net: bool, qty: str = '2') -> object:
    signed = '-' + qty if qty != '0' else qty
    if v == 'okx':
        return {
            'code': '0',
            'data': [POS | {'pos': signed if net else qty, 'posSide': 'net' if net else 'short'}]
            if qty != '0'
            else [],
        }
    if v == 'gate':
        return gt.POS | {'mode': 'single', 'size': signed} if net else [gt.POS | {'size': signed}]
    if v == 'bitget':
        return bg.reply(
            [bg.POS | {'total': qty, 'posMode': 'one_way_mode' if net else 'hedge_mode'}]
            if qty != '0'
            else []
        )
    return by.page(
        by.POSITION
        | {'size': qty, 'positionIdx': 0 if net else 2, 'side': 'Sell' if qty != '0' else ''}
    )
