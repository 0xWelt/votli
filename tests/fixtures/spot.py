"""Fabricated cash market responses. Never read a user account or an env file."""

from typing import TYPE_CHECKING

from tests.fixtures.bitget import reply as bitget
from tests.fixtures.bybit import reply as bybit
from tests.fixtures.public import HOSTS


if TYPE_CHECKING:
    from votli.core.values import Row

SYMBOLS = {v: 'BTC-USDT' if v == 'okx' else 'BTC_USDT' if v == 'gate' else 'BTCUSDT' for v in HOSTS}
ORIGINS = HOSTS | {'binance': 'api.binance.com'}
CLIENT = 'a' * 32
GATE_ID = 't-' + CLIENT[:24]
NATIVE = {v: GATE_ID if v == 'gate' else CLIENT for v in HOSTS}

SPECS: dict[str, Row] = {
    'okx': {
        'instId': 'BTC-USDT',
        'state': 'live',
        'instType': 'SPOT',
        'baseCcy': 'BTC',
        'quoteCcy': 'USDT',
        'tickSz': '0.01',
        'lotSz': '0.001',
        'minSz': '0.001',
        'maxMktSz': '10000',
        'maxLmtSz': '10',
        'maxLmtAmt': '5000',
    },
    'binance': {
        'symbol': 'BTCUSDT',
        'status': 'TRADING',
        'baseAsset': 'BTC',
        'quoteAsset': 'USDT',
        'quoteAssetPrecision': 2,
        'isSpotTradingAllowed': True,
        'quoteOrderQtyMarketAllowed': True,
        'orderTypes': ['LIMIT', 'MARKET', 'LIMIT_MAKER'],
        'filters': [
            {
                'filterType': 'PRICE_FILTER',
                'minPrice': '0.01',
                'maxPrice': '500000',
                'tickSize': '0.01',
            },
            {'filterType': 'LOT_SIZE', 'minQty': '0.001', 'stepSize': '0.001', 'maxQty': '10'},
            {'filterType': 'MARKET_LOT_SIZE', 'stepSize': '0', 'maxQty': '5', 'minQty': '0'},
            {
                'filterType': 'NOTIONAL',
                'minNotional': '2',
                'applyMinToMarket': True,
                'maxNotional': '10000',
                'applyMaxToMarket': False,
            },
        ],
    },
    'bybit': {
        'symbol': 'BTCUSDT',
        'baseCoin': 'BTC',
        'quoteCoin': 'USDT',
        'status': 'Trading',
        'lotSizeFilter': {
            'basePrecision': '0.001',
            'quotePrecision': '0.01',
            'minOrderAmt': '2',
            'maxLimitOrderQty': '10',
            'maxMarketOrderQty': '5',
            'postOnlyMaxLimitOrderSize': '50',
        },
        'priceFilter': {'tickSize': '0.01'},
    },
    'bitget': {
        'symbol': 'BTCUSDT',
        'status': 'online',
        'baseCoin': 'BTC',
        'quoteCoin': 'USDT',
        'pricePrecision': '2',
        'quantityPrecision': '3',
        'quotePrecision': '2',
        'minTradeUSDT': '2',
    },
    'gate': {
        'id': 'BTC_USDT',
        'type': 'normal',
        'base': 'BTC',
        'quote': 'USDT',
        'trade_status': 'tradable',
        'precision': 2,
        'amount_precision': 3,
        'min_quote_amount': '2',
        'min_base_amount': '0.001',
        'max_base_amount': '10',
        'market_order_max_stock': '5',
        'market_order_max_money': '10000',
    },
}


def okx(*items: Row) -> Row:
    return {'code': '0', 'data': list(items)}


def bypage(*items: Row) -> Row:
    return bybit({'category': 'spot', 'list': list(items)})


def catalog(v: str, *items: Row, single: bool = True) -> object:
    return {
        'okx': okx(*items),
        'binance': {'symbols': list(items)},
        'bitget': bitget(list(items)),
        'gate': items[0] if single else list(items),
        'bybit': bypage(*items),
    }[v]


def product(v: str) -> object:
    return catalog(v, SPECS[v])


def prefix(v: str) -> str:
    return f'--venue {v} --product spot '


def place(v: str) -> str:
    return (
        prefix(v)
        + f'trade place-order --symbol {SYMBOLS[v]} --quantity 0.5 --unit base --order-type limit --side buy --price 100'
    )


def tick(v: str) -> object:
    return {
        'okx': okx({'instType': 'SPOT', 'instId': SYMBOLS[v], 'last': '100'}),
        'binance': {'symbol': 'BTCUSDT', 'lastPrice': '100'},
        'bybit': bypage({'symbol': 'BTCUSDT', 'lastPrice': '100'}),
        'gate': [{'currency_pair': 'BTC_USDT', 'last': '100'}],
        'bitget': bitget([{'symbol': 'BTCUSDT', 'lastPr': '100'}]),
    }[v]


