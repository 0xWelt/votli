"""HyperCore perpetual slots, spot pair indices and token indices are separate namespaces."""

import re
from typing import Literal

from pydantic import Field

from votli.core import models as m
from votli.core.rest import fields, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.hyperliquid.client import info
from votli.products.market.book import snapshot


BOOK_DEPTH = 20


class GetInstruments(m.Request):
    """List markets by base or native coin. Keep the exact symbol for requests."""

    base: str | None = Field(default=None, min_length=1, max_length=64)
    search: str | None = Field(default=None, min_length=1, max_length=64)


class GetFundingRate(m.Symbol):
    """Current native funding rate for a perpetual."""


class Instrument(m.Pair):
    venue: str = 'hyperliquid'
    asset_id: int = Field(ge=0)
    size_decimals: int = Field(ge=0)
    max_price_decimals: int = Field(ge=0)
    price_significant_figures: int = 5
    integer_prices: bool = True
    quantity_unit: Literal['base'] = 'base'
    pair_index: int | None = None
    base_token: int | None = None
    quote_token: int | None = None
    delisted: bool = False
    settle: Literal['USDC'] | None = None


def uint(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError('Expected an unsigned Hyperliquid integer')
    return value


def perpetual(entry: Row, index: int) -> Instrument:
    name = text(entry.get('name'))
    places = uint(entry.get('szDecimals'))
    delisted = entry.get('isDelisted', False)
    if type(delisted) is not bool:
        raise ValueError('Invalid delisting flag')
    if index >= 10000 or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', name):
        raise ValueError('Invalid native perpetual')
    return Instrument(
        product='usdc_perpetual',
        settle='USDC',
        symbol=name,
        base=name,
        quote='USDC',
        asset_id=index,
        size_decimals=places,
        max_price_decimals=6 - places,
        delisted=delisted,
    )


def spot(entry: Row, tokens: dict[int, Row]) -> Instrument:
    index = uint(entry.get('index'))
    name = text(entry.get('name'))
    if name != ('PURR/USDC' if index == 0 else f'@{index}') or index >= 90000:
        raise ValueError('Inconsistent spot pair index')
    pair = entry.get('tokens')
    if not isinstance(pair, list) or len(pair) != 2:
        raise ValueError('Expected two spot tokens')
    base, quote = map(uint, pair)
    if base == quote or base not in tokens or quote not in tokens:
        raise ValueError('Unresolved spot token')
    places = uint(tokens[base].get('szDecimals'))
    lhs = text(tokens[base].get('name'))
    rhs = text(tokens[quote].get('name'))
    if not index and (lhs, rhs) != ('PURR', 'USDC'):
        raise ValueError('Incorrect canonical pair')
    return Instrument(
        product='spot',
        symbol=name,
        base=lhs,
        quote=rhs,
        asset_id=10000 + index,
        pair_index=index,
        base_token=base,
        quote_token=quote,
        size_decimals=places,
        max_price_decimals=8 - places,
    )


def catalog(meta: Row, *, cash: bool) -> dict[str, Instrument]:
    tokens = {}
    if cash:
        for token in rows(meta.get('tokens')):
            key = uint(token.get('index'))
            if key in tokens:
                raise ValueError('Duplicate token index')
            tokens[key] = token
    elif uint(meta.get('collateralToken')) != 0:
        raise ValueError('Expected native USDC collateral')
    result = {}
    for index, entry in enumerate(rows(meta.get('universe'))):
        item = spot(entry, tokens) if cash else perpetual(entry, index)
        if item.symbol in result:
            raise ValueError('Duplicate native coin')
        result[item.symbol] = item
    return result


def resolve(markets: dict[str, Instrument], symbol: str) -> Instrument:
    if symbol not in markets:
        raise ValueError('Unknown native coin for this product')
    return markets[symbol]


async def instruments(*, cash: bool) -> dict[str, Instrument]:
    return catalog(row(await info('spotMeta' if cash else 'meta')), cash=cash)


async def context(symbol: str, *, cash: bool) -> Row:
    raw = await info('spotMetaAndAssetCtxs' if cash else 'metaAndAssetCtxs')
    if not isinstance(raw, list) or len(raw) != 2 or not isinstance(raw[1], list):
        raise ValueError('Invalid market contexts')
    markets = catalog(row(raw[0]), cash=cash)
    item = resolve(markets, symbol)
    if item.delisted:
        raise ValueError('Market is delisted')
    index = item.pair_index if cash else item.asset_id
    if index is None or index >= len(raw[1]) or (not cash and len(markets) != len(raw[1])):
        raise ValueError('Incomplete market contexts')
    data = row(raw[1][index])
    if data.get('coin', None if cash else symbol) != symbol:
        raise ValueError('Market context mismatch')
    return {'instId': symbol, 'assetId': item.asset_id, **asset_fields(data, cash=cash)}


def asset_fields(data: Row, *, cash: bool) -> Row:
    positive(data.get('markPx'))
    if data.get('midPx') is not None:
        positive(data['midPx'])
    if not cash:
        if 'funding' in data:
            number(text(data['funding']).removeprefix('-'))
        if 'openInterest' in data:
            number(data['openInterest'])
    names = 'markPx midPx prevDayPx dayNtlVlm dayBaseVlm'
    return fields(data, names if cash else names + ' funding openInterest oraclePx')


async def book(req: m.GetOrderBook, *, cash: bool) -> Row:
    if req.limit > BOOK_DEPTH:
        raise ValueError('Book depth exceeds 20')
    spec = resolve(await instruments(cash=cash), req.symbol)
    if spec.delisted:
        raise ValueError('Market is delisted')
    return await depth(req, spec.asset_id)


async def depth(req: m.GetOrderBook, asset_id: int) -> Row:
    if req.limit > BOOK_DEPTH:
        raise ValueError('Book depth exceeds 20')
    return parse_book(req, asset_id, row(await info('l2Book', coin=req.symbol)))


def parse_book(req: m.GetOrderBook, asset_id: int, data: Row) -> Row:
    levels = data.get('levels')
    if data.get('coin') != req.symbol or not isinstance(levels, list) or len(levels) != 2:
        raise ValueError('Wrong or incomplete native book')
    sides = []
    for values in levels:
        levels_side = rows(values)
        if len(levels_side) > BOOK_DEPTH:
            raise ValueError('Book exceeds native depth')
        sides.append([[x.get('px'), x.get('sz')] for x in levels_side[: req.limit]])
    return snapshot(req, sides[0], sides[1], data.get('time')) | {
        'assetId': asset_id,
        'quantityUnit': 'base',
    }
