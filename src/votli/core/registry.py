"""Validate and resolve exact native product routes."""

from dataclasses import dataclass
from inspect import isabstract
from types import MappingProxyType
from typing import TYPE_CHECKING

from pydantic.alias_generators import to_snake

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.exchange import Exchange


if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class Action:
    module: str
    write: bool


def validate_adapter(adapter: type[Exchange], actions: dict[str, Action] | None = None) -> None:
    if not isinstance(adapter, type) or not issubclass(adapter, Exchange) or isabstract(adapter):
        raise TypeError('Only concrete exchanges can be registered')
    if actions is None:
        actions = {}
    bound = set()
    for module, operations in adapter.operations.items():
        if module not in ('market', 'account', 'trade'):
            raise ValueError(f'Unknown exchange module: {module}')
        for name, model in operations.items():
            action = Action(module, issubclass(model, m.Write))
            if name != to_snake(model.__name__) or actions.setdefault(name, action) != action:
                raise ValueError(f'Conflicting exchange action: {name}')
            bound.add(model)
    if not adapter.capabilities.operations.issubset(bound):
        raise ValueError(f'Unbound capability for {adapter.name}/{adapter.product}')
    if not adapter.capabilities.private_session.issubset(adapter.capabilities.operations):
        raise ValueError('Unknown private session operation')
    for model in adapter.capabilities.public_reads or ():
        if not adapter.capabilities.supports(model) or issubclass(model, m.Write):
            raise ValueError(f'Invalid public read on {adapter.name}/{adapter.product}')


class ExchangeRegistry:
    """One native entry for each (venue, product). Never resolve by display name."""

    def __init__(self, *adapters: type[Exchange]) -> None:
        products: dict[str, dict[str, type[Exchange]]] = {}
        actions: dict[str, Action] = {}
        catalogs: dict[str, set[str]] = {}
        for adapter in adapters:
            validate_adapter(adapter, actions)
            by_name = products.setdefault(adapter.product, {})
            if adapter.name in by_name:
                raise ValueError(f'Duplicate exchange route: {adapter.name}/{adapter.product}')
            by_name[adapter.name] = adapter
            catalog = catalogs.setdefault(adapter.product, set())
            for group in adapter.operations.values():
                catalog.update(
                    name for name, model in group.items() if adapter.capabilities.supports(model)
                )
        self.actions = MappingProxyType(actions)
        self.catalogs = MappingProxyType({k: frozenset(v) for k, v in catalogs.items()})
        self.products: Mapping[str, Mapping[str, type[Exchange]]] = MappingProxyType(
            {k: MappingProxyType(group) for k, group in products.items()}
        )
        self.venues = tuple(dict.fromkeys(a.name for a in adapters))

    def action(self, module: str, verb: str) -> Action | None:
        action = self.actions.get(verb.replace('-', '_'))
        return action if action and action.module == module and '_' not in verb else None

    def resolve(self, name: str, product: str) -> type[Exchange]:
        try:
            return self.products[product][name]
        except KeyError:
            raise UnsupportedError('Unknown venue or product', capability='product') from None

    def routes(self, name: str) -> tuple[str, ...]:
        return tuple(product for product, group in self.products.items() if name in group)
