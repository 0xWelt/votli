"""Describe the installed adapters without entering a session or reading credentials."""

from typing import TYPE_CHECKING

from pydantic.alias_generators import to_camel

from votli import PRODUCTS, REGISTRY
from votli import models as m
from votli.cex.runtime import emit
from votli.cex.spot import models as s


if TYPE_CHECKING:
    from votli.cex.common import Row
    from votli.exchange import Exchange


DEFAULT_VENUE = 'okx'


def describe(adapter: type[Exchange]) -> Row:
    caps = adapter.capabilities
    commands: dict[str, dict[str, Row]] = {}
    for name, action in REGISTRY.actions.items():
        if name not in REGISTRY.catalogs[adapter.product]:
            continue
        module = action.module
        model = adapter.operations.get(module, {}).get(name)
        access = 'public_read' if caps.public(module, model) else 'private_read'
        commands.setdefault(module, {})[name.replace('_', '-')] = {
            'action': name,
            'access': 'write' if action.write else access,
            'supported': model is not None and caps.supports(model),
        }

    if isinstance(caps, s.Capabilities):
        names = {
            'market_order',
            'limit_order',
            'time_in_force',
            'post_only',
            'market_buy_units',
            'market_sell_units',
            'limit_units',
            'buy_bracket',
            'bracket_stop_limit',
            'bracket_sides',
            'cash_algo_types',
            'order_client_lookup',
            'algo_client_lookup',
            'exit_order_types',
            'exit_trigger_types',
            'oco',
            'oco_buy_limit_required',
            'attached_protection',
            'attached_trigger_types',
            'attached_limit_protection',
            'attached_limit_required',
            'attached_time_in_force',
            'attached_market_buy_units',
            'attached_market_sell_units',
            'batch_protection',
            'recent_trades_limit',
            'book_limit',
            'book_depths',
            'candle_intervals',
            'candle_limit',
            'partial_amend',
            'amend_replaces_order',
            'amend_reduction_only',
            'batch_limit',
            'batch_time_in_force',
            'amend_batch_limit',
            'cancel_limit',
            'cancel_all_limit',
            'cancel_all_kinds',
            'recent_limit',
        }
        return {
            'unitRequiredForQuantity': True,
            'scope': 'cash',
            'commands': commands,
            **{to_camel(k): v for k, v in caps.model_dump(mode='json', include=names).items()},
        }
    fields = {to_camel(k): v for k, v in caps.model_dump(mode='json').items()}
    if isinstance(caps, m.Capabilities):
        fields['unitRequiredForQuantity'] = caps.explicit_unit or caps.native_unit.requires_explicit
        default = m.PositionedWrite.model_fields['position_mode'].default
        if default in caps.position_modes and caps.supports(m.PlaceOrder):
            fields['defaultPositionMode'] = default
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
