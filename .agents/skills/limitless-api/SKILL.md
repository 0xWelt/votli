---
name: limitless-api
description: Verify Limitless Exchange prediction market slots, expiry, CLOB order books and settlement for Votli development.
---

# Limitless Exchange

- Use [market discovery](https://docs.limitless.exchange/api-reference/markets/browse-active) and [details](https://docs.limitless.exchange/api-reference/markets/get-market). Keep CLOB probabilities separate from AMM percentages and check payout numerators for split resolutions.
- Resolve a [series](https://docs.limitless.exchange/api-reference/markets/resolve-stable-slug) only for discovery. Verify the selected [timeline slot](https://docs.limitless.exchange/api-reference/markets/timeline) and its exact slug. A future slot can be pre-open.
- A [native book](https://docs.limitless.exchange/api-reference/trading/orderbook) quotes the YES token with raw 6-decimal sizes. Do not infer freshness or a separate NO book.
