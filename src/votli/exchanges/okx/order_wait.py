"""Correlate one native submission with buffered events and exact read-only lookups."""

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from votli.core import transport
from votli.core.errors import RejectedError
from votli.core.events import caller_connected
from votli.core.rest import rows, text
from votli.core.streams import Gap, Ready
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.okx import algos, private, queries, split
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from contextlib import AsyncExitStack

    from votli.core.streams import Feed, Message, Queue
    from votli.exchanges.okx import client as api


# Allow buffered exchange pushes to arrive before an exact, read-only lookup.
PUSH_GRACE = 0.3


class NotReadyError(RejectedError):
    """The subscription was lost before the write reached the transport."""


def identify_protection(items: list[Row]) -> None:
    """Use distinct native labels for fixed-price attachments, including identical legs."""
    for item in items:
        for leg in rows(item.get('attachAlgoOrds', [])):
            leg.setdefault('attachAlgoClOrdId', 'P' + text(item['clOrdId'])[1:])


def verify_fixed(item: Row, leg: Row, actual: Row) -> None:
    sides = [name for name in ('tp', 'sl') if name + 'TriggerPx' in leg]
    expected = {
        'tdMode': item['tdMode'],
        'side': 'buy' if item['side'] == 'sell' else 'sell',
        'posSide': item['posSide'],
        'state': 'live',
        'ordType': 'oco' if len(sides) == 2 else 'conditional',
        'reduceOnly': 'true',
        'algoClOrdId': leg['attachAlgoClOrdId'],
    }
    if (
        not sides
        or any(actual.get(k) != v for k, v in expected.items())
        or actual.get('failCode') not in (None, '0')
        or actual.get('closeFraction')
        or number(actual.get('actualSz', '0'))
        or positive(actual.get('sz')) != positive(item['sz'])
    ):
        raise ValueError('Unconfirmed protection size or direction')
    for name in ('tp', 'sl'):
        trigger = name + 'TriggerPx'
        px = name + 'OrdPx'
        if name not in sides:
            if trigger in actual or px in actual:
                raise ValueError('Unexpected additional protection')
            continue
        if (
            actual.get(trigger + 'Type') != leg[trigger + 'Type']
            or positive(actual.get(trigger)) != positive(leg[trigger])
            or (actual.get(px) != leg[px] and positive(actual.get(px)) != positive(leg[px]))
        ):
            raise ValueError('Unconfirmed native trigger')


