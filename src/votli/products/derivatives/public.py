"""Market-only derivatives have no account context or signing path."""

from abc import abstractmethod
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.products.derivatives.base import Contract


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


class PublicContract(Contract):
    @staticmethod
    def validate_client_id(value: str) -> str:
        del value
        raise UnsupportedError('No public client order IDs')

    @staticmethod
    async def _permissions() -> int:
        raise UnsupportedError('No account scope')

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        raise UnsupportedError('Public market data only', capability=args.operation)

    @staticmethod
    @abstractmethod
    async def _ticker(spec: dm.Instrument) -> Row: ...

    @classmethod
    async def _read(cls, args: dm.ReadRequest) -> int:
        if not isinstance(args, m.GetTicker):
            raise UnsupportedError('No private queries')
        spec = await cls._instrument(args.symbol)
        emit(action=args.operation, instId=spec.symbol, data=[await cls._ticker(spec)])
        return 0
