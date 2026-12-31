"""Separate spot commission components and the native USD-M schedule."""

from typing import TYPE_CHECKING

from votli.cex.binance import client as api
from votli.cex.fees import rate, rates, schedule
from votli.cex.rest import credential, identifier, text
from votli.envfile import BinanceAuth


if TYPE_CHECKING:
    from votli.cex.common import Row


def component(raw: object) -> Row:
    group = api.row(raw)
    return rates(
        group.get('maker'),
        group.get('taker'),
        buyer=rate(group.get('buyer')),
        seller=rate(group.get('seller')),
    )


async def fees(symbol: str, *, spot: bool) -> Row:
    auth = BinanceAuth(*credential('binance'))
    item = api.row(
        await api.get(
            api.SPOT_FEES if spot else api.CM_FEES if 'USD_' in symbol else api.FEES,
            auth,
            symbol=symbol,
        ),
        symbol,
    )
    if not spot:
        return schedule(
            symbol,
            [
                rates(
                    item.get('makerCommissionRate'),
                    item.get('takerCommissionRate'),
                    rpiMaker=item.get('rpiCommissionRate'),
                )
            ],
        )
    entry = component(item.get('standardCommission'))
    for field in ('specialCommission', 'taxCommission'):
        if field in item:
            entry[field] = component(item[field])
    if 'discount' in item:
        discount = api.row(item['discount'])
        flags = ('enabledForAccount', 'enabledForSymbol')
        if any(type(discount.get(k)) is not bool for k in flags):
            raise ValueError('Invalid commission discount flags')
        entry['discount'] = {
            **{k: discount[k] for k in flags},
            'discountAsset': identifier(text(discount.get('discountAsset'))),
            'discount': rate(discount.get('discount')),
        }
    return schedule(symbol, [entry])
