"""Native account settings. A preview never touches credentials or changes the account."""

import asyncio
from typing import TYPE_CHECKING, ClassVar

from votli.auth.terminal import require_terminal
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.events import emit, receipt_exit
from votli.core.values import Row, number, positive
from votli.products.derivatives import models as dm
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from votli.products.derivatives.base import Derivative


def leverage(value: object) -> str:
    return format(number(str(value)).normalize(), 'f')


def mode(raw: object, hedge: str, single: str) -> str:
    if raw == hedge:
        return 'hedge'
    if raw == single:
        return 'one-way'
    raise UnsupportedError('Unrecognized position mode', capability='position_mode')


def margin(raw: object, cross: str = 'cross', isolated: str = 'isolated') -> str:
    if raw == cross:
        return 'cross'
    if raw == isolated:
        return 'isolated'
    raise UnsupportedError('Unrecognized margin mode', capability='margin_mode')


def order_margin(active: set[str]) -> Row:
    return {'marginMode': None, 'activePositionModes': sorted(active), 'selectedPerOrder': True}


def state(position_mode: str, margin_mode: str, buy: object, sell: object) -> Row:
    return {
        'positionMode': position_mode,
        'marginMode': margin_mode,
        'long': leverage(buy),
        'short': leverage(sell),
    }


def isolated_state(size: object, value: object) -> Row:
    return {
        'size': format(positive(size).normalize(), 'f'),
        'margin': format(positive(value).normalize(), 'f'),
    }


class Settings:
    margin_precision: ClassVar[int | None] = None
    margin_field: ClassVar[str] = 'margin'

    async def collateral(self, req: dm.AdjustIsolatedMargin, /) -> Row:
        raise NotImplementedError

    async def adjust(self, req: dm.AdjustIsolatedMargin, /) -> Ack:
        raise NotImplementedError

    position_product: ClassVar[str] = ''
    position_warning: ClassVar[str] = ''
    scope: ClassVar[str] = 'symbol'
    whole: ClassVar[bool] = False
    available_leverage: dict[str, set[str]] | None = None

    async def position_info(self, symbol: str, /) -> Row:
        raise NotImplementedError

    async def set_position(self, symbol: str, desired: Row, /) -> Ack:
        raise NotImplementedError

    async def margin_info(self, symbol: str, /) -> Row:
        raise NotImplementedError

    async def set_margin(self, symbol: str, desired: Row, /) -> Ack:
        raise NotImplementedError

    async def leverage(self, symbol: str, margin_mode: str, /) -> Row:
        raise NotImplementedError

    async def set_leverage(self, req: dm.SetLeverage, target: Row, /) -> Ack:
        raise NotImplementedError


async def change(
    plan: Row,
    read: Callable[[], Awaitable[Row]],
    target: Callable[[Row], Row],
    write: Callable[[Row], Awaitable[Ack]],
) -> int:
    """Check scope before the only write, then verify with a fresh read. Never retry."""
    require_terminal()
    current = await read()
    desired = target(current)
    if current == desired:
        emit(**plan, status='unchanged', current=current, verified=True)
        return 0
    emit(**plan, status='preview', current=current, change=desired)
    result = Ack()
    after = None
    try:
        require_terminal()
        result = await write(desired)
        if result.status == 'accepted':
            after = await read()
            if after != desired:
                result = Ack(code=result.code)
    except (
        ValueError,
        TypeError,
        ArithmeticError,
        KeyError,
        IndexError,
        RejectedError,
        OSError,
        EOFError,
        KeyboardInterrupt,
        asyncio.CancelledError,
    ):
        result = Ack()
    emit(
        **plan,
        status=result.status,
        verified=result.status == 'accepted',
        current=after,
        exchangeCode=result.code,
    )
    return receipt_exit(result.status)


async def operate(venue: Derivative, req: dm.GetLeverage | dm.SetLeverage) -> int:
    adapter = venue.settings
    plan: Row = {
        'venue': venue.name,
        'action': req.operation,
        'symbol': req.symbol,
        'marginMode': req.margin_mode,
        'scope': adapter.scope,
    }
    if isinstance(req, dm.GetLeverage):
        require_terminal()
        current = await adapter().leverage(req.symbol, req.margin_mode)
        if current['marginMode'] != req.margin_mode:
            raise ValueError('Requested margin mode is not active')
        emit(**plan, data=[current])
        return 0
    amount = positive(req.leverage)
    if adapter.whole and amount % 1:
        raise ValueError('Expected whole leverage')
    value = leverage(req.leverage)
    plan.update(
        positionMode=req.position_mode,
        positionSide=req.position_side,
        leverage=value,
        warning='Changing leverage can affect existing positions and orders. Verify the scope before submitting.',
        lookup=f'vt --venue {venue.name} account get-leverage --symbol {req.symbol} --margin-mode {req.margin_mode}',
    )
    if req.check or req.submit:
        await venue.market.get_instrument(req.symbol)
    if not req.submit:
        emit(**plan, status='preview', productChecked=req.check)
        return 0
    require_terminal()
    api = adapter()

    def update(current: Row) -> Row:
        if current['positionMode'] != req.position_mode or current['marginMode'] != req.margin_mode:
            raise ValueError('Leverage scope mismatch. No mode change requested')
        sides = ('long', 'short') if req.position_side == 'both' else (req.position_side,)
        allowed = api.available_leverage
        if allowed is not None and any(s in allowed and value not in allowed[s] for s in sides):
            raise ValueError('Leverage unavailable for the selected position')
        return current | dict.fromkeys(sides, value)

    return await change(
        plan,
        lambda: api.leverage(req.symbol, req.margin_mode),
        update,
        lambda target: api.set_leverage(req, target),
    )


