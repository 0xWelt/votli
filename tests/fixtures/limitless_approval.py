from typing import TYPE_CHECKING

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row


def rpc(value: str | int) -> Row:
    return {
        'id': 1,
        'jsonrpc': '2.0',
        'result': value if isinstance(value, str) else f'0x{value:064x}',
    }


def funds(
    *,
    amount: int = 5500000,
    approved: int = 1,
    allowance: int = 7700000,
    fee: int = 900000,
    shares: int = 11000000,
) -> list[Row]:
    return [
        rpc('0x2105'),
        rpc('0xabc'),
        rpc(amount),
        rpc(approved),
        rpc(allowance),
        rpc(fee),
        rpc(shares),
    ]


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'limitless', 'api.limitless.exchange', 'mainnet.base.org')
