---
name: kucoin-api
description: Verify KuCoin Classic spot and futures REST paths, signing, position modes, sizing and receipts for Votli development.
---

[Spot candle](https://www.kucoin.com/docs-new/rest/spot-trading/market-data/get-klines) ranges use seconds and exclude the upper bound. [Futures](https://www.kucoin.com/docs-new/rest/futures-trading/market-data/get-klines) use milliseconds. Public weekly candles start on Thursday for spot and Monday for futures in the verified samples.

# KuCoin Classic

Follow the [Votli workflow](../votli/SKILL.md). Use synthetic keys and intercepted responses for development.

- Check [authentication](https://www.kucoin.com/docs-new/authentication). Sign the timestamp, method, unescaped request path with query and exact body. Sign the passphrase separately. Keep credentials out of output.
- In [spot symbol data](https://www.kucoin.com/docs-new/rest/spot-trading/market-data/get-symbol), a null minFunds leaves the general minimum unverified. Preserve quoteMinSize for market orders and keep the pair read-only.
- Use [spot orders](https://www.kucoin.com/docs-new/rest/spot-trading/orders/add-order) on the spot host. Reconcile by [client ID](https://www.kucoin.com/docs-new/rest/spot-trading/orders/get-order-by-clientoid) and inspect the actual filled quantity and funds.
- Check the futures [position mode](https://www.kucoin.com/docs-new/rest/futures-trading/positions/get-position-mode), [margin mode](https://www.kucoin.com/docs-new/rest/futures-trading/positions/get-margin-mode) and [opening-size estimate](https://www.kucoin.com/docs-new/rest/futures-trading/positions/get-max-open-size). For [futures orders](https://www.kucoin.com/docs-new/rest/futures-trading/orders/add-order), keep size in contracts. Use the [native attached order](https://www.kucoin.com/docs-new/rest/futures-trading/orders/add-take-profit-and-stop-loss-order) only with a shared trigger source.
- [Deposits](https://www.kucoin.com/docs-new/rest/futures-trading/positions/add-isolated-margin) need a unique `bizNo`. Check [removable margin](https://www.kucoin.com/docs-new/rest/futures-trading/positions/get-max-withdraw-margin) before a [reduction](https://www.kucoin.com/docs-new/rest/futures-trading/positions/remove-isolated-margin). Verify the same position ID, size and exact `posMargin` change.
- [Position mode changes](https://www.kucoin.com/docs-new/rest/futures-trading/positions/switch-position-mode) span the product. Classic futures use string values `0` for one-way and `1` for hedge on writes. Verify the new mode separately.
- [Margin mode](https://www.kucoin.com/docs-new/rest/futures-trading/positions/switch-margin-mode) and [cross leverage](https://www.kucoin.com/docs-new/rest/futures-trading/positions/modify-cross-margin-leverage) changes each affect one contract. Verify the setting after each write. Never change margin mode as a side effect of a leverage request.
- Read [cross leverage](https://www.kucoin.com/docs-new/rest/futures-trading/positions/get-cross-margin-leverage) by symbol. For [isolated positions](https://www.kucoin.com/docs-new/rest/futures-trading/positions/get-position-details) use `leverage` only on open sides. Keep `realLeverage` separate.
- Preserve the complete contract symbol and settlement. Send [batch entries](https://www.kucoin.com/docs-new/rest/futures-trading/orders/batch-add-orders) as one array with explicit leverage. Match each `clientOid`, contract and result code. Do not infer array order or reuse the single-order time-in-force list. The same endpoint accepts independent native stops. Check the sum of closing quantities and reconcile each untriggered stop separately.
- [Lookup by ID](https://www.kucoin.com/docs-new/rest/futures-trading/orders/get-order-by-orderld) and [cancellation](https://www.kucoin.com/docs-new/rest/futures-trading/orders/cancel-order-by-orderld) share the ordinary order path. Verify the stop direction and trigger fields before treating an order as a strategy. Check the returned list of canceled IDs.
- Scope [ordinary cancellation](https://www.kucoin.com/docs-new/rest/futures-trading/orders/cancel-all-orders) and [stop cancellation](https://www.kucoin.com/docs-new/rest/futures-trading/orders/cancel-all-stop-orders) to a nonempty symbol. Verify canceled IDs against the active list. Whole exits use `closeOrder` and an explicit `positionSide`. Omit side, size and leverage.
- For a [standalone stop](https://www.kucoin.com/docs-new/rest/futures-trading/orders/add-order) use one native order with `stop`, `stopPrice` and `stopPriceType`. Use `TP` for last trade or `MP` for mark price. Include leverage only on entry. Verify the resulting stop independently of any fill.
- Reconcile [futures order status](https://www.kucoin.com/docs-new/rest/futures-trading/get-stop-order-by-clientoid) and [open stops](https://www.kucoin.com/docs-new/rest/futures-trading/orders/get-stop-order-list) independently. Preserve uncertainty when a write returns no matching ID.

Query [position history](https://www.kucoin.com/docs-new/rest/futures-trading/positions/get-positions-history) by close time. Split the three-month retention period into windows of at most seven days. Check page counts and close IDs across windows. Preserve trading fees and funding separately.

Page the [futures ledger](https://www.kucoin.com/docs-new/rest/account-info/account-funding/get-account-ledgers-futures) by minimum offset within each day. The native scope is currency. An exact remark match is a subset, and pending settlements can change.

For [Classic futures fills](https://www.kucoin.com/docs-new/rest/futures-trading/orders/get-trade-history) freeze the seven-day window across numbered pages. Verify totals and trade IDs before export. Preserve millisecond `createdAt` and nanosecond `tradeTime` separately. The archive can lag recent executions.

Check `quoteCurrency`, `settleCurrency`, multiplier, expiry and the exact `USDCM` symbol before using USDC contracts. Select the same balance currency.

For [inverse contracts](https://www.kucoin.com/docs-new/rest/futures-trading/market-data/get-symbol) check `isInverse`, base collateral and a negative multiplier. Expose its absolute value as USD per contract. Preserve the native `XBT` ticker.

For dated contracts check the [native multiplier and maturity](https://www.kucoin.com/docs-new/rest/futures-trading/market-data/get-symbol). Require `expireDate` and `settleDate` to match the encoded quarter and reject a perpetual with the same base.

Use `lastId` from [Classic cash executions](https://www.kucoin.com/docs-new/rest/spot-trading/orders/get-trade-history) as the next cursor. Keep it distinct from the trade ID. Closed orders use a rolling seven-day retention window.

[Closed HF orders](https://www.kucoin.com/docs-new/rest/spot-trading/orders/get-closed-orders) use the response’s numeric lastId independently of the order ID. Check the last update time and the two-day cancellation and seven-day fill retention limits.

Query the [HF ledger](https://www.kucoin.com/docs-new/rest/account-info/account-funding/get-account-ledgers-tradehf) with the last entry ID. Preserve amount and direction. Do not infer a complete account or pair result from HF entries.

[Modify Order](https://www.kucoin.com/docs-new/rest/spot-trading/orders/modify-order) is a native cancellation and replacement. Require the original client reference and a distinct new order ID. Check the original and replacement before any further action.

Match [HF batch](https://www.kucoin.com/docs-new/rest/spot-trading/orders/batch-add-orders) results by clientOid. Some failures omit their ID. Never associate their free text with a specific order.

Use only [HF cancellation by symbol](https://www.kucoin.com/docs-new/rest/spot-trading/orders/cancel-all-orders-by-symbol) for ordinary cash limits. Re-read pending orders before claiming completion.

For [cash stops](https://www.kucoin.com/docs-new/rest/spot-trading/orders/add-stop-order), use TRADE and the actual crossing direction. Entry means at or above and loss means at or below. Reconcile by [stop ID](https://www.kucoin.com/docs-new/rest/spot-trading/orders/get-stop-order-by-orderld) or client reference. Check the account type before cancellation.

[OCO](https://www.kucoin.com/docs-new/rest/spot-trading/orders/add-oco-order) links a resting limit and a stop limit. A [cancellation](https://www.kucoin.com/docs-new/rest/spot-trading/orders/cancel-oco-order-by-orderld) addresses the group but confirms both member IDs. Match the exact pair against the [detail](https://www.kucoin.com/docs-new/rest/spot-trading/orders/get-oco-order-detail-by-orderld) before reporting acceptance.

Use the selected contract settlement for [positions](https://www.kucoin.com/docs-new/rest/futures-trading/positions/get-positions-history), [fills](https://www.kucoin.com/docs-new/rest/futures-trading/orders/get-trade-history) and [ledger](https://www.kucoin.com/docs-new/rest/account-info/account-funding/get-account-ledgers-futures). Keep feeCurrency independent and never infer missing symbol attribution from a remark.

[Completed futures orders](https://www.kucoin.com/docs-new/rest/futures-trading/orders/get-order-list) include triggered stops. Split by stopTriggered. The [stop endpoint](https://www.kucoin.com/docs-new/rest/futures-trading/orders/get-stop-order-list) lists untriggered orders. A completed stop archive cannot establish the outcome of all canceled stops.

On inverse futures the settlement currency is the native base code (e.g. XBT). Preserve it when filtering a ledger remark or reading a closed position.

For dated inverse contracts carry the full maturity code through bulk order and trigger lookups. Use the base contract settlement for the ledger and validate the delivery month against both expiry and settlement time.