def scoped_symbol(venue: Derivative, scope: str | None, symbol: str | None) -> str:
    from votli.core.errors import InvalidRequestError

    if scope in ('symbol', 'order'):
        if not symbol:
            raise InvalidRequestError('Specify a symbol for this setting')
        try:
            return venue.normalize_symbol(symbol)
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from None
    if symbol is not None:
        raise UnsupportedError(
            'This setting cannot be scoped to a symbol', capability='symbol_scope'
        )
    return ''


async def margin_setting(venue: Derivative, req: dm.GetMarginMode | dm.SetMarginMode) -> int:
    scope = venue.capabilities.margin_mode_scope
    if isinstance(req, dm.SetMarginMode) and req.scope != scope:
        raise UnsupportedError(f'Required scope is {scope}', capability='margin_mode_scope')
    symbol = scoped_symbol(venue, scope, req.symbol)
    plan: Row = {
        'venue': venue.name,
        'action': req.operation,
        'scope': scope,
        'symbol': symbol or None,
    }
    if isinstance(req, dm.GetMarginMode):
        require_terminal()
        emit(**plan, data=[await venue.settings().margin_info(symbol)])
        return 0
    plan.update(
        marginMode=req.margin_mode,
        warning='This changes margin risk for the entire stated scope. Never close orders or positions to force a switch.',
        lookup=f'vt --venue {venue.name} account get-margin-mode'
        + (f' --symbol {symbol}' if symbol else ''),
    )
    if symbol and (req.check or req.submit):
        await venue.market.get_instrument(symbol)
    if not req.submit:
        emit(**plan, status='preview', productChecked=bool(symbol and req.check))
        return 0
    require_terminal()
    api = venue.settings()
    return await change(
        plan,
        lambda: api.margin_info(symbol),
        lambda current: current | {'marginMode': req.margin_mode},
        lambda target: api.set_margin(symbol, target),
    )


async def position_setting(venue: Derivative, req: dm.GetPositionMode | dm.SetPositionMode) -> int:
    caps = venue.capabilities
    scope = caps.position_mode_scope
    if isinstance(req, dm.SetPositionMode) and req.scope != scope:
        raise UnsupportedError(
            f'Required position scope is {scope}', capability='position_mode_scope'
        )
    symbol = scoped_symbol(venue, 'symbol' if caps.position_mode_reference else scope, req.symbol)
    plan: Row = {'venue': venue.name, 'action': req.operation, 'scope': scope}
    if scope == 'symbol':
        plan['symbol'] = symbol
    if scope == 'product':
        plan['product'] = venue.settings.position_product
    if caps.position_mode_reference:
        plan['lookupSymbol'] = symbol
    if isinstance(req, dm.GetPositionMode):
        require_terminal()
        emit(**plan, data=[await venue.settings().position_info(symbol)])
        return 0
    warning = 'Changing position mode affects the entire stated scope. Never cancel orders or close positions to permit a switch.'
    warning += venue.settings.position_warning
    if caps.position_mode_reference:
        warning += ' The lookup symbol does not limit the product-wide change.'
    plan.update(
        positionMode=req.position_mode,
        warning=warning,
        lookup=f'vt --venue {venue.name} account get-position-mode'
        + (f' --symbol {symbol}' if symbol else ''),
    )
    if symbol and (req.check or req.submit):
        await venue.market.get_instrument(symbol)
    if not req.submit:
        emit(**plan, status='preview', productChecked=bool(symbol and req.check))
        return 0
    require_terminal()
    api = venue.settings()
    return await change(
        plan,
        lambda: api.position_info(symbol),
        lambda current: current | {'positionMode': req.position_mode},
        lambda target: api.set_position(symbol, target),
    )


async def adjust_isolated(venue: Derivative, req: dm.AdjustIsolatedMargin) -> int:
    amount = positive(req.amount)
    places = venue.settings.margin_precision
    if places is not None and amount.scaleb(places) % 1:
        raise ValueError(f'At most {places} decimal places for margin adjustments')
    if req.submit or req.check:
        spec = await venue.market.get_instrument(req.symbol)
        if spec.settle != 'USDT':
            raise ValueError('Expected a USDT-settled position')
    plan: Row = {
        'venue': venue.name,
        'action': req.operation,
        'symbol': req.symbol,
        'positionMode': req.position_mode,
        'positionSide': req.position_side,
        'marginMode': 'isolated',
        'direction': req.direction,
        'amount': req.amount,
        'currency': 'USDT',
        'marginField': venue.settings.margin_field,
        'productChecked': req.submit or req.check,
        'lookup': f'vt --venue {venue.name} account get-positions --symbol {req.symbol}',
        'warning': 'Reducing isolated margin can increase liquidation risk. Verify collateral and position size. Never automatically repeat an adjustment.',
    }
    if not req.submit:
        emit(**plan, status='preview')
        return 0
    require_terminal()
    api = venue.settings()

    def target(current: Row) -> Row:
        balance = positive(current['margin'])
        updated = balance + amount if req.direction == 'add' else balance - amount
        if updated <= 0:
            raise ValueError('Reduction must leave positive position margin')
        return isolated_state(current['size'], format(updated, 'f'))

    return await change(plan, lambda: api.collateral(req), target, lambda _: api.adjust(req))


async def setting(venue: Derivative, request: dm.SettingRequest) -> int:
    if isinstance(request, dm.AdjustIsolatedMargin):
        return await adjust_isolated(venue, request)
    if isinstance(request, (dm.GetPositionMode, dm.SetPositionMode)):
        return await position_setting(venue, request)
    if isinstance(request, (dm.GetMarginMode, dm.SetMarginMode)):
        return await margin_setting(venue, request)
    return await operate(venue, request)
