"""Distinct sentinel references checked against the native intercepted order request."""

from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from tests.rest_helpers import Wire


def reference(venue: str) -> str:
    return {'gate': 't-caller42', 'htx': '6123456789123456789'}.get(venue, 'caller42')


def check_reference(api: Wire, result: object) -> None:
    ref = reference(api.venue)
    assert '--client-id ' + ref in str(result)
    method, url, _, body = api.calls[-1]
    assert method == 'POST'
    if api.venue == 'binance':
        field = 'clientOrderId' if '/eapi/' in url else 'newClientOrderId'
        assert api.params()[field] == [ref]
        return
    field = {
        'okx': 'clOrdId',
        'bybit': 'orderLinkId',
        'htx': 'client_order_id',
        'bitget': 'clientOid',
        'kucoin': 'clientOid',
        'mexc': 'externalOid',
        'gate': 'text',
    }[api.venue]
    assert body
    assert str(api.body()[field]) == ref
