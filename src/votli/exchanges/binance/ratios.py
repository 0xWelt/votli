"""Separate USDⓈ-M symbol observations from COIN-M pair and contract-type series."""

from typing import TYPE_CHECKING

from pydantic import Field

from votli.exchanges.binance import client as api
from votli.products.derivatives import models as dm
from votli.products.derivatives import ratios


if TYPE_CHECKING:
    from votli.core.values import Row


PERIODS = ('5m', '15m', '30m', '1h', '2h', '4h', '6h', '12h', '1d')


class CoinInstrument(dm.Instrument):
    contract_type: str = Field(exclude=True)


async def long_short(spec: dm.Instrument, sample: str, period: str, limit: int) -> Row:
    inverse = isinstance(spec, CoinInstrument)
    if inverse != spec.inverse:
        raise ValueError('Missing COIN-M contract type')
    params: Row = {'period': period, 'limit': limit}
    if isinstance(spec, CoinInstrument):
        endpoint = api.CM_RATIOS[sample]
        key, value = 'pair', spec.symbol.partition('_')[0]
        params['contract_type'] = spec.contract_type
    else:
        endpoint = api.RATIOS[sample]
        key, value = 'symbol', spec.symbol
    params[key] = value
    items = api.rows(await api.get(endpoint, None, **params))
    if len(items) > limit:
        raise ValueError('Too many Binance observations')
    data = []
    # The USD-M position feed labels its two position shares with account field names.
    name = 'Position' if inverse and sample == 'top-positions' else 'Account'
    for item in items:
        if item.get(key) != value or (
            isinstance(spec, CoinInstrument)
            and item.get('contractType', spec.contract_type) != spec.contract_type
        ):
            raise ValueError('Wrong Binance ratio market')
        data.append(
            ratios.point(item.get('timestamp'), item.get('longShortRatio'))
            | ratios.shares(item.get('long' + name), item.get('short' + name))
        )
    out = ratios.report(
        spec,
        sample,
        period,
        data,
        source=endpoint.path,
        scope='pair_contract_type' if inverse else 'symbol',
        cohort='all_traders' if sample == 'accounts' else 'top_20_percent_by_margin_balance',
    )
    if isinstance(spec, CoinInstrument):
        out.update(pair=value, contractType=spec.contract_type)
    return out
