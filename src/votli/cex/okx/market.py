"""OKX public pricing endpoints."""

from votli.cex.okx import client as api


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    name = symbol.removesuffix('-SWAP') if index else symbol
    if index:
        item = api.one(await api.get(api.INDEX, instId=name))
    else:
        item = api.one(await api.get(api.MARK, instType='SWAP', instId=name))
        if item.get('instType') != 'SWAP':
            raise ValueError('Unexpected OKX mark price instrument type')
    if item.get('instId') != name:
        raise ValueError('Unexpected OKX price instrument')
    return item.get('idxPx' if index else 'markPx'), item.get('ts')
