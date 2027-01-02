"""Session lifecycle and typed module bindings shared across trading venues."""

import asyncio
from abc import ABC, abstractmethod
from contextlib import aclosing
from contextvars import ContextVar
from copy import deepcopy
from decimal import localcontext
from inspect import signature
from typing import TYPE_CHECKING, ClassVar, Self, overload

from votli.core import models as m
from votli.core import transport
from votli.core.capabilities import Features, require_feature
from votli.core.errors import InvalidRequestError, UnsupportedError
from votli.core.events import capture


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable
    from contextvars import Token

    from votli.core.values import Row


Registry = dict[str, dict[str, type[m.Request]]]


class Exchange(ABC):
    """A session belongs to one exchange. Opening it performs no account lookup."""

    name: ClassVar[str]
    capabilities = Features()
    shared_wait: ClassVar[bool] = False
    product: ClassVar[str]
    operations: ClassVar[Registry]
    network_scope: ClassVar[transport.Network] = transport.Network(frozenset())

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        self.sink = sink
        self.pool: transport.Pool | None = None
        self._mode: ContextVar[str] = ContextVar('transport_mode', default='auto')

    def using_transport(self, mode: str) -> Token[str]:
        """Override routing for the current task, including nested watch requests."""
        if mode not in ('auto', 'rest', 'ws'):
            raise InvalidRequestError('Expected auto, rest or ws')
        return self._mode.set(mode)

    @classmethod
    def network(cls) -> transport.Network:
        scope = cls.network_scope
        if scope.account is not None and scope.account != cls.name:
            raise ValueError('Invalid account scope')
        return scope

    async def __aenter__(self) -> Self:
        if self.pool is not None:
            raise RuntimeError('Already open')
        self.pool = transport.Pool(self.network())
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    def session_status(self) -> Row:
        """Inspect the current pool without starting or renewing a subscription."""
        if self.pool is None:
            raise RuntimeError('Open the exchange with async with')
        return {
            'connections': [feed.status() for feed in self.pool.feeds.values()],
            'views': self.pool.views.status(self.pool),
        }

    def scope(self) -> Token[transport.Pool]:
        if self.pool is None:
            raise RuntimeError('Open the exchange with async with')
        return transport.bind(self.pool)

    def _validate_request(self, request: m.Request) -> m.Request:
        """Apply only local product rules. Authentication belongs to the adapter."""
        return request

    def _event(self, request: m.Request, data: Row, /) -> Row:
        return data | {'venue': self.name, 'product': self.product, 'action': request.operation}

    @abstractmethod
    async def _dispatch(self, request: m.Request) -> int:
        """Execute a validated native request once, emitting its result in the current scope."""

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        raise UnsupportedError(request.operation, capability=request.operation)

    async def watch(self, request: m.Watch) -> AsyncGenerator[Row]:
        """Apply validation and time bounds without retaining an event history."""
        self.capabilities.require(type(request))
        if self._mode.get() == 'rest':
            raise UnsupportedError('Watch operations require WS', capability='transport')
        if not isinstance(request, m.Watch):
            raise InvalidRequestError('Expected a stream request')
        if isinstance(request, m.WatchOrderBook) and 'limit' not in request.model_fields_set:
            request = request.model_copy(update={'limit': self.capabilities.watch_depth})
        try:
            checked = self._validate_request(type(request).model_validate(request))
            if not isinstance(checked, m.Watch):
                raise InvalidRequestError('Expected a stream request')
            if isinstance(checked, m.PublicWatch):
                require_feature(
                    len(checked.symbols) <= self.capabilities.max_symbols(type(checked)),
                    'multi_symbol',
                )
                if not checked.symbols or len(set(checked.symbols)) != len(checked.symbols):
                    raise InvalidRequestError('Expected distinct subscription symbols')
            maximum, duration = checked.bounds()
        except UnsupportedError:
            raise
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from None
        pool = self.pool
        if pool is None:
            raise RuntimeError('Open the exchange with async with')
        clock = asyncio.get_running_loop().time
        deadline = None if duration is None else clock() + duration
        with pool.views.track(checked, self.capabilities.max_age_ms(type(checked))) as views:
            async with aclosing(self._stream(checked)) as source:
                async for event in self._updates(source, checked, maximum, deadline, pool):
                    for view in views:
                        if (
                            len(views) == 1
                            or event.get('type') == 'gap'
                            or (
                                isinstance(view.topic, m.PublicWatch)
                                and view.topic.symbol == event.get('instId')
                            )
                        ):
                            view.update(pool, event)
                    yield event

    async def _updates(
        self,
        source: AsyncGenerator[Row],
        checked: m.Watch,
        maximum: int | None,
        deadline: float | None,
        pool: transport.Pool,
    ) -> AsyncGenerator[Row]:
        clock = asyncio.get_running_loop().time
        count = 0
        while self.pool is pool and (maximum is None or count < maximum):
            if deadline is not None and clock() >= deadline:
                return
            timeout = asyncio.timeout_at(deadline)
            try:
                with self.scope(), localcontext(prec=80):
                    async with timeout:
                        row = await anext(source)
            except StopAsyncIteration:
                return
            except TimeoutError:
                if timeout.expired():
                    return
                raise
            if row.get('type') not in ('gap', 'snapshot'):
                count += 1
            yield self._event(
                checked,
                row
                | {
                    'action': checked.operation,
                    'venue': self.name,
                    'product': self.product,
                    'transport': 'ws',
                },
            )

    async def execute(
        self, request: m.Request, *, observer: Callable[[Row], None] | None = None
    ) -> m.Result:
        self.capabilities.require(type(request))
        if isinstance(request, m.Watch):
            raise InvalidRequestError('Use watch() to consume a stream')
        # model_copy and model_construct can bypass Pydantic field validation.
        request = type(request).model_validate(request)
        if isinstance(request, m.Write):
            if isinstance(request, m.WaitForOrders) and request.wait and self._mode.get() != 'auto':
                raise UnsupportedError(
                    'Order waits use REST and WS together', capability='transport'
                )
            if (
                isinstance(request, m.Precheck)
                and request.precheck
                and (request.submit or request.check)
            ):
                raise InvalidRequestError('Use --precheck alone without --check or --submit')
            if request.submit and request.check:
                raise InvalidRequestError('Choose --check or --submit')
        try:
            if isinstance(request, m.GetFundingRateHistory) and request.window():
                require_feature(self.capabilities.funding_history_window, 'funding_history_window')
            if isinstance(request, m.GetCandles) and (span := request.window()):
                require_feature(self.capabilities.candle_window, 'candle_window')
                days = self.capabilities.candle_window_days
                if days and span[1] - span[0] > days * 86_400_000:
                    raise ValueError(f'Candle window exceeds {days} days')
            request = self._validate_request(request)
        except UnsupportedError:
            raise
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from None

        events: list[Row] = []

        def record(data: Row) -> None:
            event = self._event(request, deepcopy(data))
            events.append(event)
            if self.sink is not None:
                self.sink(deepcopy(event))
            if observer is not None:
                observer(deepcopy(event))

        with self.scope(), capture.set(record), localcontext(prec=80):
            assert self.pool is not None
            snapshot = await self.pool.views.lookup(self, self.pool, request, self._mode.get())
            if snapshot is not None:
                record(snapshot)
                code = 0
            else:
                code = await self._dispatch(request)
        return m.Result(venue=self.name, action=request.operation, code=code, events=tuple(events))


