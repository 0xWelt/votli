"""Validate product identity and keep private fields on a strict allowlist."""

from typing import TYPE_CHECKING

from votli.cex.common import Row, number, positive
from votli.cex.rest import fields, text
from votli.cex.runtime import order_id


if TYPE_CHECKING:
    from collections.abc import Callable


def scoped(items: list[Row], symbol: str, key: str = 'symbol') -> list[Row]:
    if any(i.get(key) != symbol for i in items):
        raise ValueError('Spot symbol mismatch')
    return items


def reference(item: Row, key: str) -> str:
    value = item.get(key)
    if type(value) is int and value >= 0:
        return str(value)
    return text(value)


def order(
    item: Row,
    symbol: str,
    *,
    client: str,
    status: str,
    quantity: str,
    filled: str,
    states: dict[str, str],
    extra: str = '',
    key: str = 'orderId',
    validate: Callable[[str], str] = order_id,
    unit: str | None = 'base',
) -> Row:
    state = text(item.get(status))
    oid = validate(reference(item, key))
    size = item.get(quantity)
    done = item.get(filled)
    result = fields(item, extra) | {
        'instId': symbol,
        'ordId': oid,
        'state': states.get(state, 'unknown'),
        'nativeStatus': state,
    }
    if item.get(client):
        result['clOrdId'] = text(item[client])
    if size not in ('', None):
        number(size)
        result.update(sz=size, quantityUnit=unit)
    if done not in ('', None):
        number(done)
        result.update(accFillSz=done, fillUnit='base')
    if item.get('side') is not None:
        side = text(item['side']).lower()
        if side not in ('buy', 'sell'):
            raise ValueError('Invalid spot side')
        result['side'] = side
    return result


def fill(
    item: Row,
    symbol: str,
    *,
    trade: str,
    price: str,
    qty: str,
    side: str,
    order_key: str = 'orderId',
    extra: str = '',
    validate: Callable[[str], str] = order_id,
) -> Row:
    if side.lower() not in ('buy', 'sell'):
        raise ValueError('Invalid spot fill side')
    raw = text(item.get(price))
    size = text(item.get(qty))
    positive(raw)
    positive(size)
    return fields(item, extra) | {
        'instId': symbol,
        'tradeId': reference(item, trade),
        'ordId': validate(reference(item, order_key)),
        'side': side.lower(),
        'px': raw,
        'sz': size,
        'quantityUnit': 'base',
    }