@dataclass
class Leg:
    item: Row
    result: Row
    execution: Row | None = None
    signals: dict[str, str] = field(default_factory=dict)

    @property
    def attachments(self) -> list[Row]:
        return rows(self.item.get('attachAlgoOrds', []))

    def observe(self, raw: Row, *, source: str) -> None:
        order = private.ordinary(raw, text(self.item['instId']))
        if (
            any(
                order.get(k) != self.item[k]
                for k in ('clOrdId', 'side', 'posSide', 'tdMode', 'ordType')
            )
            or order['ordId'] != self.result.get('ordId', order['ordId'])
            or positive(order['sz']) != positive(self.item['sz'])
            or ('px' in self.item and positive(order.get('px')) != positive(self.item['px']))
        ):
            raise ValueError('Unexpected order identity or terms')
        prior = self.execution
        if order['state'] == 'filled':
            positive(order.get('avgPx'))
        if prior and (
            (
                prior['state'] in private.TERMINAL
                and not (
                    self.filled and order['state'] == 'filled' and self.failed_attachment(order)
                )
            )
            or epoch_ms(order['uTime']) < epoch_ms(prior['uTime'])
            or number(order['accFillSz']) < number(prior['accFillSz'])
        ):
            return
        if self.failed_attachment(order):
            self.invalidate_readback()
        self.execution = order
        self.result.update(ordId=order['ordId'], execution=order, executionSource=source)

    def invalidate_readback(self) -> None:
        if self.result.get('protectionStatus') == 'live':
            self.result.pop('waitEnd', None)
            self.result.update(status='unknown', protectionStatus='unverified')

    def signal(self, raw: Row) -> None:
        if not queries.matches(raw, text(self.item['instId'])):
            raise ValueError('Unexpected strategy contract')
        label = text(raw.get('algoClOrdId'))
        oid = order_id(text(raw.get('algoId')))
        # Another batch leg may still be outstanding when this strategy changes.
        self.invalidate_readback()
        if self.signals.setdefault(label, oid) != oid:
            raise ValueError('Conflicting strategy identities')

    @property
    def filled(self) -> bool:
        return self.execution is not None and self.execution['state'] == 'filled'

    def failed_attachment(self, order: Row) -> bool:
        return bool(
            self.attachments
            and (
                order.get('failCode') not in (None, '0')
                or any(
                    r.get('failCode') not in (None, '0')
                    for r in rows(order.get('attachAlgoOrds', []))
                )
            )
        )

    def complete(self) -> bool:
        order = self.execution
        if not order or order['state'] not in private.TERMINAL:
            return False
        return (
            order['state'] != 'filled'
            or self.failed_attachment(order)
            or self.result.get('protectionStatus') == 'live'
            or all(leg['attachAlgoClOrdId'] in self.signals for leg in self.attachments)
        )

    async def verify(self, auth: api.Auth, terms: Row) -> None:
        symbol = text(self.item['instId'])
        if self.execution is None or self.execution['state'] not in private.TERMINAL:
            by = (
                {'ordId': text(self.result['ordId'])}
                if self.result.get('ordId')
                else {'clOrdId': text(self.item['clOrdId'])}
            )
            self.observe(await queries.detail(symbol, auth, **by), source='rest')
        order = self.execution
        if order is None or order['state'] != 'filled':
            return
        if self.attachments:
            await self.protections(auth, order, terms)
        if self.result['acknowledgementStatus'] == 'accepted':
            self.result['status'] = 'accepted'

    async def protections(self, auth: api.Auth, order: Row, terms: Row) -> None:
        if self.failed_attachment(order):
            self.result['protectionStatus'] = 'failed'
            raise ValueError('Exchange reported an attachment failure')
        matched: list[Row] = []
        self.result['protections'] = matched
        for leg in self.attachments:
            key = text(leg['attachAlgoClOrdId'])
            actual = await algos.detail(text(self.item['instId']), auth, algoClOrdId=key)
            if key in self.signals and self.signals[key] != actual['algoId']:
                raise ValueError('Strategy ID changed')
            if 'tpTriggerRatio' in leg or 'slTriggerRatio' in leg:
                split.verify_leg(
                    self.item, leg, actual, split.reported_price(order.get('avgPx')), terms
                )
            else:
                verify_fixed(self.item, leg, actual)
            matched.append(actual)
        prices = [split.reported_price(r['tpTriggerPx']) for r in matched if 'tpTriggerPx' in r]
        if len(set(prices)) == len(prices) and len({r['algoId'] for r in matched}) == len(matched):
            self.result['protectionStatus'] = 'live'
        else:
            raise ValueError('Ambiguous protection legs')


