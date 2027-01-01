"""Aster V3 archives. Each page has an independent nonce and external signature."""

from typing import Annotated, Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.rest import rows, text
from votli.core.values import Row, epoch_ms
from votli.exchanges.aster import client, market, read
from votli.exchanges.aster.auth import Auth, private


NativeId = Annotated[str, Field(pattern=r'^[1-9][0-9]{0,18}$')]
WEEK = 7 * 86_400_000


class Page(Auth, m.Archive):
    start_time: int | None = Field(default=None, description='Inclusive UTC milliseconds')
    end_time: int | None = Field(default=None, description='Exclusive UTC milliseconds')
    limit: int = Field(default=500, ge=1, le=1000)

    @model_validator(mode='after')
    def window(self) -> Self:
        if self.start_time is None and self.end_time is None:
            return self
        if not 0 < epoch_ms(self.end_time) - epoch_ms(self.start_time) <= WEEK:
            raise ValueError('Specify a positive UTC window of at most seven days')
        return self

    def params(self) -> Row:
        params: Row = {'symbol': self.symbol, 'limit': self.limit}
        if self.start_time is not None and self.end_time is not None:
            params.update(startTime=self.start_time, endTime=self.end_time - 1)
        return params


class GetOrderHistory(Page):
    """One signed page of V3 orders. Select an order ID or a time window of up to seven days."""

    kind = 'orders'
    order_id: NativeId | None = None

    @model_validator(mode='after')
    def selector(self) -> Self:
        if self.order_id and (int(self.order_id) >= 1 << 63 or self.start_time is not None):
            raise ValueError('Use one native order ID without time bounds')
        return self

    def params(self) -> Row:
        return super().params() | ({'orderId': self.order_id} if self.order_id else {})


class GetFillHistory(Page):
    """A signed V3 fill page. Use a trade cursor or time bounds. Futures order IDs stand alone."""

    kind = 'fills'
    order_id: NativeId | None = Field(default=None, description='Match this order only')
    from_id: str | None = Field(
        default=None, pattern=r'^(0|[1-9][0-9]{0,18})$', description='Starting trade ID'
    )

    @model_validator(mode='after')
    def selector(self) -> Self:
        if any(
            int(value) >= 1 << 63 for value in (self.from_id, self.order_id) if value is not None
        ):
            raise ValueError('Aster ID exceeds a signed long')
        if self.from_id is not None and self.start_time is not None:
            raise ValueError('Select a trade ID or time window')
        return self

    def params(self) -> Row:
        params = super().params()
        if self.order_id is not None:
            params['orderId'] = self.order_id
        if self.from_id is not None:
            params['fromId'] = self.from_id
        return params


async def fetch(req: Page, endpoint: str, *, cash: bool) -> list[Row]:
    await market.instrument(req.symbol, cash=cash)
    data = rows(await private(req, endpoint, cash=cash, **req.params()))
    if len(data) > req.limit:
        raise ValueError('Oversized Aster history page')
    for item in data:
        if (
            text(item.get('user', req.address)).lower() != req.address.lower()
            or text(item.get('signer', req.signer)).lower() != req.signer.lower()
        ):
            raise ValueError('Aster account scope mismatch')
        when = epoch_ms(item.get('time'))
        if (
            req.start_time is not None
            and req.end_time is not None
            and not req.start_time <= when < req.end_time
        ):
            raise ValueError('History row outside the requested window')
    return data


def report(req: Page, data: list[Row], endpoint: str, key: str, *, cash: bool) -> Row:
    if len({item[key] for item in data}) != len(data):
        raise ValueError('Duplicate Aster history ID')
    data.sort(key=lambda item: (epoch_ms(item['time']), int(text(item[key]))))
    return {
        'kind': req.kind,
        'source': client.prefix(cash=cash) + endpoint,
        'address': req.address,
        'signer': req.signer,
        'instId': req.symbol,
        'scope': 'signed_symbol_page',
        'nativeFilters': req.params(),
        'windowField': 'time',
        'startMs': req.start_time,
        'endMs': req.end_time,
        'quantityUnit': 'base',
        'possiblyTruncated': len(data) == req.limit,
        'count': len(data),
        'data': data,
    }


async def orders(req: GetOrderHistory, *, cash: bool) -> Row:
    data = []
    for raw in await fetch(req, 'allOrders', cash=cash):
        item = read.order(raw, req.symbol, cash=cash)
        if epoch_ms(item.get('updateTime')) < epoch_ms(item.get('time')):
            raise ValueError('Inconsistent Aster order timestamps')
        if not cash and req.order_id and int(text(item['orderId'])) < int(req.order_id):
            raise ValueError('Order precedes the requested ID')
        data.append(item)
    return report(req, data, 'allOrders', 'orderId', cash=cash) | {
        'warning': 'Spot order history excludes orders older than seven days.'
        if cash
        else 'Unfilled expired or cancelled orders older than seven days may be absent.',
    }


async def fills(req: GetFillHistory, *, cash: bool) -> Row:
    data = []
    for raw in await fetch(req, 'userTrades', cash=cash):
        if cash and raw.get('positionSide') is not None:
            raise ValueError('Unexpected futures fill in spot history')
        item = read.fill(raw, req.symbol, cash=cash)
        if req.order_id is not None and item['orderId'] != req.order_id:
            raise ValueError('Wrong Aster fill order')
        if req.from_id is not None and int(text(item['tradeId'])) < int(req.from_id):
            raise ValueError('Fill precedes the trade cursor')
        text(item.get('commissionAsset'))
        data.append(item)
    result = report(req, data, 'userTrades', 'tradeId', cash=cash)
    if req.start_time is None and not (req.order_id and not cash):
        result['warning'] = 'Without time bounds, the venue limits results to recent fills.'
    return result
