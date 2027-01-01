"""CEX network and credential scopes. Signing stays with each native client."""

from votli.core.transport import Network


_SHARED = {
    'okx': 'openapi.okx.com',
    'binance': 'api.binance.com',
    'bybit': 'api.bybit.com',
    'gate': 'api.gateio.ws',
    'bitget': 'api.bitget.com',
    'mexc': 'api.mexc.com',
    'kucoin': 'api.kucoin.com',
    'htx': 'api.huobi.pro',
    'coinbase': 'api.coinbase.com',
    'kraken': 'api.kraken.com',
}


def network(venue: str, product: str) -> Network:
    # Some derivatives consult key permissions at the shared account origin.
    hosts = {_SHARED[venue]}
    if product != 'spot':
        if venue == 'binance':
            if product == 'option':
                hosts.add('eapi.binance.com')
            elif product in ('coin_perpetual', 'coin_futures'):
                hosts.add('dapi.binance.com')
            else:
                hosts.add('fapi.binance.com')
        elif venue == 'htx':
            hosts.add('api.hbdm.com')
        elif venue == 'kucoin':
            hosts.add('api-futures.kucoin.com')
    return Network(frozenset(hosts), account=venue)
