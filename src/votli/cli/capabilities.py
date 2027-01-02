"""Describe the installed adapters without entering a session or reading credentials."""

from typing import TYPE_CHECKING

from pydantic.alias_generators import to_camel

from votli import PRODUCTS, REGISTRY
from votli.cli.details import transport_fields
from votli.cli.protocol import DEFAULT_VENUE, fail
from votli.core import models as m
from votli.core.events import emit


if TYPE_CHECKING:
    from votli.core.exchange import Exchange
    from votli.core.values import Row


def describe(
    adapter: type[Exchange], *, module: str | None = None, operation: str | None = None
) -> Row:
    caps = adapter.capabilities
    commands: dict[str, dict[str, Row]] = {}
    for name, action in REGISTRY.actions.items():
        if name not in REGISTRY.catalogs[adapter.product]:
            continue
        if module is not None and action.module != module:
            continue
        verb = name.replace('_', '-')
        if operation is not None and verb != operation:
            continue
        model = adapter.operations.get(action.module, {}).get(name)
        public = caps.public(action.module, model)
        access = 'public_read' if public else 'private_read'
        supported = model is not None and caps.supports(model)
        metadata: Row = {
            'action': name,
            'access': 'write' if action.write else access,
            'supported': supported,
        }
        if model is not None and not public and caps.interactive(model):
            metadata['interactiveSession'] = True
        if supported and model is not None:
            if issubclass(model, m.Write):
                metadata['execution'] = caps.execution(model)
            metadata.update(transport_fields(caps, model))
        commands.setdefault(action.module, {})[verb] = metadata

    if module is not None:
        return {'commands': commands}
    fields = {to_camel(k): v for k, v in caps.describe().items()}
    return fields | {'commands': commands}


def capabilities(
    venue: str | None,
    product: str = 'usdt_perpetual',
    *,
    module: str | None = None,
    operation: str | None = None,
) -> None:
    if operation is not None and (module is None or REGISTRY.action(module, operation) is None):
        fail('Expected a command in the selected module, e.g. trade place-order')
    emit(
        action='capabilities',
        scope='adapter',
        defaultVenue=DEFAULT_VENUE if DEFAULT_VENUE in PRODUCTS[product] else None,
        product=product,
        accountChecked=False,
        instrumentChecked=False,
        venues={
            name: describe(adapter, module=module, operation=operation)
            | ({'products': REGISTRY.routes(name)} if module is None else {})
            for name, adapter in PRODUCTS[product].items()
            if venue is None or name == venue
        },
    )
