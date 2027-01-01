from tests.helpers import CLIENT_ID, ID


BASE = 'trade place-order --side sell --symbol ANTUSDT --order-type market --position-side short --margin-mode cross --quantity 3 --trigger-type last'
SPLIT = BASE + ' --tp-pct 2.25 8 --tp-quantities 1 2 --sl-pct 3'
ACCEPT = {'ordId': '123', 'sCode': '0', 'clOrdId': CLIENT_ID}
FILLED = {
    'instId': ID,
    'ordId': '123',
    'clOrdId': CLIENT_ID,
    'state': 'filled',
    'sz': '3',
    'accFillSz': '3',
    'avgPx': '100',
    'side': 'sell',
    'ordType': 'market',
    'posSide': 'short',
    'tdMode': 'cross',
}
LIVE = {
    'instId': ID,
    'tdMode': 'cross',
    'side': 'buy',
    'posSide': 'short',
    'ordType': 'conditional',
    'state': 'live',
    'reduceOnly': 'true',
    'tpTriggerPxType': 'last',
    'tpOrdPx': '-1',
}
FIRST = LIVE | {
    'algoId': '71',
    'algoClOrdId': CLIENT_ID[:29] + 'S00',
    'sz': '1',
    'tpTriggerPx': '97.75',
}
SECOND = LIVE | {
    'algoId': '72',
    'algoClOrdId': CLIENT_ID[:29] + 'S01',
    'sz': '2',
    'tpTriggerPx': '92',
}
STOP = {
    'instId': ID,
    'tdMode': 'cross',
    'side': 'buy',
    'posSide': 'short',
    'ordType': 'conditional',
    'state': 'live',
    'reduceOnly': 'true',
    'algoId': '73',
    'algoClOrdId': CLIENT_ID[:29] + 'S02',
    'sz': '3',
    'slTriggerPxType': 'last',
    'slOrdPx': '-1',
    'slTriggerPx': '103',
}