def bars(v: str) -> object:
    series = ['1760000000000', '100', '102', '99', '101', '3', '302']
    return {
        'okx': okx_bars(series),
        'binance': [series[:6] + [1760000000001, '302']],
        'bybit': bybit({'category': 'spot', 'symbol': 'BTCUSDT', 'list': [series]}),
        'gate': [['1760000000', '302', '101', '102', '99', '100', '3', 'true']],
        'bitget': bitget([series]),
    }[v]


def okx_bars(series: list[str]) -> Row:
    return {'code': '0', 'data': [series + ['302', '1']]}


def record(v: str, *, client: str | None = None) -> Row:
    symbol = SYMBOLS[v]
    cid = client or NATIVE[v]
    examples: dict[str, Row] = {
        'okx': {
            'instType': 'SPOT',
            'tdMode': 'cash',
            'instId': symbol,
            'ordId': '123',
            'clOrdId': cid,
            'state': 'live',
            'sz': '0.5',
            'ordType': 'limit',
            'accFillSz': '0',
            'px': '100',
        },
        'binance': {
            'symbol': symbol,
            'orderId': 123,
            'clientOrderId': cid,
            'orderListId': -1,
            'status': 'NEW',
            'origQty': '0.5',
            'executedQty': '0',
            'type': 'LIMIT',
            'timeInForce': 'GTC',
            'price': '100',
            'side': 'BUY',
        },
        'bitget': {
            'symbol': symbol.lower(),
            'orderId': '123',
            'clientOid': cid,
            'status': 'live',
            'orderType': 'limit',
            'side': 'buy',
            'size': '0.5',
            'baseVolume': '0',
            'price': '100',
        },
        'bybit': {
            'symbol': symbol,
            'orderId': '123',
            'orderLinkId': cid,
            'orderStatus': 'New',
            'orderType': 'Limit',
            'side': 'Buy',
            'isLeverage': '0',
            'qty': '0.5',
            'cumExecQty': '0',
            'price': '100',
        },
        'gate': {
            'currency_pair': symbol,
            'account': 'spot',
            'id': '123',
            'text': cid,
            'type': 'limit',
            'amount': '0.5',
            'time_in_force': 'gtc',
            'side': 'buy',
            'status': 'open',
            'price': '100',
            'filled_amount': '0',
        },
    }
    return examples[v]


def listing(v: str, item: Row, *, detail: bool = False) -> object:
    full = item | {'uid': 'sensitive', 'apiKey': 'sensitive'}
    return {'okx': okx(full), 'bybit': bypage(full), 'bitget': bitget([full])}.get(
        v, full if detail else [full]
    )


def ack(v: str, *, client: str | None = None, cancel: bool = False) -> object:
    item = record(v, client=client)
    cid = client or NATIVE[v]
    return {
        'okx': okx({'ordId': '123', 'clOrdId': cid, 'sCode': '0'}),
        'binance': item | ({'status': 'CANCELED'} if cancel else {}),
        'gate': item | ({'status': 'cancelled'} if cancel else {}),
        'bitget': bitget({'orderId': '123', 'clientOid': cid}),
        'bybit': bybit({'orderId': '123', 'orderLinkId': cid}),
    }[v]


def balance(v: str) -> object:
    item = {'uid': 'sensitive', 'apiKey': 'sensitive'}
    return {
        'okx': okx({'details': [item | {'ccy': 'BTC', 'availBal': '1'}]}),
        'binance': {
            'accountType': 'SPOT',
            'balances': [item | {'asset': 'BTC', 'free': '1', 'locked': '0'}],
        },
        'bybit': bybit(
            {
                'list': [
                    {
                        'accountType': 'UNIFIED',
                        'coin': [item | {'coin': 'BTC', 'walletBalance': '1', 'locked': '0'}],
                    }
                ]
            }
        ),
        'bitget': bitget([item | {'coin': 'btc', 'available': '1'}]),
        'gate': [item | {'currency': 'BTC', 'available': '1'}],
    }[v]


def fills(v: str) -> object:
    examples: dict[str, Row] = {
        'okx': {
            'instType': 'SPOT',
            'instId': 'BTC-USDT',
            'tradeId': '1',
            'ordId': '123',
            'side': 'buy',
            'fillPx': '100',
            'fillSz': '0.25',
        },
        'binance': {
            'symbol': 'BTCUSDT',
            'orderId': 123,
            'id': 1,
            'price': '100',
            'qty': '0.25',
            'isBuyer': True,
        },
        'bybit': {
            'symbol': 'BTCUSDT',
            'orderId': '123',
            'execId': 'fill-1',
            'execPrice': '100',
            'execQty': '0.25',
            'side': 'Buy',
        },
        'bitget': {
            'symbol': 'BTCUSDT',
            'orderId': '123',
            'tradeId': '1',
            'priceAvg': '100',
            'size': '0.25',
            'side': 'buy',
        },
        'gate': {
            'currency_pair': 'BTC_USDT',
            'order_id': '123',
            'id': '1',
            'price': '100',
            'amount': '0.25',
            'side': 'buy',
        },
    }
    return listing(v, examples[v])
