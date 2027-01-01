"""Native entry points. Only registered paths can be imported by the factory."""

from functools import cache
from importlib import import_module
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, overload

from votli.core.errors import UnsupportedError


if TYPE_CHECKING:
    from votli.core.exchange import Exchange
    from votli.core.registry import ExchangeRegistry
    from votli.exchanges.aster.adapter import Aster
    from votli.exchanges.dydx.adapter import Dydx
    from votli.exchanges.forecastex.adapter import ForecastEx
    from votli.exchanges.gate.options import GateOptions
    from votli.exchanges.hyperliquid.adapter import Hyperliquid
    from votli.exchanges.hyperliquid.prediction import HyperliquidOutcomes
    from votli.exchanges.kalshi.adapter import Kalshi
    from votli.exchanges.limitless.adapter import Limitless
    from votli.exchanges.opinion.adapter import Opinion
    from votli.exchanges.polymarket.adapter import Polymarket
    from votli.exchanges.uniswap.adapter import Uniswap
    from votli.products.derivatives.base import Account, Derivative
    from votli.products.derivatives.options import Options
    from votli.products.spot.base import Spot


# Registration order sets the display order. Operation support comes from the adapter.
_ENTRIES = (
    ('usdt_perpetual', 'okx.adapter.OKX'),
    ('usdt_perpetual', 'binance.adapter.Binance'),
    ('usdt_perpetual', 'bybit.adapter.Bybit'),
    ('usdt_perpetual', 'bitget.adapter.Bitget'),
    ('usdt_perpetual', 'gate.adapter.Gate'),
    ('usdt_perpetual', 'mexc.adapter.MEXC'),
    ('usdt_perpetual', 'kucoin.adapter.KuCoin'),
    ('usdt_perpetual', 'htx.adapter.HTX'),
    ('spot', 'okx.spot.OKXSpot'),
    ('spot', 'binance.spot.BinanceSpot'),
    ('spot', 'bybit.spot.BybitSpot'),
    ('spot', 'bitget.spot.BitgetSpot'),
    ('spot', 'gate.spot.GateSpot'),
    ('spot', 'mexc.spot.MEXCSpot'),
    ('spot', 'kucoin.spot.KuCoinSpot'),
    ('spot', 'htx.spot.HTXSpot'),
    ('spot', 'coinbase.spot.CoinbaseSpot'),
    ('spot', 'kraken.spot.KrakenSpot'),
    ('usdc_perpetual', 'binance.adapter.BinanceUSDC'),
    ('usdc_perpetual', 'bybit.adapter.BybitUSDC'),
    ('usdc_perpetual', 'bitget.adapter.BitgetUSDC'),
    ('usdc_perpetual', 'mexc.adapter.MEXCUSDC'),
    ('usdc_perpetual', 'kucoin.adapter.KuCoinUSDC'),
    ('coin_perpetual', 'okx.adapter.OKXInverse'),
    ('coin_perpetual', 'bybit.adapter.BybitInverse'),
    ('coin_perpetual', 'mexc.adapter.MEXCInverse'),
    ('coin_perpetual', 'kucoin.adapter.KuCoinInverse'),
    ('coin_perpetual', 'gate.adapter.GateInverse'),
    ('coin_perpetual', 'binance.coin.BinanceInverse'),
    ('coin_perpetual', 'htx.coin.HTXInverse'),
    ('coin_futures', 'okx.adapter.OKXFutures'),
    ('coin_futures', 'bybit.adapter.BybitCoinFutures'),
    ('coin_futures', 'kucoin.adapter.KuCoinFutures'),
    ('coin_futures', 'binance.coin.BinanceCoinFutures'),
    ('coin_futures', 'htx.coin.HTXCoinFutures'),
    ('usdt_futures', 'bybit.adapter.BybitFutures'),
    ('usdt_futures', 'binance.adapter.BinanceFutures'),
    ('usdt_futures', 'htx.adapter.HTXFutures'),
    ('usdt_futures', 'gate.adapter.GateFutures'),
    ('usd_futures', 'okx.usd.OKXUSD'),
    ('usd_perpetual', 'kraken.futures.KrakenPerpetual'),
    ('usd_futures', 'kraken.futures.KrakenFutures'),
    ('usd_futures', 'coinbase.futures.CoinbaseFutures'),
    ('option', 'okx.options.OKXOptions'),
    ('option', 'bybit.options.BybitOptions'),
    ('option', 'binance.options.BinanceOptions'),
    ('option', 'gate.options.GateOptions'),
    ('usdc_perpetual', 'hyperliquid.adapter.Hyperliquid'),
    ('spot', 'hyperliquid.adapter.HyperliquidSpot'),
    ('usdt_perpetual', 'aster.adapter.Aster'),
    ('usdc_perpetual', 'aster.adapter.AsterUSDC'),
    ('spot', 'aster.adapter.AsterSpot'),
    ('usdc_perpetual', 'dydx.adapter.Dydx'),
    ('swap', 'uniswap.adapter.Uniswap'),
    ('prediction', 'polymarket.adapter.Polymarket'),
    ('prediction', 'kalshi.adapter.Kalshi'),
    ('prediction', 'hyperliquid.prediction.HyperliquidOutcomes'),
    ('prediction', 'limitless.adapter.Limitless'),
    ('prediction', 'opinion.adapter.Opinion'),
    ('prediction', 'forecastex.adapter.ForecastEx'),
)


