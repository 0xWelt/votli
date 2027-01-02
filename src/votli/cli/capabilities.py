"""Describe the installed adapters without entering a session or reading credentials."""

from typing import TYPE_CHECKING

from pydantic.alias_generators import to_camel

from votli import PRODUCTS, REGISTRY
from votli.cli.protocol import DEFAULT_VENUE
from votli.core import models as m
from votli.core.events import emit
from votli.core.routing import SOURCES


if TYPE_CHECKING:
    from votli.core.exchange import Exchange
    from votli.core.values import Row


def describe(adapter: type[Exchange]) -> Row:
    caps = adapter.capabilities
    commands: dict[str, dict[str, Row]] = {}
    for name, action in REGISTRY.actions.items():
        if name not in REGISTRY.catalogs[adapter.product]:
            continue
        module = action.module
        model = adapter.operations.get(module, {}).get(name)
        access = 'public_read' if caps.public(module, model) else 'private_read'
        supported = model is not None and caps.supports(model)
        metadata: Row = {
            'action': name,
            'access': 'write' if action.write else access,
            'supported': supported,
        }
        if model is not None and not caps.public(module, model) and caps.interactive(model):
            metadata['interactiveSession'] = True
        if supported and model is not None and issubclass(model, m.Write):
            metadata['execution'] = caps.execution(model)
            if issubclass(model, m.WaitForOrders) and caps.visible(model, 'wait'):
                metadata['wait'] = {'submit': 'rest', 'updates': 'ws', 'timeoutSeconds': 30}
        if supported and model is not None and issubclass(model, m.Watch):
            metadata['stream'] = True
            if issubclass(model, m.PublicWatch):
                metadata['maxSymbols'] = caps.stream_symbol_limit
            if model is m.WatchLiquidations:
                metadata['nativeScope'] = caps.liquidation_scope
            if model is m.WatchCandles:
                metadata['intervals'] = list(caps.stream_intervals)
            metadata['transports'] = ['ws']
        elif supported and model in SOURCES and (age := caps.max_age_ms(SOURCES[model])):
            metadata['transports'] = ['rest', 'ws']
            metadata['maxAgeMs'] = age
        if supported and model in (m.GetOrderBook, m.WatchOrderBook) and caps.stream_depths:
            metadata['wsDepths'] = list(
                caps.stream_depths if model is m.WatchOrderBook else caps.snapshot_depths
            )
            if model is m.WatchOrderBook:
                metadata['defaultDepth'] = caps.watch_depth
        commands.setdefault(module, {})[name.replace('_', '-')] = metadata

    fields = {to_camel(k): v for k, v in caps.describe().items()}
    return fields | {'commands': commands}


def capabilities(venue: str | None, product: str = 'usdt_perpetual') -> None:
    emit(
        action='capabilities',
        scope='adapter',
        defaultVenue=DEFAULT_VENUE if DEFAULT_VENUE in PRODUCTS[product] else None,
        product=product,
        accountChecked=False,
        instrumentChecked=False,
        venues={
            name: describe(adapter) | {'products': REGISTRY.routes(name)}
            for name, adapter in PRODUCTS[product].items()
            if venue is None or name == venue
        },
    )
