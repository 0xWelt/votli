---
name: gate-api
description: Use for Gate v4 cash spot and perpetual orders, market rules, authorized account queries and receipt checks.
---

# Gate

The [public liquidation channel](https://www.gate.com/docs/developers/futures/ws/en/#public-liquidate-order-notification) accepts a contract list. Each push can contain multiple orders for one contract. Read the signed size and order price directly. No execution price or liquidated position side is inferred.

For [contract statistics](https://www.gate.com/docs/developers/futures/ws/en/#contract-stats-notification), `timestamp` is the native five-minute statistic time. `pushedAt` is the separate notification time.

For [candlesticks](https://www.gate.com/docs/developers/futures/ws/en/#candlesticks-notification), subscribe by interval and one contract. `v` is in contracts. Only the venue's `w` flag confirms a closed bar. Preserve the native seven-day window.

Use [V2 depth](https://www.gate.com/docs/developers/futures/ws/en/#order-book-v2-update-notification) snapshots and the `U` to `u` update range. Check the watch and single-read depth limits separately. Discard a book with a missing range.

The [ticker stream](https://www.gate.com/docs/developers/futures/ws/en/#tickers-notification) lacks best bid and ask. Use the REST ticker for those fields. Read funding from `funding_rate` and require the venue's next application timestamp. Do not treat `total_size` as the five-minute open-interest observation.

For [USDT futures trades](https://www.gate.com/docs/developers/futures/ws/en/#trades-notification), request decimal size on the socket. The sign of `size` gives the taker direction. Preserve fractional contracts and use the trade timestamp `create_time_ms`.

The [option account book](https://www.gate.com/docs/developers/apiv4/en/options/) has no contract filter or guaranteed unique ID. Preserve repeated entries, fractional seconds and structured contract references. Omit free-form remarks. Distinguish POINT from USDT. Offset pages can shift during account activity.

## Cash spot

Use `--venue gate --product spot` for regular pairs like `BTC_USDT` in the spot account. Market buys take quote, market sells take base. Verify order IDs and account type separately for fills. [Spot v4](https://www.gate.com/docs/developers/apiv4/en/spot/)

Request [perpetual tiers](https://raw.githubusercontent.com/gateio/gateapi-python/master/docs/FuturesApi.md#list_futures_risk_limit_tiers) or [delivery tiers](https://raw.githubusercontent.com/gateio/gateapi-python/master/docs/DeliveryApi.md#list_delivery_risk_limit_tiers) by exact contract. The risk limit is a position value. Keep the maintenance deduction absent when omitted.

For [contract statistics](https://www.gate.com/docs/developers/apiv4/en/futures/), use `lsr_account` for holders and `top_lsr_account` or `top_lsr_size` for the top trader population. Keep taker ratios separate.

## Perpetuals

Keep native Han characters in USDT contract names. Encode the contract as a path segment. Follow the [Gate signature rules](https://www.gate.com/docs/developers/apiv4/en/#api-signature-string-generation) for the unescaped query string in its original order.

Follow the [Votli skill](../votli/SKILL.md). Inspect `vt --venue gate capabilities`. Keep BTC_USDT on the USDT route and the inverse BTC_USD contract on the BTC route for every preflight, write and lookup. Gate returns decimal contracts when the decimal size header is set. Check each contract's size increment and multiplier separately. Never assume a quantity is in base currency. Verify futures access and position mode separately from API key write authority.

[Gate futures](https://www.gate.com/docs/developers/apiv4/en/futures/) · [Authentication](https://www.gate.com/docs/developers/apiv4/en/#authentication)

Verify single or dual mode before sending. A positive signed size buys and a negative signed size sells. In dual mode the reduce-only flag determines which side is reduced. Preserve the requested closing quantity. Use a full close only when explicitly authorized for the entire position. Fixed entry protection and a standalone plan-close trigger are distinct. Check the trigger rule, basis, contract amount and expiry. Do not infer an OCO pair. When amending a limit order, a new total at or below filled size would cancel the remainder. Stop in that case.

Preserve signed size and reduce-only semantics in single mode. Split positions are unsupported.

[Futures depth](https://www.gate.com/docs/developers/apiv4/en/futures/) reports contract sizes and update times in seconds. Spot timestamps use milliseconds.

Public [futures trades](https://www.gate.com/docs/developers/apiv4/en/futures/) use signed contracts and fractional seconds. [Spot trades](https://www.gate.com/docs/developers/apiv4/en/spot/) have explicit side and fractional milliseconds.

Use [contract statistics](https://www.gate.com/docs/developers/apiv4/en/futures/) for interval open interest in contracts.

Use [wallet fees](https://www.gate.com/docs/developers/apiv4/en/wallet/). Select the pair or settlement coin.

[AutoOrder trail orders](https://www.gate.com/docs/developers/apiv4/en/futures/#create-trail-order) have independent order IDs and price types. Read and stop them through the trail namespace only. Use percent suffixes for percentage callbacks.

Use [batch_amend_orders](https://www.gate.com/docs/developers/apiv4/en/futures/) with up to ten distinct order IDs. Keep each original sign and check quantity against fills.

[Update position margin](https://www.gate.com/docs/developers/apiv4/en/futures/) using the mode-specific endpoint and signed change. Hedge mode also requires dual_side.

The [BTC inverse contract](https://www.gate.com/help/futures/futures/22144) has a USD 1 face value. Use the `btc` settlement path for both public and signed requests. Never infer this face value from the direct contracts’ multiplier.

Use the [delivery endpoints](https://github.com/gateio/gateapi-python/blob/master/docs/DeliveryApi.md) for one-way USDT contracts. Use whole signed quantities. Check `expire_time` in seconds and `in_delisting`. Read [position size](https://github.com/gateio/gateapi-python/blob/master/docs/DeliveryContract.md) as total longs. Do not assume a missing client lookup proves rejection.

See the [options API](https://github.com/gateio/gateapi-python/blob/master/docs/OptionsApi.md), [contract terms](https://github.com/gateio/gateapi-python/blob/master/docs/OptionsContract.md) and [order schema](https://github.com/gateio/gateapi-python/blob/master/docs/OptionsOrder.md). Preserve signed whole quantities, price increments and the contract multiplier. The text reference cannot replace the numeric ID in an order lookup. Confirm fills independently.

Use the signed [wallet schedule](https://www.gate.com/docs/developers/apiv4/en/wallet/) with `delivery_*` fields for dated contracts. The [options account](https://www.gate.com/docs/developers/apiv4/en/options/) verifies read access but does not expose a key trading grant. A public option contract schedule cannot verify account discounts.

[Spot fills](https://www.gate.com/docs/developers/apiv4/en/spot/) use an order-end window. The account filter is deprecated. Match order IDs before attributing cash fills, and retain fractional milliseconds. A bounded execution view may omit trades on older or still-open orders.

Use [finished spot orders](https://www.gate.com/docs/developers/apiv4/en/spot/#list-orders) with the explicit spot account and a window based on order end. Check finish_as and filled_amount before reporting a complete fill.

[Spot account history](https://www.gate.com/docs/developers/apiv4/en/spot/#query-spot-account-transaction-history) takes seconds and returns millisecond entries. Prefer the account code and keep account changes separate from trade totals.

[Patch a cash limit](https://www.gate.com/docs/developers/apiv4/en/spot/#amend-single-order) with explicit account and currency pair. Keep the new total above cumulative fills and check the returned order. Never use an empty protection object for an ordinary edit.

Check the native [batch fields](https://www.gate.com/docs/developers/apiv4/en/spot/#batch-place-orders) separately for placement, amendment and cancellation. Each leg must identify the cash account and currency pair. Match results by text or exchange ID.

Always specify both the spot account and one currency pair on [bulk cancellation](https://www.gate.com/docs/developers/apiv4/en/spot/). A missing account can affect margin or unified orders.

For [spot limit orders](https://www.gate.com/announcements/article/51168), use [explicit trigger and execution prices](https://www.gate.com/docs/developers/apiv4/en/spot/) in each requested stop object. Omitting a price is not a verified market instruction.

[Spot price orders](https://www.gate.com/docs/developers/apiv4/en/spot/#create-a-price-triggered-order) use normal for cash and require an execution price. The source field is not a client ID. Reconcile the strategy ID separately from the fired order. Without a receipt, an open list alone cannot rule out a trigger.

The [spot batch API](https://www.gate.com/announcements/article/51168) accepts stop objects per limit order. Verify all execution prices before sending the array.

Use distinct [perpetual history](https://www.gate.com/docs/developers/apiv4/en/futures/) scopes. Read ordinary orders by time range, finished price orders by offset, and finished trailing orders by page number. Keep microsecond precision in raw data and interpret trade_id as a child order reference only on a triggered price order.

[Delivery histories](https://www.gate.com/docs/developers/apiv4/en/delivery/) use finished orders, price orders and the delivery trade list. Canceled orders with no fills expire from history after ten minutes. Read only explicitly attributed ledger rows. The position-close list has no cursor. A saturated list cannot establish a complete history.

Delivery writes use signed whole contract counts in `size`. Use one-way mode, check the live leverage against margin mode and keep price orders separate from ordinary orders. A native full exit sets `close` on a zero-size IOC. Recheck the position after acknowledgement.

[Option history](https://www.gate.com/docs/developers/apiv4/en/options/) keeps the underlying and contract together. The close endpoint has no cursor. Do not assign account ledger comments to an option series.

[Option edits](https://www.gate.com/docs/developers/apiv4/en/options/) require both price and whole size. Keep the original sign and check the order again. The meaning of size after partial fills is not specified, so do not guess.

[Bulk cancellation](https://www.gate.com/docs/developers/apiv4/en/options/) must include the exact option contract. Check the IDs in the response against the open orders observed before the write.

[Full option closes](https://github.com/gateio/gateapi-python/blob/master/docs/OptionsOrder.md) use zero size, close=true and market IOC. Verify the remaining net position and use numeric order IDs for detail. A text tag does not support direct lookup.
