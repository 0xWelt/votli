"""Shared request boundaries for native APIs with venue-specific request models."""

from abc import abstractmethod
from collections.abc import Awaitable, Callable

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.events import Exit, emit, receipt_exit
from votli.core.exchange import Exchange
from votli.core.values import Row
from votli.products.history import export_history


type Send = Callable[[], Awaitable[Row]]


def batch_result(results: list[Row]) -> Row:
    """Keep every outcome, with uncertainty taking precedence over partial success."""
    states = {item.get('status') for item in results}
    if not states or not states <= {'accepted', 'rejected', 'partial'}:
        status = 'unknown'
    else:
        status = results[0]['status'] if len(states) == 1 else 'partial'
    return {'status': status, 'results': results}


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

    def _event(self, request: m.Request, data: Row, /) -> Row:
        event = super()._event(request, data)
        if isinstance(request, m.Exportable):
            return export_history(event, request.export_dir)
        return event

    async def _dispatch(self, request: m.Request) -> int:
        if isinstance(request, m.Write):
            return await self._write(request)
        module = next(
            group for group, actions in self.operations.items() if type(request) in actions.values()
        )
        if not self.capabilities.public(module, type(request)):
            require_terminal()
        data = await self._read(request)
        emit(**data)
        return Exit.UNKNOWN if data.get('status') == 'unknown' else Exit.OK

    async def _write(self, req: m.Write) -> Exit:
        if req.submit:
            require_terminal()
        plan = await self._prepare(req)
        emit(**(plan | {'status': 'preview'}))
        if not req.submit:
            return Exit.OK
        lookup = {k: plan[k] for k in ('lookup', 'lookups') if k in plan}
        try:
            send = await self._authorize(req, plan)
        except UnsupportedError:
            raise
        except ValueError, RejectedError, OSError, EOFError:
            emit(status='not_sent', warning='Authorization or preflight failed.')
            return Exit.FAILED
        try:
            result = await send()
        except ValueError, OSError:
            result = {'status': 'unknown'}
        code = receipt_exit(result.get('status'))
        if code == Exit.UNKNOWN:
            result = result | {'status': 'unknown'}
        emit(**(lookup | result))
        return code
