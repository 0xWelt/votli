"""Shared request boundaries for native APIs without the CEX position model."""

from abc import abstractmethod
from copy import deepcopy
from decimal import localcontext
from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.runtime import Exit, UnsupportedError, require_terminal
from votli.exchange import Exchange


if TYPE_CHECKING:
    from votli.cex.common import Row


class Native(Exchange):
    @abstractmethod
    async def _read(self, req: m.Request) -> Row: ...

    async def execute(self, request: m.Request) -> m.Result:
        self.capabilities.require(type(request))
        req = type(request).model_validate(request)
        if isinstance(req, m.Write):
            raise UnsupportedError('Native submission unavailable', capability=req.operation)
        module = next(
            group for group, actions in self.operations.items() if type(req) in actions.values()
        )
        if not self.capabilities.public(module, type(req)):
            require_terminal()
        with self.scope(), localcontext(prec=80):
            data = await self._read(req)
        event = data | {'venue': self.name, 'product': self.product, 'action': req.operation}
        if self.sink:
            self.sink(deepcopy(event))
        return m.Result(
            venue=self.name,
            action=req.operation,
            code=Exit.UNKNOWN if data.get('status') == 'unknown' else Exit.OK,
            events=(event,),
        )
