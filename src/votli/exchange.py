"""Session lifecycle and typed module bindings shared across trading venues."""

from abc import ABC, abstractmethod
from inspect import signature
from typing import TYPE_CHECKING, ClassVar, Literal, Self, overload

from votli import models as m
from votli import transport


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextvars import Token

    from votli.cex.common import Row


type ExchangeKind = Literal['cex', 'dex', 'prediction']


class InvalidRequestError(ValueError):
    """A command-level validation failure before any requests are sent."""


Registry = dict[str, dict[str, type[m.Request]]]


class Exchange(ABC):
    """A session belongs to one exchange. Opening it performs no account lookup."""

    name: ClassVar[str]
    capabilities = m.Features()
    kind: ClassVar[ExchangeKind]
    product: ClassVar[str]
    operations: ClassVar[Registry]

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        self.sink = sink
        self.pool: transport.Pool | None = None

    @classmethod
    def network(cls) -> transport.Network:
        return transport.Network(frozenset())

    async def __aenter__(self) -> Self:
        if self.pool is not None:
            raise RuntimeError('Already open')
        self.pool = transport.Pool(self.network())
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self.pool is not None:
            await self.pool.session.close()
            self.pool = None

    def scope(self) -> Token[transport.Pool]:
        if self.pool is None:
            raise RuntimeError('Open the exchange with async with')
        return transport.bind(self.pool)

    @abstractmethod
    async def execute(self, request: m.Request) -> m.Result: ...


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
