"""Common contracts without assuming binary prices, a chain, or a YES/NO event."""

from typing import TYPE_CHECKING

from pydantic import Field

from votli.core import models as m
from votli.core.rest import rows
from votli.products.native import Native


if TYPE_CHECKING:
    from votli.core.values import Row


class Prediction(Native):
    product = 'prediction'

    def _event(self, request: m.Request, data: Row, /) -> Row:
        event = super()._event(request, data)
        if request.operation != 'get_instruments' or 'catalogScope' in event:
            return event
        if 'nextCursor' in event:
            first = getattr(request, 'cursor', None) is None
            more = bool(event['nextCursor'])
        elif 'nextPage' in event:
            first = event['page'] == 1
            more = event['nextPage'] is not None
        else:
            return event
        count = len(rows(event['data']))
        total = event.get('total')
        return event | {
            'catalogScope': 'page',
            'count': count,
            'firstPage': first,
            'hasNextPage': more,
            'possiblyTruncated': not first or more or (isinstance(total, int) and total > count),
        }


class GetEvent(m.Request):
    """Read a native event and its markets by event ID."""

    event_id: str


class GetResolution(m.Symbol):
    """Inspect the native resolution state and any published settlement evidence."""


class Outcome(m.Model):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    price: str | None = None


class Instrument(m.Product):
    product: str = 'prediction'
    question: str = Field(min_length=1)
    outcomes: tuple[Outcome, ...] = Field(min_length=1)

    def select(self, outcome: str) -> Outcome:
        matches = [o for o in self.outcomes if o.id == outcome]
        if len(matches) != 1:
            raise ValueError('Expected one matching native outcome ID')
        return matches[0]


def ctf_order_types() -> dict[str, list[dict[str, str]]]:
    """Ordered EIP-712 fields for the v1 conditional token exchange order."""
    fields = [
        ('salt', 'uint256'),
        ('maker', 'address'),
        ('signer', 'address'),
        ('taker', 'address'),
        ('tokenId', 'uint256'),
        ('makerAmount', 'uint256'),
        ('takerAmount', 'uint256'),
        ('expiration', 'uint256'),
        ('nonce', 'uint256'),
        ('feeRateBps', 'uint256'),
        ('side', 'uint8'),
        ('signatureType', 'uint8'),
    ]
    return {'Order': [{'name': k, 'type': t} for k, t in fields]}
