"""Native acknowledgements must not confuse a replacement with its original order."""

from typing import TYPE_CHECKING

import pytest

from votli.core.events import Exit, capture
from votli.products.receipts import Ack, OrderRef, report_orders


if TYPE_CHECKING:
    from votli.core.values import Row


@pytest.mark.parametrize(
    'acks',
    [
        [],
        [Ack('accepted', '3')],
        [Ack('accepted', '3'), Ack('accepted', '3')],
    ],
)
def test_unreliable_batch_keeps_both_lookup_paths(acks: list[Ack]) -> None:
    orders = [OrderRef(order_id=str(n), client_id=f'new{n}') for n in (1, 2)]
    events: list[Row] = []
    with capture.set(events.append):
        rc = report_orders(orders, acks, venue='test', product='spot', action='amend', symbol='ABC')
    assert rc == Exit.UNKNOWN
    [event] = events
    prefix = 'vt --venue test --product spot trade get-order --symbol ABC'
    assert event['results'] == [
        {
            'previousOrdId': str(n),
            'clOrdId': f'new{n}',
            'status': 'unknown',
            'originalLookup': f'{prefix} --order-id {n}',
            'lookup': f'{prefix} --client-id new{n}',
        }
        for n in (1, 2)
    ]
