"""Discover only instruments recognized by the native order path."""

from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core import models as m
    from votli.core.values import Row
    from votli.products.derivatives import models as dm
    from votli.products.spot.models import Instrument as SpotInstrument


def discover[T: dm.Instrument | SpotInstrument](
    parse: Callable[[Row], T], request: m.GetInstruments, items: list[Row]
) -> Row:
    specs: dict[str, T] = {}
    for item in items:
        try:
            spec = parse(item)
        except ValueError:
            # Some catalogs also return delivery contracts or inactive markets.
            continue
        if spec.symbol in specs:
            raise ValueError('Duplicate instrument in exchange catalog')
        specs[spec.symbol] = spec
    if not specs:
        raise ValueError('No identifiable instruments in exchange catalog')
    matches = [
        specs[key].model_dump(mode='json')
        for key in sorted(specs)
        if (not request.base or specs[key].base.upper() == request.base.upper())
        and (not request.search or request.search.upper() in key)
    ]
    return {
        'action': request.operation,
        'data': matches,
        'count': len(matches),
        'excluded': len(items) - len(specs),
    }
