---
name: okx-api
description: Use for OKX cash spot and USDT perpetual orders, market rules, authorized account queries and receipt checks.
---

# OKX API

## Cash spot

Use `--venue okx --product spot` with cash pairs like `BTC-USDT`. Check `tdMode=cash`, `tgtCcy` on market orders and `banAmend=true`. Perpetual aliases never select spot. [Spot order fields](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order)

## USDT perpetuals

Follow the [Votli workflow](../votli/SKILL.md). Confirm all terms first. Specify `--unit contract` for quantities. ANTUSDT and ANTHROPICUSDT mean ANTHROPIC-USDT-SWAP only. Reject legacy ANT, XANT and spot instruments on the swap path. Use full IDs such as MINIMAX-USDT-SWAP and ZHIPU-USDT-SWAP. Check current contract identity, trading state, increments and transition flags. Do not infer capabilities from an asset name.

- For [TWAP and smart iceberg details](https://www.okx.com/docs-v5/en/#order-book-trading-algo-trading-get-algo-order-details), keep `ordIdList` and verify each child’s `algoId` before counting executions. `actualSz` measures triggered size.
- [Order precheck](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-order-precheck) estimates margin changes for account levels 3 and 4. Keep `imrChg` and `mmrChg` separate. For swaps and futures, omit client IDs and use only supported fixed protection. Portfolio estimates require net mode and cannot test reduce-only. The precheck omits the fixed placement STP policy. Cash estimates keep the requested target unit. They cannot check the [market balance policy](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order) (`banAmend`).
- Subscribe to [index tickers](https://www.okx.com/docs-v5/en/#public-data-websocket-index-tickers-channel) by index ID. Unchanged values can arrive one minute apart.
- Use the [funding rate channel](https://www.okx.com/docs-v5/en/#public-data-websocket-funding-rate-channel) field `fundingTime` for the current `fundingRate`. Native `nextFundingTime` describes the following period.
- The public [candle channel](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-ws-candlesticks-channel) runs on the business socket. Use UTC boundaries for daily and longer bars and the exchange confirmation field. Spot volume is in base units and turnover is in the pair's quote currency.
- [Open interest](https://www.okx.com/docs-v5/en/#public-data-websocket-open-interest-channel) uses `oi` for contracts, `oiCcy` for the underlying currency and `oiUsd` for USD value.
- [Liquidation orders](https://www.okx.com/docs-v5/en/#public-data-websocket-liquidation-orders-channel) subscribe by instrument type only. Votli routes USDT perpetual records from the sampled SWAP feed. The exchange's `bkPx` is the liquidation transfer price.
- Match the [ticker](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-ws-tickers-channel) instrument type and pair. Spot uses the native base and quote currencies from the spot catalog.
- The [mark price channel](https://www.okx.com/docs-v5/en/#public-data-websocket-mark-price-channel) pushes changes every 200 ms and repeats an unchanged mark every 10 seconds.
- The [orders channel](https://www.okx.com/docs-v5/en/#order-book-trading-trade-ws-order-channel) requires [login](https://www.okx.com/docs-v5/en/#overview-websocket-login) and has no initial snapshot. Match the subscription before querying pending orders. Check recent history again after gaps.
- Read individual executions from order updates using `tradeId`, `fillSz` and `fillFee`. Spot fills always use base units. Recheck gaps by order ID against [fills](https://www.okx.com/docs-v5/en/#order-book-trading-trade-get-transaction-details-last-3-days).
- The [algo orders channel](https://www.okx.com/docs-v5/en/#order-book-trading-algo-trading-ws-algo-orders-channel) uses the business endpoint. Keep cash child order lookups on `--product spot`. A trigger failure with code 51008 may be absent from the stream. Check the exact strategy before reporting its status.
- [Positions](https://www.okx.com/docs-v5/en/#trading-account-websocket-positions-channel) can arrive in parts. Compare adjustment time (`uTime`) separately from push time (`pTime`). Regular snapshots can omit zero positions.
- In the [account channel](https://www.okx.com/docs-v5/en/#trading-account-websocket-account-channel), use the requested currency's detail and update time. Snapshots can omit currencies with zero balance.
- Use order updates for fills without requiring [VIP4](https://www.okx.com/docs-v5/en/#order-book-trading-trade-ws-fills-channel). Deduplicate trade IDs per instrument. Read [recent fills](https://www.okx.com/docs-v5/en/#order-book-trading-trade-get-transaction-details-last-3-days) by order ID when execution details are incomplete.
- Use a fresh case-sensitive alphanumeric `clOrdId` of up to 32 characters. Pending orders share the account namespace. Keep each attached ID distinct and check its activation.
- During a [batch](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-multiple-orders) wait, match each `attachAlgoClOrdId` to the active strategy's `algoClOrdId`. Check its direction, quantity, trigger source and price independently of the parent order.
- Preview a ladder with `vt --venue okx trade place-ladder --symbol BTC-USDT-SWAP --start 98 --end 100 --unit contract --quantity 0.005 --count 3 --lot 0.001 --side buy --position-side long --margin-mode isolated --tp 110 --sl 90`. Use `--check` for public rules. Check both size limits for market protection.
- Market percentage protection uses the actual average fill and last price. Confirm each tier and the stop. Preserve full trigger precision and check execution, protectionStatus and algo IDs after full fill. Never assume protection for partial fills.
- Count each independent condition once and each OCO pair once. Inspect pending orders and strategies for truncation. Use `trade get-algo-order` with the strategy ID. Page with `trade get-fill-history`, `account get-bills` and `account get-position-history`.
- Keep [all-account statistics](https://www.okx.com/docs-v5/en/#trading-statistics-rest-api-get-contract-long-short-ratio) separate from the top 5% by open position value. Periods of six hours or more use UTC+8 unless suffixed with `utc`.
- Read [account configuration](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-account-configuration) once for `posMode` across swaps and futures, including coin-margined contracts. Position rows cannot establish the mode of a flat account.
- In [leverage info](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-leverage), verify the exact contract, margin mode and sides. Portfolio cross leverage is unavailable. Cross futures share leverage by underlying. Isolated hedge leverage is per contract and side.
- Request [public tiers](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-position-tiers) by instrument family and margin mode. Use the [option factor and contract thresholds](https://www.okx.com/help/v-tiered-maintenance-margin-ratio-rules) only under applicable account modes.
- Page [algo history](https://www.okx.com/docs-v5/en/#order-book-trading-algo-trading-get-algo-order-history) by state, family and `algoId`. Filter by `cTime` locally. Distinguish `ordIdList` from `subAlgoIdList` and verify fills separately.
- For [ordinary order history](https://www.okx.com/docs-v5/en/#order-book-trading-trade-get-order-history-last-7-days), filter by creation time and page completed SWAP orders by `ordId`. Match the full contract and settlement asset. Preserve the product when following a generated order. Unfilled cancellations may disappear after two hours. Check active orders separately.
- Require explicit private authorization for each live plan. Stop before credential input, stale data, possible duplicates or changed conditions. Never bypass owner-only checks. Reconcile unknown receipts without retrying. Match rawResponse.data by ID and preserve msg, sMsg and subCode as diagnostic data only.

[Products](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-instruments) · [Signatures](https://www.okx.com/docs-v5/en/#overview-rest-authentication-signature) · [Orders](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order) · [Batch](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-multiple-orders) · [Cancel](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-cancel-multiple-orders) · [Amend](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-amend-order)

Net orders require posSide net. Confirm signed position direction and reduceOnly on closes.

[Order book](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-order-book) sizes are contracts for swaps and base units for cash. A crossed book can occur during an auction.
After a [books](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-ws-order-book-channel) sequence gap, wait for a new snapshot before using depth.

[Recent trades](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-trades) report taker side, not the account side.
Keep the native [trades](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-ws-trades-channel) aggregate and its `count`. Spot size uses the base currency.

Separate [contracts, coin amounts and USD values](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-open-interest).

Use [feeGroup](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-fee-rates) with instId for cash or instFamily for swaps. Positive rates indicate rebates.

[Maximum order quantity](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-maximum-order-quantity) returns contracts per side on swaps and futures. Keep the settlement currency separate. Skip portfolio margin cross positions. Without a supplied price, the venue uses its current price limit.

Use [move_order_stop](https://www.okx.com/docs-v5/en/#order-book-trading-algo-trading-post-place-algo-order) with either a fraction in `callbackRatio` or an absolute `callbackSpread`.

[Batch amendments](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-amend-multiple-orders) accept up to 20 order IDs with cancellation on failure disabled.

[Adjust isolated margin](https://www.okx.com/docs-v5/en/#trading-account-rest-api-increase-decrease-margin) by positive amount and add/reduce type. Check the position margin after the write.

Page [spot fills](https://www.okx.com/docs-v5/en/#order-book-trading-trade-get-transaction-details-last-3-months) with `instType=SPOT`, an exact pair and descending `billId` in `after`. Filter by `ts` and sort by `fillTime`.

For [inverse swaps](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-instruments) require `ctType=inverse`, a USD face value and settlement in the base coin. Keep the native family on fees and mark prices.

For inverse `coin_futures` [contracts](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-instruments) require `instType=FUTURES`, exact family, inverse settlement, active trading and matching `expTime`. A swap with a delisting date retains its swap rules.

For `usd_futures`, verify the full `-USD_UM-` or `-USD_UM_XPERP-` series, its USD underlying index, value in base units and expiry. Keep `normal`, `xperp` and `pre_market` distinct. Recheck the rule type after conversion. [X-Perps](https://www.okx.com/en-eu/help/okx-x-perps-eea-what-are-expiry-perps) expire and have regional eligibility rules. The public USD label does not specify an account’s [settlement selection](https://www.okx.com/en-gb/help/faq-on-usd-margined-futures-contracts).

For [options](https://www.okx.com/en-gb/help/i-okx-options-introduction), look up the underlying, family and [instrument tick bands](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-instrument-tick-bands). Use only `px` for the native premium. Check the multiplier and settlement before selecting a book. [Order rules](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order) exclude option market orders and the `reduceOnly` flag. Ordinary opposite orders cannot guarantee reduction.

For cash order history, filter by `cTime`, `instType=SPOT` and `tdMode=cash`. Follow `ordId` to older orders. Incomplete cancellations have only two hours of retention.

Read [cash bills](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-bills-details-last-7-days) with the SPOT instrument filter and bill currency. Page using bill IDs and preserve signed balance changes.

[Amend](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-amend-order) an active cash limit by exchange ID with new total size and/or price. Keep cxlOnFail disabled. Check fills again after the acknowledgement.

Use [native batches](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-multiple-orders) for cash orders. Only one request per batch. Match every row by client or order ID, preserving individual uncertain results.

For [spot order attachments](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order) send fixed triggers in a single `attachAlgoOrds` entry. Market buys must spend quote and market sells must sell base. A parent receipt does not confirm activation.

[Cash strategies](https://www.okx.com/docs-v5/en/#order-book-trading-algo-trading-post-place-algo-order) use conditional for one trigger and oco for both. Set tgtCcy to base_ccy only for a market conditional buy. A buy OCO cannot specify the market sizing unit. Check both execution limits and use the strategy ID for cancellation.

For [spot batches](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-multiple-orders) keep each attachAlgoOrds array on its own order. Reconcile each parent ID separately.

Use `instType=FUTURES` for inverse delivery, including archives, trigger references and amendments. Keep the underlying family, settlement asset and expiry consistent. Use the exact dated instrument when checking generated orders. [OKX trade API](https://www.okx.com/docs-v5/en/#order-book-trading-trade).

Read [account Greeks](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-greeks) by currency. Keep Black-Scholes dollar values (`BS`) separate from coin values (`PA`). Account delta may include other instruments.

Filter the [option summary](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-option-market-data) by family and expiry, then match the exact contract. A listed series can lack a fitted quote.

[Option history](https://www.okx.com/docs-v5/en/#order-book-trading-trade-get-order-history-last-7-days) requires the full series. Preserve the original price basis (`px`, `pxUsd`, or `pxVol`) alongside the premium. The position archive reports updates and may include several rows for a single position.

For option prechecks, use the native premium (`px`) and the exact series. Cross-margin long entries require portfolio margin. Ordinary closing orders can reverse exposure if the position changes.

[Option batches](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-multiple-orders) use one exact series with separate client IDs. Validate each premium against its own tick band. Batch cancellation checks each native order ID against the same option before sending.

[Option amendments](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-amend-order) use the original premium basis (`px`) and a new total including fills. A volatility or alternative USD order must not be repriced as a premium.
