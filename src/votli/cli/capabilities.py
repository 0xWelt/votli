"""Describe the installed adapters without entering a session or reading credentials."""

from typing import TYPE_CHECKING

from pydantic.alias_generators import to_camel

from votli import VENUES
from votli import models as m
from votli.cex.base import OPERATIONS
from votli.cex.runtime import emit


if TYPE_CHECKING:
    from votli.cex.common import Row


DEFAULT_VENUE = 'okx'


def describe(caps: m.Capabilities) -> Row:
    support = {
        m.GetPositionHistory: caps.position_history,
        m.PlaceLadder: caps.ladder,
        m.AmendAlgoOrder: caps.amend_algo,
    }
    commands: dict[str, dict[str, Row]] = {}
    for module, operations in OPERATIONS.items():
        commands[module] = {}
        for action, model in operations.items():
            access = 'public_read' if module == 'market' else 'private_read'
            commands[module][action.replace('_', '-')] = {
                'action': action,
                'access': 'write' if issubclass(model, m.Write) else access,
                'supported': support.get(model, True),
            }

    return {
        **{to_camel(k): v for k, v in caps.model_dump(mode='json').items()},
        'unitRequiredForQuantity': caps.native_unit.requires_explicit,
        'commands': commands,
    }


def capabilities(venue: str | None) -> None:
    emit(
        action='capabilities',
        scope='adapter',
        defaultVenue=DEFAULT_VENUE,
        product='usdt_perpetual',
        orderPositionMode='hedge',
        accountChecked=False,
        instrumentChecked=False,
        venues={
            name: describe(adapter.capabilities)
            for name, adapter in VENUES.items()
            if venue is None or name == venue
        },
    )
