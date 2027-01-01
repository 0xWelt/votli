---
name: limitless-api
description: Verify Limitless Exchange prediction market slots, expiry, CLOB order books and settlement for Votli development.
---

# Limitless Exchange

- Use [market discovery](https://docs.limitless.exchange/api-reference/markets/browse-active) and [details](https://docs.limitless.exchange/api-reference/markets/get-market). Keep CLOB probabilities separate from AMM percentages and check payout numerators for split resolutions.
- Resolve a [series](https://docs.limitless.exchange/api-reference/markets/resolve-stable-slug) only for discovery. Verify the selected [timeline slot](https://docs.limitless.exchange/api-reference/markets/timeline) and its exact slug. A future slot can be pre-open.
- [Public events](https://docs.limitless.exchange/api-reference/trading/market-events) are MINED trades. Resolve the exact slug and match token IDs. `matchedSize` is token volume. Both cost fields carry six-decimal collateral amounts. A transaction hash can cover multiple fills. Ignore taker profiles.
- Query [historical YES prices](https://docs.limitless.exchange/api-reference/trading/historical-price) by exact market slug. The `1m` lookback means 30 days. A CLOB series can include a latest tick or a settlement point. AMM history can include default 0.5 values in empty buckets.
- A [native book](https://docs.limitless.exchange/api-reference/trading/orderbook) quotes the YES token with raw 6-decimal sizes. Do not infer freshness or a separate NO book.
- Sign the complete path and exact body with [scoped token credentials](https://docs.limitless.exchange/developers/authentication). Relate the [current profile](https://docs.limitless.exchange/api-reference/portfolio/get-current-profile) to its own orders only. Token-list permission can be unavailable. Resolve [order status](https://docs.limitless.exchange/api-reference/trading/order-status-batch) by one owner-scoped client ID or internal ID. Keep signatures out of output.
- Filter [user orders](https://docs.limitless.exchange/api-reference/trading/user-orders) by exact slug and repeated statuses in the signed path. These newest-first raw sizes use six decimals. [Mined trades](https://docs.limitless.exchange/api-reference/portfolio/history) omit unfilled orders.
- Verify [Base contracts](https://docs.limitless.exchange/user-guide/smart-contracts) and [venue allowances](https://docs.limitless.exchange/developers/venue-system). Make read-only calls at the same block on the [public RPC](https://docs.base.org/base-chain/quickstart/connecting-to-base). Never forward HMAC credentials or submit approvals.
- Verify [order rules](https://docs.limitless.exchange/api-reference/trading/create-order), [external signatures](https://docs.limitless.exchange/developers/eip712-signing) and [venue fees](https://docs.limitless.exchange/developers/migrate-to-new-trading-venues). Require the trading scope. A 403 listing tokens can indicate missing management privileges. The exchange always enforces scope on dispatch. Never resubmit a duplicate or pending order.
