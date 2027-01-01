"""Anonymous product checks. Never use precision digits as a trading increment."""

import re
import time

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.values import Row, number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance.fields import milliseconds, token
from votli.products.market.book import snapshot
from votli.products.market.candles import arrays
from votli.products.market.expiry import calendar, expiry
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.market.prints import report, trade
from votli.products.market.windows import inclusive


CATEGORIES = {
    'PERPETUAL': ('COIN', 'INDEX'),
    # This is the exact contractType published by exchangeInfo.
    'TRADIFI_PERPETUAL': (
        'EQUITY',
        'HK_EQUITY',
        'KR_EQUITY',
        'TW_EQUITY',
        'CN_EQUITY',
        'COMMODITY',
        'FX',
        'PREMARKET',
    ),
}


QUARTERLY = ('CURRENT_QUARTER', 'NEXT_QUARTER')


def delivery_symbol(symbol: str, *, inverse: bool = False) -> str:
    quote = 'USD' if inverse else 'USDT'
    if not re.fullmatch('[A-Z0-9]{1,24}' + quote + '_[0-9]{6}', symbol):
        raise ValueError('Expected a native Binance delivery symbol')
    calendar(symbol[-6:])
    return symbol


async def product(symbol: str) -> Row:
    products = await instruments()
    matches = [p for p in products if p.get('symbol') == symbol]
    if len(matches) != 1:
        raise UnsupportedError('找不到唯一的 Binance 合约')
    p = matches[0]
    return validate_product(symbol, p)


async def instruments() -> list[Row]:
    return api.rows(api.row(await api.get(api.INFO)).get('symbols'))


def validate_product(symbol: str, p: Row) -> Row:
    underlying = p.get('underlyingType')
    category = p.get('contractType')
    pair, _, date = symbol.partition('_')
    if date:
        delivery_symbol(symbol)
        expiry(p.get('deliveryDate'), date)
        valid = category in QUARTERLY and underlying == 'COIN'
    else:
        valid = isinstance(category, str) and underlying in CATEGORIES.get(category, ())
    now = time.time_ns() // 1_000_000
    if (
        not valid
        or p.get('pair') != pair
        or p.get('baseAsset') != pair[:-4]
        or pair[-4:] not in ('USDT', 'USDC')
        or p.get('marginAsset') != pair[-4:]
        or p.get('quoteAsset') != pair[-4:]
        or p.get('status') != 'TRADING'
        or not milliseconds(p.get('onboardDate')) <= now < milliseconds(p.get('deliveryDate'))
    ):
        raise UnsupportedError('Binance 合约身份、交易状态或有效期不符')
    return p


