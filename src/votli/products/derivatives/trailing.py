"""Only native closing stops. Do not track a high-water mark in Votli."""

from typing import TYPE_CHECKING

from votli.core.values import Row, positive
from votli.products.derivatives import models as dm
from votli.products.derivatives.trigger import Conditional


if TYPE_CHECKING:
    from decimal import Decimal


class Trailing(Conditional[dm.PlaceTrailingStop]):
    def preview(self, venue: str) -> Row:
        req = self.req
        return {
            'venue': venue,
            'action': req.operation,
            'instId': self.symbol,
            'status': 'preview',
            'environment': 'live' if req.submit else 'public' if req.check else 'offline',
            'productChecked': req.submit or req.check,
            'order': self.payload,
            'positionSide': req.position_side,
            'marginMode': req.margin_mode,
            'triggerType': req.trigger_type,
            'protectionScope': 'whole_position' if req.full_position else 'quantity',
            'callbackPct': req.callback_pct,
            'callbackDistance': req.callback_distance,
            'activationPrice': req.activation_price,
            'protectionVerified': False,
            'warning': 'This native stop follows the entire position as it changes. Verify it on the position.'
            if req.full_position
            else 'Verify activation and remaining size after acceptance. Trailing stops do not guarantee a fill.',
        }

    def validate_prices(self, tick: Decimal, reference: object, *, direction: bool = False) -> str:
        current = positive(reference)
        for field in (self.req.activation_price, self.req.callback_distance):
            if field is not None and positive(field) % tick:
                raise ValueError('Off-grid trailing price or distance')
        if direction and self.req.activation_price is not None:
            level = positive(self.req.activation_price)
            if level == current or (level > current) != (self.req.position_side == 'long'):
                raise ValueError('Trailing activation already reached')
        return format(current, 'f')
