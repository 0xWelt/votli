"""Validate native catalog rows and report why records were left out."""

from collections import Counter
from typing import TYPE_CHECKING, Literal

from votli.core.errors import UnsupportedError


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core import models as m
    from votli.core.values import Row
    from votli.products.derivatives import models as dm
    from votli.products.spot.models import Instrument as SpotInstrument


class CatalogExclusionError(ValueError):
    """Carry a stable category without exposing the exchange record or parsing error."""

    def __init__(self, reason: Literal['product', 'unavailable', 'symbol'], message: str):
        super().__init__(message)
        self.reason = reason


def discover[T: dm.Instrument | SpotInstrument](
    parse: Callable[[Row], T], request: m.GetInstruments, items: list[Row]
) -> Row:
    specs: dict[str, T] = {}
    reasons: Counter[str] = Counter()
    for item in items:
        try:
            spec = parse(item)
        except CatalogExclusionError as exc:
            reasons[exc.reason] += 1
            continue
        except UnsupportedError:
            reasons['unsupported'] += 1
            continue
        except ValueError:
            reasons['invalidRules'] += 1
            continue
        if spec.symbol in specs:
            raise ValueError('Duplicate instrument in exchange catalog')
        specs[spec.symbol] = spec
    if not specs:
        summary = ', '.join(f'{k}={v}' for k, v in sorted(reasons.items()))
        raise ValueError('No identifiable instruments in exchange catalog: ' + (summary or 'empty'))
    matches = [
        specs[key].model_dump(mode='json')
        for key in sorted(specs)
        if (not request.base or specs[key].base.upper() == request.base.upper())
        and (not request.search or request.search.upper() in key)
    ]
    return {'action': request.operation} | catalog_snapshot(matches, len(specs), **reasons)


def catalog_snapshot(matches: list[Row], eligible: int, **reasons: int) -> Row:
    """Report how the selected snapshot became the returned matches."""
    excluded = sum(reasons.values())
    return {
        'catalogScope': 'snapshot',
        'data': matches,
        'count': len(matches),
        'sourceCount': eligible + excluded,
        'excluded': excluded,
        'exclusionReasons': {k: n for k, n in sorted(reasons.items()) if n},
        'filtered': eligible - len(matches),
        'unverifiedOrderRules': sum(bool(item.get('order_rule_gap')) for item in matches),
    }
