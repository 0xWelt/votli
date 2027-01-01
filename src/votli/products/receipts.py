"""Identifiers, acknowledgements and follow-up queries for native orders."""

import re
from dataclasses import dataclass
from shlex import quote as shell_quote
from typing import TYPE_CHECKING

from votli.core.events import emit, receipt_exit
from votli.core.values import Row, number, positive


if TYPE_CHECKING:
    from collections.abc import Sequence
    from decimal import Decimal


def venue_prefix(venue: str, product: str) -> str:
    scope = '' if product == 'usdt_perpetual' else f' --product {product}'
    return f'vt --venue {venue}{scope}'


def trade_prefix(venue: str, product: str) -> str:
    return venue_prefix(venue, product) + ' trade'


def order_id(value: str) -> str:
    if not re.fullmatch('[1-9][0-9]{0,31}', value):
        raise ValueError('无效的 ordId')
    return value


def client_id(value: str) -> str:
    if not re.fullmatch('[a-zA-Z0-9]{1,32}', value):
        raise ValueError('无效的 clOrdId')
    return value


def identify(items: list[Row], seed: str) -> list[Row]:
    legs = items[0].get('attachAlgoOrds')
    if (
        len(items) == 1
        and isinstance(legs, list)
        and legs
        and ('tpTriggerRatio' in legs[0] or 'slTriggerRatio' in legs[0])
    ):
        attached = [
            leg | {'attachAlgoClOrdId': f'{seed[:29]}S{i:02d}'} for i, leg in enumerate(legs)
        ]
        return [items[0] | {'clOrdId': seed, 'attachAlgoOrds': attached}]
    if 'algoId' in items[0]:
        return items
    if items[0].get('ordType') in ('conditional', 'oco'):
        return [items[0] | {'algoClOrdId': seed}]
    if 'ordId' in items[0]:
        return items
    return [
        item | {'clOrdId': seed if len(items) == 1 else f'{seed[:30]}{i:02d}'}
        for i, item in enumerate(items, 1)
    ]


def references(items: list[Row], status: str) -> list[Row]:
    return [
        {key: item[key] for key in ('clOrdId', 'ordId', 'algoId', 'algoClOrdId') if key in item}
        | {'status': status}
        for item in items
    ]


def remaining(row: Row) -> Decimal:
    filled = number(row.get('accFillSz'))
    total = positive(row.get('sz'))
    if filled >= total or row.get('state') != ('partially_filled' if filled else 'live'):
        raise ValueError('订单不在有效挂单状态或累计成交量异常')
    return total - filled


@dataclass(frozen=True, kw_only=True)
class OrderRef:
    order_id: str | None = None
    client_id: str | None = None

    def reference(self, *, algo: bool) -> Row:
        if self.client_id and self.order_id:
            return {'previousOrdId': self.order_id, 'clOrdId': self.client_id}
        if self.order_id:
            return {'algoId' if algo else 'ordId': self.order_id}
        if self.client_id:
            return {'algoClOrdId' if algo else 'clOrdId': self.client_id}
        return {}


@dataclass(frozen=True)
class Ack:
    status: str = 'unknown'
    order_id: str | None = None
    code: str | None = None
    amend_id: str | None = None


def report_orders(
    items: Sequence[OrderRef],
    acks: list[Ack],
    *,
    venue: str,
    product: str,
    action: str,
    symbol: str,
    algo: bool = False,
    client_lookup: bool = True,
    lookup_suffix: str = '',
) -> int:
    if len(acks) != len(items):
        acks = [Ack()] * len(items)
    ids = [a.order_id for a in acks if a.order_id]
    if len(set(ids)) != len(ids):
        acks = [Ack()] * len(items)
    states = {ack.status for ack in acks}
    status = 'unknown' if 'unknown' in states else acks[0].status if len(states) == 1 else 'partial'
    results = []
    symbol_arg = shell_quote(symbol)
    for leg, ack in zip(items, acks, strict=True):
        ref = leg.reference(algo=algo)
        if product == 'spot' and leg.order_id and leg.client_id:
            ref['originalLookup'] = (
                f'{trade_prefix(venue, product)} get-order --symbol {symbol_arg} --order-id {leg.order_id}'
            )
        if ack.order_id:
            ref['algoId' if algo else 'ordId'] = ack.order_id
        if ack.code is not None:
            ref['code'] = ack.code
        if ack.status in ('accepted', 'unknown'):
            prefix = trade_prefix(venue, product) + ' '
            which = 'algo-' if algo else ''
            oid = ack.order_id or (None if leg.client_id else leg.order_id)
            if oid or (leg.client_id and client_lookup):
                option = 'id' if algo else 'order-id'
                flag = option if oid else 'client-id'
                ref['lookup'] = (
                    f'{prefix}get-{which}order --symbol {symbol_arg} --{which}{flag} {oid or leg.client_id}{lookup_suffix}'
                )
            else:
                ref['lookup'] = f'{prefix}get-open-{which}orders --symbol {symbol_arg}'
                if not client_lookup:
                    ref['fillsLookup'] = f'{prefix}get-fills --symbol {symbol_arg}'
        results.append(ref | {'status': ack.status})
    emit(
        venue=venue,
        action=action,
        instId=symbol,
        status=status,
        results=results,
        warning='Check order status, fills, positions and protection before further action. Never automatically retry.',
    )
    return receipt_exit(status)