def _index() -> MappingProxyType[tuple[str, str], str]:
    targets: dict[tuple[str, str], str] = {}
    for product, path in _ENTRIES:
        name = path.partition('.')[0]
        if (name, product) in targets:
            raise ValueError(f'Duplicate exchange route: {name}/{product}')
        targets[name, product] = path
    return MappingProxyType(targets)


_TARGETS = _index()
ALL_VENUES = tuple(dict.fromkeys(name for name, _ in _TARGETS))
PRODUCT_NAMES = tuple(dict.fromkeys(product for _, product in _TARGETS))


def routes(name: str) -> tuple[str, ...]:
    return tuple(product for product in PRODUCT_NAMES if (name, product) in _TARGETS)


def venues_for(product: str) -> tuple[str, ...]:
    return tuple(name for name, key in _TARGETS if key == product)


@cache
def adapter_for(name: str, product: str) -> type[Exchange]:
    try:
        target = _TARGETS[name, product]
    except KeyError:
        raise UnsupportedError('Unknown venue or product', capability='product') from None

    from votli.core.registry import validate_adapter

    module, _, attr = target.rpartition('.')
    adapter = getattr(import_module('votli.exchanges.' + module), attr)
    validate_adapter(adapter)
    if (adapter.name, adapter.product) != (name, product):
        raise ValueError(f'Mismatched exchange route: {name}/{product}')
    return adapter


@cache
def catalog() -> ExchangeRegistry:
    """Check cross-venue consistency when the complete operation catalog is needed."""
    from votli.core.registry import ExchangeRegistry

    return ExchangeRegistry(*(adapter_for(*key) for key in _TARGETS))


type DerivativeVenue = Literal[
    'okx', 'binance', 'bybit', 'bitget', 'gate', 'mexc', 'kucoin', 'htx', 'kraken', 'coinbase'
]
type CashVenue = Literal[
    'okx', 'binance', 'bybit', 'bitget', 'gate', 'mexc', 'kucoin', 'htx', 'coinbase', 'kraken'
]


@overload
def create_exchange(
    name: Literal['forecastex'], *, product: Literal['prediction']
) -> ForecastEx: ...


@overload
def create_exchange(name: Literal['opinion'], *, product: Literal['prediction']) -> Opinion: ...


@overload
def create_exchange(name: Literal['limitless'], *, product: Literal['prediction']) -> Limitless: ...


@overload
def create_exchange(name: Literal['kalshi'], *, product: Literal['prediction']) -> Kalshi: ...


@overload
def create_exchange(
    name: Literal['polymarket'], *, product: Literal['prediction']
) -> Polymarket: ...


@overload
def create_exchange(name: Literal['uniswap'], *, product: Literal['swap']) -> Uniswap: ...


@overload
def create_exchange(name: Literal['dydx'], *, product: Literal['usdc_perpetual']) -> Dydx: ...


@overload
def create_exchange(
    name: Literal['aster'],
    *,
    product: Literal['spot', 'usdt_perpetual', 'usdc_perpetual'] = 'usdt_perpetual',
) -> Aster: ...


@overload
def create_exchange(
    name: Literal['hyperliquid'], *, product: Literal['prediction']
) -> HyperliquidOutcomes: ...


@overload
def create_exchange(
    name: Literal['hyperliquid'], *, product: Literal['spot', 'usdc_perpetual']
) -> Hyperliquid: ...


@overload
def create_exchange(name: CashVenue, *, product: Literal['spot']) -> Spot: ...


@overload
def create_exchange(name: Literal['gate'], *, product: Literal['option']) -> GateOptions: ...


@overload
def create_exchange(
    name: Literal['okx', 'bybit', 'binance'], *, product: Literal['option']
) -> Options: ...


@overload
def create_exchange(
    name: DerivativeVenue,
    *,
    product: Literal[
        'usdt_perpetual',
        'usdc_perpetual',
        'coin_perpetual',
        'coin_futures',
        'usdt_futures',
        'usd_futures',
        'usd_perpetual',
    ] = 'usdt_perpetual',
) -> Derivative[Account]: ...


@overload
def create_exchange(name: str, *, product: str = 'usdt_perpetual') -> Exchange: ...


def create_exchange(name: str, *, product: str = 'usdt_perpetual') -> Exchange:
    return adapter_for(name, product)()
