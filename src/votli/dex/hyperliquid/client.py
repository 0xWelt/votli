"""HyperCore info queries. No wallet or authentication required."""

from votli.core.rest import Call
from votli.core.transport import Network


HOST = 'api.hyperliquid.xyz'
ORIGIN = 'https://' + HOST
NETWORK = Network(frozenset({HOST}))


async def info(query: str, **params: object) -> object:
    status, result = await Call('/info', method='POST', payload={'type': query, **params}).send(
        ORIGIN
    )
    if status != 200:
        raise ValueError('Hyperliquid info request failed')
    return result
