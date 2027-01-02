"""Shared command contracts. Preserve native decimal spelling until adapter validation."""

from calendar import monthrange
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_snake

from votli.core.values import positive


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True, hide_input_in_errors=True)


class QuantityUnit(StrEnum):
    CONTRACT = 'contract'
    BASE = 'base'

    @property
    def requires_explicit(self) -> bool:
        return self == QuantityUnit.BASE


class Quantity(Model):
    unit: QuantityUnit
    value: Decimal = Field(gt=0, allow_inf_nan=False)


class Product(Model):
    """A native market identifier belongs to one venue and product family."""

    venue: str
    product: str
    symbol: str


class Pair(Product):
    base: str
    quote: str


class PriceBand(Model):
    minimum: Decimal = Field(ge=0)
    maximum: Decimal | None
    tick: Decimal = Field(gt=0)


class Result(Model):
    venue: str
    action: str
    code: int
    events: tuple[dict[str, object], ...]

    @property
    def final(self) -> dict[str, object]:
        return self.events[-1]


class Request(Model):
    """A native operation. Keep business fields identical for Python and Typer."""

    model_config = ConfigDict(revalidate_instances='always')

    @property
    def operation(self) -> str:
        return to_snake(type(self).__name__)


class Symbol(Request):
    symbol: str


type AssetFilter = Annotated[
    str, Field(max_length=32, pattern=r'^[A-Za-z0-9\u3400-\u9fff]+(\([A-Za-z0-9]+\))?$')
]


class GetInstruments(Request):
    base: AssetFilter | None = None
    search: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9._()\u3400-\u9fff-]{1,64}$')


class GetInstrument(Symbol):
    pass


class GetFundingRate(Symbol):
    pass


class TimeBounds(Model):
    start_time: int | None = Field(default=None, ge=1_000_000_000_000, lt=10_000_000_000_000)
    end_time: int | None = Field(default=None, ge=1_000_000_000_000, lt=10_000_000_000_000)

    def window(self) -> tuple[int, int] | None:
        if self.start_time is None and self.end_time is None:
            return None
        if self.start_time is None or self.end_time is None or self.start_time >= self.end_time:
            raise ValueError('Provide increasing start-time and end-time in milliseconds')
        return self.start_time, self.end_time


class GetFundingRateHistory(Symbol, TimeBounds):
    limit: int = Field(default=20, ge=1)


class Watch(Request):
    max_events: int | None = Field(default=None, ge=1)
    duration: int | None = Field(default=None, ge=1, le=86400)
    follow: bool = False

    def bounds(self) -> tuple[int | None, int | None]:
        if self.follow:
            if self.max_events is not None or self.duration is not None:
                raise ValueError('Use --follow alone or specify finite bounds')
            return None, None
        return (self.max_events if self.duration else self.max_events or 1), self.duration or 30


class PublicWatch(Watch):
    """One native subscription with independent state for each instrument."""

    symbol: str | tuple[str, ...]

    @property
    def symbols(self) -> tuple[str, ...]:
        return (self.symbol,) if isinstance(self.symbol, str) else self.symbol


class WatchTrades(PublicWatch):
    pass


class WatchOrders(Watch, Symbol):
    pass


class WatchAlgoOrders(Watch, Symbol):
    pass


class WatchFills(Watch, Symbol):
    pass


class WatchPositions(Watch, Symbol):
    pass


class WatchBalance(Watch):
    pass


class WatchTicker(PublicWatch):
    pass


class WatchMarkPrice(PublicWatch):
    pass


class WatchIndexPrice(PublicWatch):
    pass


class WatchFundingRate(PublicWatch):
    pass


class WatchCandles(PublicWatch):
    interval: str = '1h'


class WatchOpenInterest(PublicWatch):
    pass


class WatchLiquidations(Watch):
    symbol: str | tuple[str, ...] | None = None

    @property
    def symbols(self) -> tuple[str, ...]:
        if self.symbol is None:
            return ()
        return (self.symbol,) if isinstance(self.symbol, str) else self.symbol


class WatchOrderBook(PublicWatch):
    limit: int = Field(default=5, ge=1)


class GetRecentTrades(Symbol):
    limit: int = Field(default=20, ge=1)


class GetOrderBook(Symbol):
    limit: int = Field(default=5, ge=1)


class GetCandles(Symbol, TimeBounds):
    interval: str = '1h'
    limit: int = Field(default=100, ge=1)


class GetFeeRates(Symbol):
    pass


class GetOpenInterest(Symbol):
    pass


class GetMarkPrice(Symbol):
    pass


class GetIndexPrice(Symbol):
    pass


class GetTicker(Symbol):
    action: ClassVar = 'ticker'


class GetPermissions(Request):
    pass


