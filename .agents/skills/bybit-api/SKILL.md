---
name: bybit-api
description: Use for Bybit V5 cash spot and USDT perpetual orders, market rules, authorized account queries and receipt checks.
---

# Bybit V5

[All liquidation](https://bybit-exchange.github.io/docs/v5/websocket/public/all-liquidation) requires a symbol. `S` describes the liquidated position (`Buy` means long). `p` is the bankruptcy price.

For [klines](https://bybit-exchange.github.io/docs/v5/websocket/public/kline), only `confirm=true` marks a closed bar. The `M` interval is calendar monthly.

For [linear depth](https://bybit-exchange.github.io/docs/v5/websocket/public/orderbook), use the native update ID `u`. A snapshot replaces the entire book. The cross sequence `seq` may skip values.

The [linear ticker](https://bybit-exchange.github.io/docs/v5/websocket/public/ticker) sends a snapshot followed by deltas. Missing fields on a delta retain their previous values. Keep `openInterest` (both sides) and `singleOpenInterest` distinct.

The [linear socket](https://bybit-exchange.github.io/docs/v5/ws/connect) can push data before subscription confirmation. [Public trades](https://bybit-exchange.github.io/docs/v5/websocket/public/trade) can share a sequence. Deduplicate each symbol by trade ID and read the taker side from `S`.

[Pre Check Order](https://bybit-exchange.github.io/docs/v5/order/pre-check-order) quotes initial and maintenance margin rates as E4 integers. Divide by 10,000 for fractional rates. Only use verified UTA cross or portfolio margin. Inverse requires portfolio on UTA 2.0. The support list excludes cash, isolated margin and conditional orders. Never use simulated IDs for reconciliation.

For a [fixed-price iceberg](https://www.bybit.com/en/help-center/article/Iceberg-Order), use `limitPrice` and one split parameter. Check each size, active strategies and the account ceiling. Omit `postOnly` for fixed-price orders.

For [TWAP creation](https://bybit-exchange.github.io/docs/v5/strategy/create-strategy), verify the category, slice interval and duration, minimum size and notional per child and the derivatives half-maximum. Keep random sizing off. Check cash leverage type or the actual contract position index.

Use the [strategy ID](https://bybit-exchange.github.io/docs/v5/strategy/strategy-list) and category to verify [children](https://bybit-exchange.github.io/docs/v5/strategy/order-list). Search by symbol, category and type if the ID is missing. Preserve failed attempts and retry parent IDs. [Stopping](https://bybit-exchange.github.io/docs/v5/strategy/stop-strategy) is irreversible. A terminated strategy can have unfilled quantity.

## Cash spot

Use `--venue bybit --product spot`. Confirm `category=spot`, `isLeverage=0` and `marketUnit` for market orders. A unified wallet balance can include borrowing. Verify active and historical records before acting on an asynchronous acknowledgement. [Orders](https://bybit-exchange.github.io/docs/v5/order/create-order) · [Wallet](https://bybit-exchange.github.io/docs/v5/account/wallet-balance)

For [executions](https://bybit-exchange.github.io/docs/v5/order/execution), scope every page to the pair and category. Decode the cursor once before encoding the next request. Keep fills with the same timestamp separate. Verify funding mode on the parent order before reporting unleveraged totals.

For [order creation](https://bybit-exchange.github.io/docs/v5/order/create-order), use a unique `orderLinkId` up to 36 characters drawn from ASCII letters, digits, hyphen and underscore. Verify the echoed ID before using the order reference.

Read [holder shares](https://bybit-exchange.github.io/docs/v5/market/long-short-ratio) only for USDT and inverse contracts. Each side uses total holders as its denominator. Preserve the two published values.

Read [account info](https://bybit-exchange.github.io/docs/v5/account/account-info) for margin mode. Check [UTA generation](https://bybit-exchange.github.io/docs/v5/acct-mode) before applying the result to inverse products. Only UTA 2.0 includes them in the unified account. Portfolio margin is a separate mode.

Read [isolated settings](https://bybit-exchange.github.io/docs/v5/position/batch-lvg) by `positionIdx`, ignoring the uninformative side field. For cross margin, only [open positions](https://bybit-exchange.github.io/docs/v5/position) establish observed leverage. An empty position or inapplicable portfolio leverage cannot establish a default.

Use [V5 risk tiers](https://bybit-exchange.github.io/docs/v5/market/risk-limit) with the exact linear or inverse symbol. Keep native risk IDs. The position value and maintenance deduction use settlement currency, independently of order quantity.

## USDT perpetuals

Follow the [Votli skill](../votli/SKILL.md). Select `--venue bybit`. Use linear USDT perpetual symbols such as BTCUSDT. Use a unified account and an HMAC key. Never request or print credentials. Check capabilities first. Distinguish current orders from conditional orders and recent results from history. Match orderId or orderLinkId exactly. A missing result does not prove an order failed.

[Authentication](https://bybit-exchange.github.io/docs/v5/guide) · [Instruments](https://bybit-exchange.github.io/docs/v5/market/instrument) · [Positions](https://bybit-exchange.github.io/docs/v5/position) · [Orders](https://bybit-exchange.github.io/docs/v5/order/open-order) · [Closed PnL](https://bybit-exchange.github.io/docs/v5/position/close-pnl)

Bybit accepts a single native create, amend, cancel or batch call per write. Market protection uses fixed trigger prices only. Position stops in Partial mode are attached to a position and can be resized by the venue. Editing one leg can break its pairing. Do not infer a fill or protection from acceptance. Check `trade get-open-algo-orders` and positions.

[Create](https://bybit-exchange.github.io/docs/v5/order/create-order) · [Batch](https://bybit-exchange.github.io/docs/v5/order/batch-place) · [Stops](https://bybit-exchange.github.io/docs/v5/position/trading-stop) · [Amend](https://bybit-exchange.github.io/docs/v5/order/amend-order)

Position index 0 selects one-way. Index 1 selects the long hedge position and 2 the short hedge position.

[V5 depth](https://bybit-exchange.github.io/docs/v5/market/orderbook) uses `spot` or `linear`. Match the returned symbol before reading prices.

[Recent public trades](https://bybit-exchange.github.io/docs/v5/market/recent-trade) return `execId`. Spot supports at most 60 prints per request.

[Linear tickers](https://bybit-exchange.github.io/docs/v5/market/tickers) expose both single and double-sided open interest without an observation timestamp.

Check category and symbol when reading [fee rates](https://bybit-exchange.github.io/docs/v5/account/fee-rate).

[Trading stop](https://bybit-exchange.github.io/docs/v5/position/trading-stop) sets `trailingStop` by distance in Full mode. Zero means cancellation, never send zero on creation.

[Batch amendments](https://bybit-exchange.github.io/docs/v5/order/batch-amend) for linear perpetuals use up to 20 distinct orders. Check each acknowledgement and final status.

[V5 batch creation](https://bybit-exchange.github.io/docs/v5/order/batch-place) accepts conditional parameters. For a single linear symbol, [active conditional orders](https://bybit-exchange.github.io/docs/v5/order/create-order) are limited to ten. Always verify asynchronous acceptance.

[Add or reduce margin](https://bybit-exchange.github.io/docs/v5/position/manual-add-margin) uses a signed delta at most four decimals and an explicit position index. Check positionIM.

For USDC perpetuals use category `linear`, the native `PERP` suffix and a matching `settleCoin`. Verify the current [position-mode table](https://bybit-exchange.github.io/docs/v5/position/position-mode).

Use `category=inverse` consistently from [instrument lookup](https://bybit-exchange.github.io/docs/v5/market/instrument) through receipts. For inverse [klines](https://bybit-exchange.github.io/docs/v5/market/kline) turnover is in the base coin. Do not label that amount as USD.

Use [instrument metadata](https://bybit-exchange.github.io/docs/v5/market/instrument) to separate `InverseFutures` from `LinearFutures`. Verify `deliveryTime`, the encoded quarter or calendar day and [position mode](https://bybit-exchange.github.io/docs/v5/position/position-mode).

[Coin Greeks](https://bybit-exchange.github.io/docs/v5/account/coin-greeks) cover an account by base coin. The reply gives no per-coin update time and can lag during volatile markets.

V5 [option instruments](https://bybit-exchange.github.io/docs/v5/market/instrument) expose a premium grid in `tickSizeStep`. Preserve the underlying amount in [base units](https://www.bybit.com/en/help-center/article/FAQ-Options-Trading). Require [OptionsTrade](https://bybit-exchange.github.io/docs/v5/user/apikey-info) and a unique [orderLinkId](https://bybit-exchange.github.io/docs/v5/order/create-order). Query [fee rates](https://bybit-exchange.github.io/docs/v5/account/fee-rate) by `baseCoin`.

Use [order history](https://bybit-exchange.github.io/docs/v5/order/order-list) with `category=spot` and `orderFilter=Order`. Exclude leveraged orders and follow the cursor to exhaustion. Check real-time status separately.

For [unified account transactions](https://bybit-exchange.github.io/docs/v5/account/transaction-log), filter category and currency on every page. A positive fee is an expense. Spot category alone cannot establish cash funding.

[Amend](https://bybit-exchange.github.io/docs/v5/order/amend-order) an unleveraged spot limit using the exchange ID. Success is an asynchronous receipt. Re-read the order before relying on the new price or size.

For [batch entries](https://bybit-exchange.github.io/docs/v5/order/batch-place), [edits](https://bybit-exchange.github.io/docs/v5/order/batch-amend) and [cancellations](https://bybit-exchange.github.io/docs/v5/order/batch-cancel), bind each spot order reference to the corresponding extended result code.

[Spot limit orders](https://bybit-exchange.github.io/docs/v5/order/create-order) can attach fixed TP/SL. Use the corresponding child order type and a limit price only for limit execution. Omit derivative trigger-source and position fields.

Use [tpslOrder](https://bybit-exchange.github.io/docs/v5/order/create-order) for a reserved cash trigger. The venue infers the direction from price. Check [stopOrderType](https://bybit-exchange.github.io/docs/v5/enum#stopordertype) and the untriggered state before [cancellation](https://bybit-exchange.github.io/docs/v5/order/cancel-order). Do not substitute the unfunded StopOrder route.

In [batch placement](https://bybit-exchange.github.io/docs/v5/order/batch-place), specify each child execution type and any limit price on its parent. Check all row-level codes.

For USDC [execution history](https://bybit-exchange.github.io/docs/v5/order/execution) and [closed PnL](https://bybit-exchange.github.io/docs/v5/position/close-pnl), scope the linear symbol exactly. Filter [transactions](https://bybit-exchange.github.io/docs/v5/account/transaction-log) by currency and category before reporting the symbol.

[Order history](https://bybit-exchange.github.io/docs/v5/order/order-list) uses two status scopes. Preserve partial fills with the default query. Fetch Cancelled, Rejected and Deactivated separately within 24 hours, with a combined 10,000-order cap. A triggered StopOrder needs independent execution evidence.

Keep the full native symbol on [linear and inverse batches](https://bybit-exchange.github.io/docs/v5/order/batch-place), [batch amendments](https://bybit-exchange.github.io/docs/v5/order/batch-amend) and [cancellations](https://bybit-exchange.github.io/docs/v5/order/cancel-all). Check the live position index. A [trading stop](https://bybit-exchange.github.io/docs/v5/position/trading-stop) belongs to the selected position.

For [inverse execution history](https://bybit-exchange.github.io/docs/v5/order/execution) and [account changes](https://bybit-exchange.github.io/docs/v5/account/transaction-log), use the base coin for settlement and the inverse category. Keep contract counts separate from the USD quote.

Keep the expiry suffix on USDT delivery requests and lookups. Verify the series is still tradable after slow preflight reads. Use the exact symbol for [V5 cancellation](https://bybit-exchange.github.io/docs/v5/order/cancel-all).

For inverse delivery, keep the quarter code and use the inverse category. Carry the base settlement coin and native contract count separately. A USDT fee does not change settlement.

For [closed option positions](https://bybit-exchange.github.io/docs/v5/position/close-position), use up to seven days within the six-month retention period. Preserve delivery fees separately from open and close fees. Use the exact USDT option symbol and the option category for orders, executions and account entries.

[Option batches](https://bybit-exchange.github.io/docs/v5/order/batch-place) have a separate five-order limit. Use the exact series, base quantity and a distinct orderLinkId per order. Pair each result with its retExtInfo code and look up any unconfirmed order.

[Option edits](https://bybit-exchange.github.io/docs/v5/order/amend-order) use price-based orders. Check placeType and cumulative fills. Changing a premium must not silently replace an IV instruction or alter attached stops.

[Cancel all](https://bybit-exchange.github.io/docs/v5/order/cancel-all) can span all options if filters are omitted. Keep both the exact symbol and the ordinary order filter, then verify the same scope.

Option prechecks use the native account mode and require cross or portfolio margin. Verify the exact series and whole-position exposure.

[Option TP/SL](https://www.bybit.com/en/help-center/article/How-to-Get-Started-with-Options-Trading-on-Bybit) applies to the entire position. Use market entries only and confirm the default mark-price basis. The [order endpoint](https://bybit-exchange.github.io/docs/v5/order/create-order) does not accept futures trigger overrides for options.