class Monitor:
    def __init__(self, items: list[Row]):
        self.items = {text(item['clOrdId']): item for item in items}
        self.parents = {
            text(leg['attachAlgoClOrdId']): key
            for key, item in self.items.items()
            for leg in rows(item.get('attachAlgoOrds', []))
        }
        self.sources: dict[str, tuple[Feed, Queue]] = {}

    async def arm(self, stack: AsyncExitStack, auth: api.Auth, symbol: str) -> None:
        pool = transport.account_pool('okx')
        channels = {'orders': private.PRIVATE}
        if self.parents:
            channels['orders-algo'] = private.BUSINESS
        async with asyncio.timeout(12):
            for channel, endpoint in channels.items():
                topic = channel + ':' + symbol
                feed = pool.feed(endpoint, login=private.Login(auth))
                queue = await stack.enter_async_context(
                    feed.listen(topic, notify=True, keep_open=pool.foreground)
                )
                self.sources[topic] = (feed, queue)
            for _, queue in self.sources.values():
                if not isinstance(await queue.get(), Ready):
                    raise NotReadyError('Subscription not confirmed')
        self.guard()

    def guard(self) -> None:
        present = caller_connected.get()
        if present is not None and not present():
            raise NotReadyError('Submitting client disconnected')
        try:
            self._check_sources()
        except ValueError:
            raise NotReadyError('Malformed pre-dispatch update') from None

    def _check_sources(self) -> None:
        for topic, (feed, queue) in self.sources.items():
            if queue.generation or topic not in feed.confirmed or feed.closed:
                raise NotReadyError('Subscription lost before dispatch')
            while not queue.empty():
                event = queue.get_nowait()
                if isinstance(event, (Gap, RejectedError, Ready)):
                    raise NotReadyError('Subscription reset before dispatch')
                for raw in rows(event.data.get('data')):
                    if (
                        str(raw.get('clOrdId')) in self.items
                        or str(raw.get('algoClOrdId')) in self.parents
                    ):
                        raise NotReadyError('Existing client ID')

    def update(self, msg: Message, legs: dict[str, Leg]) -> None:
        for raw in rows(msg.data.get('data')):
            if msg.topic.startswith('orders-algo:'):
                key = self.parents.get(str(raw.get('algoClOrdId')))
                if key and key in legs:
                    legs[key].signal(raw)
            elif leg := legs.get(str(raw.get('clOrdId'))):
                leg.observe(raw, source='ws')

    async def collect(self, legs: dict[str, Leg], auth: api.Auth, terms: Row) -> None:
        # One early lookup per leg. A later fill can independently need a strategy lookup.
        attempted: set[tuple[str, bool]] = set()
        clock = asyncio.get_running_loop().time
        due: dict[tuple[str, bool], float] = {}
        tasks = {asyncio.create_task(q.get()): q for _, q in self.sources.values()}
        try:
            while not all(leg.complete() for leg in legs.values()):
                pending = {
                    (key, leg.filled) for key, leg in legs.items() if not leg.complete()
                } - attempted
                now = clock()
                for phase in pending:
                    due.setdefault(phase, now + PUSH_GRACE)
                delay = min(due[p] for p in pending) - now if pending else None
                done, _ = await asyncio.wait(
                    tasks, timeout=delay, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    queue = tasks.pop(task)
                    msg = task.result()
                    if isinstance(msg, (Gap, Ready, RejectedError)) or queue.generation:
                        raise ValueError('Interrupted order stream')
                    self.update(msg, legs)
                    tasks[asyncio.create_task(queue.get())] = queue
                # Do not let unrelated stream traffic postpone the grace deadline.
                for key, leg in legs.items():
                    phase = (key, leg.filled)
                    if phase not in pending or leg.complete() or clock() < due[phase]:
                        continue
                    attempted.add(phase)
                    try:
                        await leg.verify(auth, terms)
                    except ValueError, RejectedError, OSError:
                        # A strategy may still be pending. Keep listening until the deadline.
                        pass
                    if leg.filled:
                        attempted.add((key, True))
                    if leg.complete():
                        leg.result['waitEnd'] = 'readback'

        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def finish(self, auth: api.Auth, results: list[Row], seconds: int, terms: Row) -> None:
        legs: dict[str, Leg] = {}
        for result in results:
            result['acknowledgementStatus'] = result['status']
            if result['status'] == 'rejected':
                continue
            key = text(result['clOrdId'])
            legs[key] = leg = Leg(self.items[key], result)
            result.update(
                status='unknown', protectionStatus='unverified' if leg.attachments else 'none'
            )
        if not legs:
            return
        try:
            async with asyncio.timeout(seconds):
                await self.collect(legs, auth, terms)
            reason = 'updates'
        except TimeoutError:
            reason = 'timeout'
        except ValueError, RejectedError, OSError:
            reason = 'interrupted'
        for leg in legs.values():
            if reason != 'updates':
                leg.invalidate_readback()
            if leg.result.get('waitEnd') == 'readback':
                continue
            leg.result['waitEnd'] = reason
            try:
                await leg.verify(auth, terms)
            except ValueError, RejectedError, OSError:
                pass
