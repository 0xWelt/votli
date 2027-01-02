"""Machine-readable CLI results. Never confuse exchange codes with process exits."""

import json
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Never

from votli.core.errors import InvalidRequestError
from votli.core.events import Exit, receipt_exit


if TYPE_CHECKING:
    from votli.core.values import Row


MESSAGES = {
    Exit.REJECTED: '交易所明确拒绝委托。',
    Exit.PARTIAL: '仅部分委托受理，请逐笔核对。',
    Exit.INTERRUPTED: '操作中断，请先核对终端记录。',
}


DEFAULT_VENUE = 'okx'
LOCAL_ACTIONS = ('capabilities', 'status', 'login', 'logout', 'skill')


def fail(message: str = '参数无效。') -> Never:
    raise InvalidRequestError(message)


def output(fields: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(fields, ensure_ascii=False, allow_nan=False, indent=2) + '\n')
    sys.stdout.flush()


@dataclass
class Response:
    """One invocation, one final JSON object. Keep live plans visible before sending."""

    venue: str | None = None
    action: str | None = None
    product: str = 'usdt_perpetual'
    transport: str | None = None
    write: bool = False
    submitting: bool = False
    capability: str | None = None
    events: list[Row] = field(default_factory=list)
    result: Row = field(default_factory=dict)

    def record(self, event: Row) -> None:
        if self.submitting and (event.get('status') == 'preview' or 'change' in event):
            self.events.append(event)
            sys.stderr.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n')
            sys.stderr.flush()
        else:
            self.result = event

    def _unknown(self) -> dict[str, str]:
        if self.result.get('replyRequired') is True:
            return {
                'nextAction': 'owner_review',
                'message': '等待本人复核。立即停止所有请求，包括只读查询。',
            }
        if self.submitting:
            return {
                'nextAction': 'reconcile',
                'message': '提交结果未知，先只读核对相关记录。禁止直接重试。',
            }
        return {
            'nextAction': 'inspect_read',
            'message': '查询结果不完整或暂不可用，无法据此确认状态。',
        }

    def finish(self, code: int, message: str | None = None) -> int:
        payload = self.payload(code, message)
        output(payload)
        result = payload['exitCode']
        assert isinstance(result, int)
        return result

    def payload(self, code: int, message: str | None = None) -> Row:
        status = self.result.get('status')
        # Cancellation can arrive after an adapter recorded a receipt. Never lose it.
        if self.submitting and status in ('accepted', 'rejected', 'partial', 'unknown'):
            code = receipt_exit(status)
            message = None
        elif self.submitting and self.events and status is None and code != Exit.UNSUPPORTED:
            # A plan was shown, but there is no affirmative preflight failure or receipt.
            # Do not infer that a write was never sent or that it is safe to retry.
            status = 'unknown'
            code = Exit.UNKNOWN
            message = None
        outcome = Exit(code)
        if status is None:
            if outcome == Exit.OK:
                status = 'ok'
            elif outcome == Exit.INVALID_ARGUMENTS:
                status = 'invalid_arguments'
            elif self.submitting or outcome == Exit.UNSUPPORTED:
                status = 'not_sent'
            elif outcome == Exit.INTERRUPTED:
                status = 'interrupted'
            else:
                status = 'failed'
        error = None
        if outcome != Exit.OK:
            reason = (
                'not_sent'
                if status == 'not_sent' and outcome == Exit.FAILED
                else outcome.name.lower()
            )
            error = {'code': reason, 'message': message or MESSAGES.get(outcome, '操作失败。')}
            if outcome == Exit.UNKNOWN:
                error.update(self._unknown())
            if outcome == Exit.UNSUPPORTED and self.capability:
                error['capability'] = self.capability
        return self.result | {
            **({'product': self.product} if self.product != 'usdt_perpetual' else {}),
            'schemaVersion': 1,
            'ok': outcome == Exit.OK,
            'venue': self.result.get('venue', self.venue),
            'action': self.result.get('action', self.action),
            'status': status,
            'exitCode': int(outcome),
            'error': error,
            'events': self.events,
        }
