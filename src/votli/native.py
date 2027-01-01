"""Shared request boundaries for native APIs without the CEX position model."""

from abc import abstractmethod
from collections.abc import Awaitable, Callable
from copy import deepcopy
from decimal import localcontext

from votli import models as m
from votli.auth.terminal import require_terminal
from votli.core.errors import InvalidRequestError, RejectedError, UnsupportedError
from votli.core.events import Exit, receipt_exit
from votli.core.values import Row
from votli.exchange import Exchange


type Send = Callable[[], Awaitable[Row]]


class Native(Exchange):
    @abstractmethod
    async def _read(self, req: m.Request) -> Row: ...

    async def _prepare(self, req: m.Write) -> Row:
        """Validate intent offline. Only --check or --submit may query public data."""
        raise UnsupportedError('Native preview unavailable', capability=req.operation)

    async def _authorize(self, req: m.Write, plan: Row, /) -> Send:
        """Verify scope and signing without dispatch. Return the single native request."""
        del plan
        raise UnsupportedError('Native submission unavailable', capability=req.operation)

    async def execute(self, request: m.Request) -> m.Result:
        self.capabilities.require(type(request))
        req = type(request).model_validate(request)
        events: list[Row] = []

        def record(data: Row) -> None:
            event = deepcopy(data) | {
                'venue': self.name,
                'product': self.product,
                'action': req.operation,
            }
            events.append(event)
            if self.sink:
                self.sink(deepcopy(event))

        with self.scope(), localcontext(prec=80):
            if isinstance(req, m.Write):
                code = await self._write(req, record)
            else:
                module = next(
                    group
                    for group, actions in self.operations.items()
                    if type(req) in actions.values()
                )
                if not self.capabilities.public(module, type(req)):
                    require_terminal()
                data = await self._read(req)
                record(data)
                code = Exit.UNKNOWN if data.get('status') == 'unknown' else Exit.OK
        return m.Result(venue=self.name, action=req.operation, code=code, events=tuple(events))

    async def _write(self, req: m.Write, record: Callable[[Row], None]) -> Exit:
        if req.submit and req.check:
            raise InvalidRequestError('Choose --check or --submit')
        if req.submit:
            require_terminal()
        plan = await self._prepare(req)
        record(plan | {'status': 'preview'})
        if not req.submit:
            return Exit.OK
        lookup = {'lookup': plan['lookup']} if 'lookup' in plan else {}
        try:
            send = await self._authorize(req, plan)
        except UnsupportedError:
            raise
        except ValueError, RejectedError, OSError, EOFError:
            record({'status': 'not_sent', 'warning': 'Authorization or preflight failed.'})
            return Exit.FAILED
        try:
            result = await send()
        except ValueError, OSError:
            result = {'status': 'unknown'}
        code = receipt_exit(result.get('status'))
        if code == Exit.UNKNOWN:
            result = result | {'status': 'unknown'}
        record(lookup | result)
        return code
