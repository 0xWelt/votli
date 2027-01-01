"""Describe the installed adapters without entering a session or reading credentials."""

from typing import TYPE_CHECKING

from pydantic.alias_generators import to_camel

from votli import PRODUCTS, REGISTRY
from votli import models as m
from votli.cex.base import OPERATIONS
from votli.cex.runtime import emit
from votli.cex.spot import models as s
from votli.cex.spot.base import OPERATIONS as SPOT


if TYPE_CHECKING:
    from votli.cex.common import Row


DEFAULT_VENUE = 'okx'


def describe(caps: m.Capabilities) -> Row:
    commands: dict[str, dict[str, Row]] = {}
    for module, operations in OPERATIONS.items():
        commands[module] = {}
        for action, default_model in operations.items():
            model = (
                SPOT.get(module, {}).get(action, default_model)
                if isinstance(caps, s.Capabilities)
                else default_model
            )
            access = 'public_read' if module == 'market' else 'private_read'
            commands[module][action.replace('_', '-')] = {
                'action': action,
                'access': 'write' if issubclass(model, m.Write) else access,
                'supported': caps.supports(model),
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
    return {
        **{to_camel(k): v for k, v in caps.model_dump(mode='json').items()},
        'unitRequiredForQuantity': caps.explicit_unit or caps.native_unit.requires_explicit,
        'commands': commands,
    }


def capabilities(venue: str | None, product: str = 'usdt_perpetual') -> None:
    emit(
        action='capabilities',
        scope='adapter',
        defaultVenue=DEFAULT_VENUE if DEFAULT_VENUE in PRODUCTS[product] else None,
        product=product,
        **({'defaultPositionMode': 'hedge'} if product == 'usdt_perpetual' else {}),
        accountChecked=False,
        instrumentChecked=False,
        venues={
            name: describe(adapter.capabilities)
            | {'kind': adapter.kind, 'products': REGISTRY.routes(name)}
            for name, adapter in PRODUCTS[product].items()
            if venue is None or name == venue
        },
    )