async def quote(symbol: str, endpoint: api.Endpoint) -> Row:
    data = api.row((await api.get(endpoint, symbol=symbol)), symbol)
    stamp = milliseconds(data.get('time'))
    if abs(time.time_ns() // 1_000_000 - stamp) > 10_000:
        raise ValueError('Binance 报价超出 10 秒时效')
    return data


async def ticker(symbol: str) -> Row:
    (await product(symbol))
    price = await quote(symbol, api.PRICE)
    book = await quote(symbol, api.BOOK)
    positive(price.get('price'))
    if positive(book.get('bidPrice')) >= positive(book.get('askPrice')):
        raise ValueError('Binance 盘口买卖价异常')
    return {
        'last': price['price'],
        'ts': str(price['time']),
        'bidPx': book['bidPrice'],
        'askPx': book['askPrice'],
        'bookTs': str(book['time']),
    }


def rules(p: Row, action: str) -> Row:
    terms: Row = {
        k: p[k]
        for k in ('baseAsset', 'contractType', 'underlyingType', 'onboardDate', 'deliveryDate')
    }
    if action in ('cancel', 'cancel-algo'):
        return terms
    filters: dict[str, Row] = {}
    for row in api.rows(p.get('filters')):
        name = token(row.get('filterType'))
        if name in filters:
            raise ValueError('Binance 返回重复过滤器')
        filters[name] = row
    for key in ('orderTypes', 'timeInForce'):
        values = p.get(key)
        if not isinstance(values, list) or not values:
            raise ValueError('Binance 缺少产品委托能力')
        terms[key] = sorted({token(v) for v in values})
    populate_limits(terms, filters)
    return terms


def populate_limits(terms: Row, filters: dict[str, Row]) -> None:
    price = filters.get('PRICE_FILTER', {})
    lot = filters.get('LOT_SIZE', {})
    for key, source in (
        ('minPrice', price),
        ('maxPrice', price),
        ('tickSize', price),
        ('minQty', lot),
        ('maxQty', lot),
        ('stepSize', lot),
    ):
        if source is lot:
            positive(source.get(key))
        else:
            number(source.get(key))
        terms[key] = source[key]
    for name, field in (
        ('MIN_NOTIONAL', 'notional'),
        ('PERCENT_PRICE', 'multiplierUp'),
        ('PERCENT_PRICE', 'multiplierDown'),
    ):
        if name not in filters and name == 'PERCENT_PRICE':
            continue
        raw = filters.get(name, {})
        positive(raw.get(field))
        terms[field] = raw[field]
    if 'multiplierUp' in terms and not positive(terms['multiplierDown']) <= 1 <= positive(
        terms['multiplierUp']
    ):
        raise ValueError('Binance 标记价范围异常')
    if 'MARKET_LOT_SIZE' in filters:
        for k in ('minQty', 'maxQty', 'stepSize'):
            value = filters['MARKET_LOT_SIZE'].get(k)
            positive(value)
            terms['market_' + k] = value
    if 'POSITION_RISK_CONTROL' in filters:
        control = filters['POSITION_RISK_CONTROL'].get('positionControlSide')
        if control not in ('NONE', 'BOTH', 'LONG', 'SHORT'):
            raise ValueError('Binance 开仓限制无法核实')
        terms['positionControlSide'] = control


def grid(value: object, lo: object, hi: object, step: object) -> None:
    actual = positive(value)
    low, high, inc = number(lo), number(hi), number(step)
    if actual < low or (high and actual > high) or (inc and (actual - low) % inc):
        raise ValueError('报价或数量超出 Binance 限值或未对齐步长')


def check_quantity(qty: object, terms: Row, *, market: bool) -> None:
    for prefix in ('', 'market_') if market else ('',):
        if prefix + 'stepSize' not in terms:
            raise UnsupportedError('缺少 Binance 市价数量规格')
        grid(qty, terms[prefix + 'minQty'], terms[prefix + 'maxQty'], terms[prefix + 'stepSize'])


def check_item(item: Row, terms: Row, action: str, mark: object = None) -> None:
    opening = action in ('open', 'batch', 'amend')
    kind = str(item.get('nativeType', item.get('ordType', 'limit'))).upper()
    types = terms['orderTypes']
    tif = terms['timeInForce']
    if not isinstance(types, list) or kind not in types:
        raise UnsupportedError('Binance 未列出该委托类型')
    policy = item.get('timeInForce', 'GTC')
    if kind == 'LIMIT' and (not isinstance(tif, list) or policy not in tif):
        raise UnsupportedError(f'Binance 未列出 {policy}')
    market = kind != 'LIMIT'
    if market and 'MARKET' not in types:
        raise UnsupportedError('Binance 未列出市价单能力')
    control = terms.get('positionControlSide', 'NONE')
    if opening and (
        control == 'BOTH'
        or (
            'posSide' in item
            and control
            == (
                ('LONG' if item.get('side') == 'buy' else 'SHORT')
                if item['posSide'] == 'net'
                else str(item['posSide']).upper()
            )
        )
    ):
        raise UnsupportedError('当前方向受交易所开仓限制')
    size = item.get('newSz', item.get('sz'))
    px = item.get('newPx', item.get('px'))
    if 'priceMatch' in item:
        px = terms['priceMatchReference']
    if size is not None:
        check_quantity(size, terms, market=market)
    for value in (px, item.get('tpTriggerPx'), item.get('slTriggerPx')):
        if value is not None:
            grid(value, terms['minPrice'], terms['maxPrice'], terms['tickSize'])
    reference = mark if market else px
    if (
        opening
        and reference is not None
        and size is not None
        and positive(size) * positive(reference) < positive(terms['notional'])
    ):
        raise ValueError('开仓低于最小名义金额')
    if px is not None and 'multiplierUp' in terms and 'side' in item:
        ref = positive(mark)
        if (item['side'] == 'buy' and positive(px) > ref * positive(terms['multiplierUp'])) or (
            item['side'] == 'sell' and positive(px) < ref * positive(terms['multiplierDown'])
        ):
            raise ValueError('限价超出 Binance 标记价允许范围')


async def trigger_reference(symbol: str, item: Row) -> Row:
    tp = 'tpTriggerPx' in item
    leg = 'tp' if tp else 'sl'
    mark = item[leg + 'TriggerPxType'] == 'mark'
    data = await quote(symbol, api.MARK if mark else api.PRICE)
    current = data.get('markPrice' if mark else 'price')
    trigger = positive(item[leg + 'TriggerPx'])
    above = (item['side'] == 'sell') == tp
    if (above and trigger <= positive(current)) or (not above and trigger >= positive(current)):
        raise ValueError('Binance 行情已触及或越过触发价')
    return {'triggerReference': current, 'quoteTime': data['time']}


async def match_reference(symbol: str, item: Row) -> Row:
    mode, _, level = str(item['priceMatch']).partition('_')
    depth = int(level or '1')
    use_asks = (mode == 'OPPONENT') == (item['side'] == 'buy')
    data = await book(m.GetOrderBook(symbol=symbol, limit=max(5, depth)))
    stamp = milliseconds(data.get('timestamp'))
    if 'warning' in data or abs(time.time_ns() // 1_000_000 - stamp) > 10_000:
        raise ValueError('Binance 盘口异常或过期')
    levels = api.rows(data['asks' if use_asks else 'bids'])
    if len(levels) < depth:
        raise ValueError('Binance 指定档位深度不足')
    return {'priceMatchReference': levels[depth - 1]['price'], 'bookTime': stamp}


async def check(symbol: str, action: str, items: list[Row]) -> Row:
    terms = rules((await product(symbol)), action)
    if action in ('cancel', 'cancel-algo'):
        return terms
    if 'priceMatch' in items[0]:
        terms.update(await match_reference(symbol, items[0]))
    if action == 'protect':
        terms.update(await trigger_reference(symbol, items[0]))
    elif (action == 'open' and items[0]['ordType'] == 'market') or (
        'multiplierUp' in terms and any('px' in i or 'priceMatch' in i for i in items)
    ):
        data = await quote(symbol, api.MARK)
        positive(data.get('markPrice'))
        terms.update(markPrice=data['markPrice'], quoteTime=data['time'])
    for item in items:
        check_item(item, terms, action, terms.get('markPrice'))
    return terms


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    item = api.row(await api.get(api.MARK, symbol=symbol), symbol)
    return item.get('indexPrice' if index else 'markPrice'), item.get('time')


INTERVALS = {
    v: v
    for v in ('1m', '3m', '5m', '15m', '30m', '1h', '2h', '4h', '6h', '8h', '12h', '1d', '3d', '1w')
}


async def candles(req: m.GetCandles) -> list[Row]:
    symbol, interval, limit = req.symbol, req.interval, req.limit
    return arrays(
        await api.get(
            api.CANDLES,
            None,
            symbol=symbol,
            interval=INTERVALS[interval],
            limit=limit,
            **inclusive(req, 'start_time', 'end_time'),
        ),
        quote_at=7,
    )


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    if isinstance(req, m.GetFundingRate):
        i = api.row(await api.get(api.MARK, symbol=symbol), symbol)
        return [
            entry(
                i.get('lastFundingRate'), i.get('nextFundingTime'), 'lastFundingRate', kind='latest'
            )
        ]
    data = api.rows(
        await api.get(
            api.FUNDING,
            None,
            symbol=symbol,
            limit=req.limit,
            **inclusive(req, 'start_time', 'end_time'),
        ),
        symbol,
    )
    return [entry(i.get('fundingRate'), i.get('fundingTime'), 'fundingRate') for i in data]


async def book(req: m.GetOrderBook, *, spot: bool = False, coin: bool = False) -> Row:
    data = api.row(
        await api.get(
            api.SPOT_DEPTH if spot else api.CM_DEPTH if coin else api.DEPTH,
            symbol=req.symbol,
            limit=req.limit,
        )
    )
    return snapshot(
        req, data.get('bids'), data.get('asks'), data.get('E'), data.get('lastUpdateId')
    )


async def trades(req: m.GetRecentTrades, *, spot: bool = False, coin: bool = False) -> Row:
    data = api.rows(
        await api.get(
            api.SPOT_TRADES if spot else api.CM_TRADES if coin else api.PUBLIC_TRADES,
            symbol=req.symbol,
            limit=req.limit,
        )
    )
    result = []
    for i in data:
        maker = i.get('isBuyerMaker')
        if type(maker) is not bool:
            raise ValueError('Missing buyer maker flag')
        result.append(
            trade(
                req,
                i.get('symbol', req.symbol),
                i.get('id'),
                i.get('price'),
                i.get('qty'),
                'sell' if maker else 'buy',
                i.get('time'),
            )
        )
    return report(req, result)


async def interest(symbol: str) -> Row:
    item = api.row(await api.get(api.OPEN_INTEREST, symbol=symbol), symbol)
    return observation(symbol, item.get('symbol'), item.get('openInterest'), item.get('time'))
