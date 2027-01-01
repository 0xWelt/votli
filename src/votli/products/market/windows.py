"""One native market page, with UTC millisecond bounds on observation times."""

from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row


def inclusive(req: m.TimeBounds, start: str, end: str) -> dict[str, int]:
    window = req.window()
    return {start: window[0], end: window[1] - 1} if window else {}


def page(req: m.TimeBounds, times: list[int], *, limit: int, width: int = 1) -> Row:
    """The venue may select from either end. Only reopen ranges outside this page."""
    window = req.window()
    if not window:
        return {}
    start, end = window
    if any(not start <= stamp < end for stamp in times):
        raise ValueError('Observation outside requested window')
    full = len(times) == limit
    remaining = []
    if full:
        if times[0] - width >= start:
            remaining.append({'startMs': start, 'endMs': times[0]})
        if times[-1] + width < end:
            remaining.append({'startMs': times[-1] + width, 'endMs': end})
    return {
        'startMs': start,
        'endMs': end,
        'count': len(times),
        'possiblyTruncated': bool(remaining),
        'remainingWindows': remaining,
    }
