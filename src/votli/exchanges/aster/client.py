"""Production V3 endpoints only. The product fixes the destination before signing."""

from votli.core.rest import Call


def host(*, cash: bool) -> str:
    return 'sapi.asterdex.com' if cash else 'fapi.asterdex.com'


def prefix(*, cash: bool) -> str:
    return '/api/v3/' if cash else '/fapi/v3/'


async def public(path: str, *, cash: bool, **params: object) -> object:
    code, raw = await Call(prefix(cash=cash) + path, params).send('https://' + host(cash=cash))
    if code != 200:
        raise ValueError('Aster market request failed')
    return raw
