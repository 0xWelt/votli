"""Separate OKX asset-level exposure from a single option's volatility surface."""

from typing import TYPE_CHECKING

from votli.core.rest import one, signed_metric
from votli.core.values import Row, epoch_ms
from votli.exchanges.okx import client as api
from votli.products.derivatives import options


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


GREEKS = ('delta', 'gamma', 'vega', 'theta')


async def account(asset: str | None) -> Row:
    query = {'ccy': asset} if asset else {}
    items = await api.get(api.GREEKS, api.credentials(), **query)
    fields = tuple(name + basis for name in GREEKS for basis in ('BS', 'PA'))
    return {
        'source': api.GREEKS,
        'basis': {'BS': 'USD', 'PA': 'asset'},
        'data': options.account_greeks(items, asset, currency='ccy', fields=fields, stamp='ts'),
    }


async def summary(spec: dm.OptionInstrument) -> Row:
    series = options.series('okx', spec.symbol)
    items = await api.get(api.OPTION_SUMMARY, instFamily=series.family, expTime=series.date)
    item = one([i for i in items if i.get('instId') == spec.symbol])
    if (
        item.get('instType') != 'OPTION'
        or item.get('uly') != series.base + '-USD'
        or item.get('instFamily', series.family) != series.family
    ):
        raise ValueError('Unexpected option summary')
    metrics = {key: signed_metric(item.get(key)) for name in GREEKS for key in (name, name + 'BS')}
    if not any(value is not None for value in metrics.values()):
        raise ValueError('Missing option sensitivities')
    for key in ('markVol', 'bidVol', 'askVol', 'volLv', 'fwdPx', 'lever'):
        metrics[key] = signed_metric(item.get(key))
    return {
        'scope': 'instrument',
        'source': api.OPTION_SUMMARY,
        'data': [dict(metrics, timestamp=epoch_ms(item.get('ts')))],
    }
