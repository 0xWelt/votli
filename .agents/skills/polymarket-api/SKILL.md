---
name: polymarket-api
description: Check Polymarket Gamma market identifiers, outcome books and resolution when developing its Votli adapter.
---

# Polymarket

- Use [Gamma](https://docs.polymarket.com/api-spec/gamma-openapi.yaml) keyset discovery. Keep each event ID distinct from its markets and conditions.
- Follow the [protocol migration](https://docs.polymarket.com/migrate/polymarket-v2/api-integrations) for V1 CTF and V2 position IDs. Refuse ambiguous assets. Use the version-specific resolution status.
- Bind the [CLOB](https://docs.polymarket.com/api-spec/clob-openapi.yaml) book to the selected condition and asset. Native book arrays place the best level last.
- Bind [market channel](https://docs.polymarket.com/api-reference/wss/market) updates to both condition and outcome. The initial book confirms the subscription. Process only the selected asset’s absolute price levels. On a gap or a publisher epoch change wait for a new snapshot. A price change for the opposite outcome cannot fill a missing side.
- The best_bid_ask event requires custom_feature_enabled. Keep the native bid, ask and spread. Do not attach a last trade or reuse this event as the full REST quote.
- Treat last_trade_price as a live execution update. It has no unique fill ID. A transaction hash may be absent or shared. The deprecated fee_rate_bps field cannot establish fees paid.
- Scope [Data API v2](https://data-api.polymarket.com/v2/openapi.json) positions to the funding wallet and condition. Use [signed matches](https://docs.polymarket.com/api-reference/trade/get-trades) to identify trader roles, maker legs, order hashes and settlement states. [Public trades](https://docs.polymarket.com/api-reference/feeds/list-trades) may span multiple wallets and lack per-order IDs.
- [Activity](https://data-api.polymarket.com/v2/openapi.json) with `type=REDEEM` includes automated redemptions. A filter on the active wallet can return other linked wallets. Match `proxy_wallet` on each row. The default window looks back three years. Set `start=1` for the full history.
- [Day-end positions](https://data-api.polymarket.com/v2/openapi.json) use the next UTC midnight as an exclusive cut. Wait for a served day. New walks are limited to one per 30 seconds. Use gzip and follow the wallet cursor. Positions at or below 0.1 share are omitted. A fee-inclusive basis can exceed one.
- Match the [wallet snapshot](https://docs.polymarket.com/api-reference/wallet/get-wallet-approvals) to the funding address and Polygon. Check both the [required operators](https://docs.polymarket.com/trading/wallets-auth#set-up-trading-approvals) and the raw ERC20 allowances. A partial amount can be insufficient even when it covers the order.
- Resolve the Gamma outcome before reading [token prices](https://docs.polymarket.com/api-reference/markets/get-a-tokens-price-history). Use Unix seconds. Reuse filters with the cursor. Preserve each point's resolution, including terminal observations at resolution zero. A settled series can have a final point exactly at the requested end.
- Query [open interest](https://data-api.polymarket.com/v2/openapi.json) with the exact condition. The gross USDC value spans outcomes. A missing row means the condition was unavailable. A parameterless request returns the global figure.
- [CLOB authentication](https://docs.polymarket.com/trading/wallets-auth) uses L2 key, API secret and passphrase. Sign the timestamp, method, path and exact body. Exclude query parameters. Never request wallet keys.
- [Post up to 15 orders](https://docs.polymarket.com/api-reference/trade/post-multiple-orders) as a signed JSON array. Check collateral for the combined purchases or shares per outcome for sales. Sign each exact order and then authenticate the array. Match hashes and reconcile fills separately from settlement.
- [Cancel multiple orders](https://docs.polymarket.com/api-reference/trade/cancel-multiple-orders) with a signed DELETE array of at most 1,000 hashes. Check the maker, condition and unmatched size first. Match `canceled` and `not_canceled` by hash regardless of order.
- Follow [order placement](https://docs.polymarket.com/trading/place-orders), [geographic rules](https://docs.polymarket.com/api-reference/geoblock) and [cancellation](https://docs.polymarket.com/trading/manage-orders). Trading requires external signatures. Verify the native domain, deposit envelope, typed amounts and order hash in synthetic tests.
