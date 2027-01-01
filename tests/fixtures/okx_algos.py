from tests.helpers import CLIENT_ID, ID


BASE = 'ANTUSDT --position-side short --margin-mode cross --quantity 2'
OCO = f'trade place-algo-order --symbol {BASE} --tp 90 --sl 110 --sl-type mark'
EDIT = f'trade amend-algo-order --symbol {BASE} --tp 90 --tp-type last --sl 110 --sl-type mark --algo-id 456'
CANCEL = 'trade cancel-algo-order --symbol ANTUSDT --algo-id 456'
ACK = {'sCode': '0', 'algoId': '456', 'algoClOrdId': CLIENT_ID}
POS = {'instId': ID, 'posSide': 'short', 'mgnMode': 'cross', 'pos': '5', 'availPos': '5'}
CURRENT = {
    'instId': ID,
    'ordType': 'oco',
    'side': 'buy',
    'posSide': 'short',
    'tdMode': 'cross',
    'tpTriggerPx': '95',
    'slTriggerPx': '112',
    'tpOrdPx': '-1',
    'slOrdPx': '-1',
    'tpTriggerPxType': 'last',
    'slTriggerPxType': 'mark',
    'sz': '3',
    'algoId': '456',
    'state': 'live',
    'reduceOnly': 'true',
}