class GetBalance(Request):
    asset: str | None = Field(default=None, pattern=r'^[A-Z0-9]{1,32}$')
    action: ClassVar = 'balance'


class GetPositions(Symbol):
    action: ClassVar = 'positions'


class Recent(Symbol):
    limit: int = 20


class GetFills(Recent):
    action: ClassVar = 'fills'


class GetOpenOrders(Recent):
    action: ClassVar = 'pending'
    ordinary_only: bool = False


class Exportable(Request):
    export_dir: str | None = None


class Archive(Symbol, Exportable):
    action: ClassVar = 'history'
    kind: ClassVar[str]


class WindowedArchive(Archive, TimeBounds):
    def check_window(self, now: int, days: int, retention: int | None = None) -> None:
        if bounds := self.window():
            start, end = bounds
            if end > now or end - start > days * 86_400_000:
                raise ValueError(f'Select a past window of at most {days} days')
            if retention and start < now - retention * 86_400_000:
                raise ValueError(f'Select a window within the last {retention} days')

    def check_months(self, now_ms: int, months: int) -> None:
        if not (bounds := self.window()):
            return
        now = datetime.fromtimestamp(now_ms // 1000, UTC)
        year, month = divmod(now.year * 12 + now.month - 1 - months, 12)
        first = now.replace(
            year=year, month=month + 1, day=min(now.day, monthrange(year, month + 1)[1])
        )
        if bounds[0] < int(first.timestamp()) * 1000 + now_ms % 1000:
            raise ValueError(f'History retains at most {months} calendar months')


class GetFillHistory(WindowedArchive):
    kind = 'fills'


class GetOrderHistory(WindowedArchive):
    kind = 'orders'


class GetBills(Archive):
    kind = 'bills'


class GetOrder(Symbol):
    action: ClassVar = 'detail'
    order_id: str | None = None
    client_id: str | None = None


type Execution = Literal['native', 'native_batch', 'single_or_batch', 'calculated_batch']


class WaitForOrders(Model):
    wait: bool = False
    timeout: int | None = Field(default=None, ge=1, le=300)


class Write(Request):
    execution: ClassVar[Execution] = 'native'
    submit: bool = False
    check: bool = False

    @field_validator('quantity', check_fields=False)
    @classmethod
    def positive_quantity(cls, value: str | None) -> str | None:
        """Validate explicit sizes before any native preflight, preserving their spelling."""
        if value is not None:
            positive(value)
        return value


def decimal_text(value: object) -> object:
    """Accept exact Python decimals as well as the CLI's original decimal spelling."""
    if not isinstance(value, Decimal):
        return value
    if not value.is_finite() or value.adjusted() >= 18 or int(value.as_tuple().exponent) < -18:
        raise ValueError('Invalid decimal precision')
    return format(value, 'f')


type Amount = Annotated[str | Decimal, BeforeValidator(decimal_text)]


TimeInForce = Literal['gtc', 'ioc', 'fok', 'gtd']


type OrderPrecheck = Literal['margin_change', 'margin_rates', 'order_preview', 'test_order']


class Precheck(Model):
    """Explicit signed estimate. Never combined with public checks or live writes."""

    precheck_feature: ClassVar[Literal['order_precheck', 'amend_precheck']] = 'order_precheck'
    precheck: bool = Field(default=False, exclude_if=lambda value: not value)


class ClientReference(Model):
    client_id: str | None = None


class LimitPolicy(Model):
    batch: ClassVar[bool] = False
    post_only: bool = False
    time_in_force: TimeInForce | None = None

    @property
    def tif(self) -> TimeInForce:
        return self.time_in_force or 'gtc'


class FixedProtection(Model):
    source_requires_trigger: ClassVar[bool] = True
    tp: Amount | None = None
    sl: Amount | None = None
    tp_type: Literal['last', 'mark'] | None = None
    sl_type: Literal['last', 'mark'] | None = None
    tp_limit: Amount | None = None
    sl_limit: Amount | None = None

    @property
    def has_limits(self) -> bool:
        return self.tp_limit is not None or self.sl_limit is not None

    @property
    def limit_only(self) -> bool:
        return (
            self.has_limits
            and (self.tp is None or self.tp_limit is not None)
            and (self.sl is None or self.sl_limit is not None)
        )

    def validate_legs(self) -> None:
        for trigger, source, limit in (
            (self.tp, self.tp_type, self.tp_limit),
            (self.sl, self.sl_type, self.sl_limit),
        ):
            if trigger is None and (
                limit is not None or (source is not None and self.source_requires_trigger)
            ):
                raise ValueError(
                    'An execution price or trigger source requires the corresponding trigger'
                )
            if limit is not None:
                positive(limit)


CancelKind = Literal['ordinary', 'algo', 'trigger', 'tp-sl', 'all']


class CancelAllOrders(Write, Symbol):
    order_kind: CancelKind
