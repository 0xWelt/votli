---
name: aster-api
description: Check V3 product scope, filters and native request fields when working on the Aster adapter.
---

Use [Aster Futures V3](https://github.com/asterdex/api-docs/blob/master/V3%28Recommended%29/EN/aster-finance-futures-api-v3.md) on `fapi.asterdex.com` and [Aster Spot V3](https://github.com/asterdex/api-docs/blob/master/V3%28Recommended%29/EN/aster-finance-spot-api-v3.md) on `sapi.asterdex.com`. Resolve symbols through the corresponding `exchangeInfo`. USDT and USDC perpetuals share a catalog. Verify both `quoteAsset` and `marginAsset` against the selected currency, then check `contractType` and `status`. A public listing does not establish account eligibility. Keep the price, limit lot, market lot and notional filters separate. Display precision does not determine increments.

Use the [V3 signing guide](https://github.com/asterdex/aster-skills-hub/blob/main/skills/aster-api-auth-v3/SKILL.md) for the API-wallet signer, user, microsecond nonce and typed message. The domain chain ID is 1666. Sign the exact encoded parameters once. The endpoint and method are separate from that message. Keep GET queries separate from form-encoded writes. See the [official changelog](https://github.com/asterdex/api-docs/blob/master/CHANGELOG.md) for eligibility requirements including error -5050. Never fund an account during development.

Read `positionRisk` by contract and side. A zero amount can have leverage and isolated margin settings. `maxNotionalValue` is a notional ceiling. Query `positionSide/dual` separately for account mode.

Use a signed `commissionRate` request for one symbol on its product host. Check the returned symbol. Treat reported rates separately from execution fees.

Query `allOrders` once per V3 signature. Use an order ID or a time range of up to seven days. Spot excludes older orders. Futures can omit older unfilled cancelled and expired orders. The futures order ID is a lower bound.

Read one signed `transactionHistory` page for spot or `incomePage` for futures. Spot can return both sides of a flow. A futures transaction ID is unique within an income type and user. Keep identical bounds across pages and narrow the window if page times limit would exceed 100,000.

For `userTrades`, `orderId` filters fills of a single order. Futures gives that filter priority. Use `fromId` for a trade cursor without time bounds. Each result is a single signed page. Preserve trade IDs even when order and timestamp match.

For [V3 conditionals](https://github.com/asterdex/api-docs/blob/master/V3%28Recommended%29/EN/aster-finance-futures-api-v3.md#new-order-trade) keep the original order ID through activation. Compare `origType` with `type`. Check `workingType`, `priceProtect`, `stopPrice` or the trailing pair `activatePrice` and `priceRate`. `closePosition` applies to the whole matching position at trigger time.

For `PUT order` and `PUT batchOrders`, verify active ordinary limits, new totals above executed size and the mark-based price band. Every successful change resets time priority. Check each ID separately on mixed failure.

Use one `POST batchOrders` with up to five ordinary futures legs. Encode the entire JSON list as one form value. Verify position mode and open client IDs first, then match each reply in order against the supplied IDs and quantities. Matching itself can be concurrent.

Futures `DELETE batchOrders` accepts up to ten distinct order IDs. Spot lacks a documented batch format. Only `cancel-all-orders --order-kind all` calls `allOpenOrders`, on one symbol. Check open orders on both sides of either operation with distinct signatures and nonces. Absence alone cannot distinguish a fill from a cancellation.

Send a signed order as a form POST, a cancellation as a form DELETE. Check `positionSide` before any perpetual order. Hedge mode forbids `reduceOnly`. Check cash `quoteOrderQty` independently of base lots. Treat backend timeouts as unknown and reconcile using the original order reference.


Verify the [futures WebSocket](https://asterdex.github.io/aster-api-website/futures-v3/websocket-market-streams/) envelope and symbol against exchangeInfo for the selected settlement asset. The aggTrade stream reports native aggregates for a taker order. Keep first and last trade IDs and the aggregate ID separately. The [spot trade channel](https://asterdex.github.io/aster-api-website/spot-v3/websocket-market-streams/#tick-by-tick-trades) reports individual trades on the separate spot host.


Use the futures markPrice event for mark p, index i and funding r at event time E. T is the next funding time. Estimated settlement P is a separate price.


For 24hrTicker, C is the statistics cutoff and E is the push time. Spot REST also returns bid and ask, so use a fresh stream snapshot only for the equivalent futures read.


Use partial depth snapshots at the requested native depth. Compare pu with the last u and use T for freshness. Spot examples use bids and asks while observed messages use b and a.


Kline updates use a case-sensitive interval. Keep the nested symbol, UTC boundaries and the x confirmation flag. A new push alone does not close a candle.


The futures forceOrder snapshot contains only the latest liquidation order per symbol in a one-second window. Subscribe to named contracts. Keep the order price, average price, submitted quantity and filled quantities distinct.