class Module[T: Exchange = Exchange]:
    _registry: ClassVar[Registry]

    def __init__(self, exchange: T):
        self._exchange = exchange


class Operation[**P]:
    """Expose a validated request as an async method with the same keyword arguments."""

    def __init__(self, model: Callable[P, m.Request]):
        if not isinstance(model, type) or not issubclass(model, m.Request):
            raise TypeError('Expected a request model')
        self.model = model

    def __set_name__(self, owner: type[Module], name: str) -> None:
        self.name = name
        owner._registry.setdefault(owner.__name__.lower(), {})[name] = self.model

    @overload
    def __get__(self, module: None, owner: type[Module]) -> Self: ...

    @overload
    def __get__(self, module: Module, owner: type[Module]) -> Callable[P, Awaitable[m.Result]]: ...

    def __get__(
        self, module: Module | None, owner: type[Module]
    ) -> Self | Callable[P, Awaitable[m.Result]]:
        if module is None:
            return self

        async def call(*args: P.args, **kwargs: P.kwargs) -> m.Result:
            return await module._exchange.execute(self.model(*args, **kwargs))

        call.__name__ = self.name
        vars(call)['__signature__'] = signature(self.model).replace(return_annotation=m.Result)
        return call


class Subscription[**P]:
    """Register an iterator with the exact fields exposed to Typer."""

    def __init__(self, model: Callable[P, m.Watch]):
        if not isinstance(model, type) or not issubclass(model, m.Watch):
            raise TypeError('Expected a watch model')
        self.model = model

    def __set_name__(self, owner: type[Module], name: str) -> None:
        self.name = name
        owner._registry.setdefault(owner.__name__.lower(), {})[name] = self.model

    @overload
    def __get__(self, module: None, owner: type[Module]) -> Self: ...

    @overload
    def __get__(self, module: Module, owner: type[Module]) -> Callable[P, AsyncGenerator[Row]]: ...

    def __get__(
        self, module: Module | None, owner: type[Module]
    ) -> Self | Callable[P, AsyncGenerator[Row]]:
        if module is None:
            return self

        async def subscribe(*args: P.args, **kwargs: P.kwargs) -> AsyncGenerator[Row]:
            async with aclosing(module._exchange.watch(self.model(*args, **kwargs))) as stream:
                async for event in stream:
                    yield event

        subscribe.__name__ = self.name
        sig = signature(self.model)
        if self.model is m.WatchOrderBook:
            depth = module._exchange.capabilities.watch_depth
            sig = sig.replace(
                parameters=[
                    p.replace(default=depth) if p.name == 'limit' else p
                    for p in sig.parameters.values()
                ]
            )
        vars(subscribe)['__signature__'] = sig
        return subscribe
