---
name: hyperliquid-api
description: Check Hyperliquid market IDs, precision and API payloads when developing Votli.
---

Use mainnet [info](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) over POST. Keep the perpetual universe order including delisted slots. Resolve [spot](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/spot) by the native pair index and resolve its tokens by their own indices. The context array can have gaps.

Match each WS candle to both its coin and case-sensitive interval. For [candleSnapshot](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint), resolve the native coin and pair first. Both endpoints can include their time buckets. Only the latest 5,000 candles are available. Preserve `t` and `T` in milliseconds. The observed `1M` bucket spans 30 days. Elapsed wall time alone cannot confirm finality.

Keep public [fundingHistory](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals) separate from wallet funding. Settlements are [hourly](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding), with inclusive query bounds and timestamps that may fall just after the hour. A full page can omit the latest settlement.

Read [userFunding](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals) for the trading address. Filter by exact coin after checking the 500-element or block boundary. Multiple coins may share a hash. Preserve signed size, USDC payment and rate independently.

For `userNonFundingLedgerUpdates`, use the same address window across products. Preserve [native event fields](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions), including fee tokens and transfer endpoints, before interpreting amounts. A single hash can cover several events.

Read [asset IDs](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/asset-ids) before using the numeric order asset. Check [tick and lot rules](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/tick-and-lot-size) independently. Never derive a constant tick from the current quote.

Use the trading address as `user`. Read the user’s add and cross rates from `userFees` for the selected product. [Fee tiers and pair discounts](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees) are separate from actual fills. Keep [margin summaries](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals) separate from spot balances, especially in unified or portfolio accounts. An order lookup can return `unknownOid`. Never retry a submission on this basis. The user fill window spans products.

Use `historicalOrders` with the trading address. Its 2,000-order cap applies across products before filtering by native coin. Preserve open and trigger states. Use `userFillsByTime` for an explicit window. The native bounds are inclusive. Each response can stop at 500 blocks or 2,000 fills, with only 10,000 recent account fills retained. Keep the last timestamp in the next query. Never advance past a saturated millisecond.

For a standalone [TP or SL](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/take-profit-and-stop-loss-orders-tp-sl), check the mark and remaining position. Use explicit fixed size, reduce-only and a fresh client ID. Keep the [native price field](https://github.com/hyperliquid-dex/hyperliquid-python-sdk/blob/master/examples/basic_tpsl.py) distinct from the trigger. Recheck `orderStatus` by client ID. A triggered order may still need execution.

Use [modify or batchModify](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/exchange-endpoint#modify-an-order) with a fresh client ID and ALO. Omit the outer `a` field entirely. Setting it to true permits placement even if cancellation fails. Inspect both order IDs, residual size and concurrent fills after the action.

Use `grouping=na` for ordinary limit batches on one asset. Respect the native field order, price precision and nonce. A resting result can still require fill reconciliation. [Batch weights](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits) depend on length.

For a spot or perpetual cancellation batch use either numeric order IDs or client IDs. Check each `orderStatus` before signing one action. The exchange can report a [single rejection for a whole batch](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/error-responses). A truncated success vector is ambiguous.

For [orders and cancellations](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/exchange-endpoint), verify the exact MessagePack field order, mainnet [L1 signature](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/signing), [nonce](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/nonces-and-api-wallets), optional expiry and user role. The trading user can sign directly or use an existing delegated agent. Keep vault and subaccount mutations out of this flow. A native IOC limit is price-bounded. Never invent a market order by choosing a slippage limit.

See [HIP-4](https://hyperliquid.gitbook.io/hyperliquid-docs/hyperliquid-improvement-proposals-hips/hip-4-outcome-markets) and [native metadata](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/spot). Keep question ID, outcome number, side index, spot coin, balance token and order asset distinct. Bind template variables without evaluating them. Resolve the original side with `settledOutcome` or the active catalog. Filter histories by the exact [side coin](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/asset-ids) and check any reported asset ID. Shared book liquidity never licenses a conversion to the opposite side.

The [HIP-4 guide](https://www.quicknode.com/guides/hyperliquid/trade-hip-4-prediction-markets-on-hyperliquid) and observed books indicate whole tokens. Validate that assumption when metadata changes. Preserve the balance token and order asset for each binary side. Never sign a converted opposite order.


Use [HyperCore subscriptions](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions) with the exact spot or perpetual coin. The first trades frame can include older prints. Deduplicate by block time, coin and tid. Keep the native side and omit participant addresses.


The activeAssetCtx subscription returns activeSpotAssetCtx on spot. Keep oraclePx distinct from an index. The native context has no exchange timestamp or next settlement time. Use it for streaming only.


Use ungrouped l2Book snapshots with native exchange time. WS provides up to 20 levels. Reuse only matching 20-level reads.
