"""Preserve the meaning and time basis of venue position history."""

from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.rest import rows
from votli.core.values import Row, epoch_ms, number
from votli.products.derivatives import models as dm


if TYPE_CHECKING:
    from votli.core import models as m


def net_size(raw: object, direction: str) -> Decimal:
    """The caller retains the intended long/short side even with one net position."""
    if not isinstance(raw, str) or direction not in ('long', 'short'):
        raise ValueError('Expected a signed position and direction')
    negative = raw.startswith('-')
    size = number(raw.removeprefix('-'))
    if size and negative != (direction == 'short'):
        raise ValueError('Net position conflicts with the requested direction')
    return size


def bounds(req: m.Archive, end: int) -> tuple[int, int]:
    if isinstance(req, dm.GetPositionHistory) and (window := req.window()):
        return window[0], window[1] - 1
    return end - 7 * 86_400_000 + 1, end


def position_history(req: dm.GetPositionHistory, event: Row, kind: str | None) -> Row:
    data = rows(event.get('data'))
    if not kind:
        raise ValueError('Missing native position history source')
    if (window := req.window()) is not None:
        start, end = window
        event.pop('windowDays', None)
        event.pop('windowMonths', None)
        event.update(startTime=start, endTime=end)
        if kind == 'position_close':
            # Gate uses whole seconds for queries but fractional seconds for events.
            data = [r for r in data if start <= number(str(r.get('time'))) * Decimal(1000) < end]
        elif kind == 'updates':
            data = [r for r in data if start <= epoch_ms(r.get('uTime')) < end]
    return event | {'kind': 'positions', 'historyKind': kind, 'data': data, 'count': len(data)}
