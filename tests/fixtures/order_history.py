from tests.helpers import ID


END = 1_750_000_000_000
START = END - 7 * 86_400_000
ORDER = {
    'instType': 'SWAP',
    'instId': ID,
    'ordId': '11',
    'clOrdId': 'client11',
    'side': 'buy',
    'posSide': 'long',
    'tdMode': 'cross',
    'ordType': 'limit',
    'px': '10',
    'sz': '2',
    'accFillSz': '1',
    'state': 'canceled',
    'cTime': str(START),
    'uTime': str(END - 1),
    'debug': 'DO_NOT_EXPORT',
}
