from tests.helpers import ID


END = 1_802_000_000_000
START = END - 7 * 86_400_000
OCO = {
    'instType': 'SWAP',
    'instId': ID,
    'algoId': '123',
    'state': 'effective',
    'ordType': 'oco',
    'cTime': str(START),
    'uTime': str(END - 1),
    'triggerTime': str(START + 1),
    'actualSide': 'sl',
    'actualSz': '2',
    'ordId': '35',
    'ordIdList': ['34', '35'],
    'tag': 'private-label',
}


def page(*items: object) -> dict[str, object]:
    return {'code': '0', 'data': list(items)}


ALGO = {
    'tpTriggerPx': '110',
    'slTriggerPx': '90',
    'tpTriggerPxType': 'last',
    'slTriggerPxType': 'last',
    'tpOrdPx': '-1',
    'slOrdPx': '-1',
}
EXISTING = {
    'instId': ID,
    'ordId': '123',
    'posSide': 'long',
    'tdMode': 'isolated',
    'side': 'buy',
    'ordType': 'limit',
    'px': '100',
    'sz': '5',
    'accFillSz': '2',
    'state': 'partially_filled',
    'attachAlgoOrds': [ALGO],
}
