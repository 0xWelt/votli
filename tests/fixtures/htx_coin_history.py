from tests.fixtures import inverse as inv


DAY = 86_400_000
END = inv.MS
BEGIN = END - 7 * DAY
SYM = 'BTC-USD'
ROW = {'query_id': 82, 'symbol': 'BTC', 'contract_code': SYM}
COMMON = ROW | {
    'create_date': END - 1,
    'order_id': 23,
    'order_id_str': '23',
    'direction': 'sell',
    'offset': 'open',
    'trade_volume': 3,
    'fee_asset': 'BTC',
}
FILL = COMMON | {'id': '12-23-1', 'match_id': 12, 'trade_price': '50', 'trade_fee': '-0.001'}
ORDER = COMMON | {'volume': 3, 'status': 6}
BILL = ROW | {'ts': END - 1, 'type': 30, 'amount': '-0.002', 'id': 41}
