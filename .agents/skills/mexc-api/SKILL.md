---
name: mexc-api
description: Check official MEXC Spot V3 and Futures V1 fields, authentication, order units, exchange limits and receipts while developing the Votli REST adapter.
---

# MEXC REST

Use the [Votli workflow](../votli/SKILL.md). Keep account access and trades out of development. Use the [Spot V3 introduction](https://www.mexc.com/api-docs/spot-v3/introduction) and [Futures introduction](https://www.mexc.com/api-docs/futures/integration-guide) to check signature inputs. Both APIs use `api.mexc.com`. Futures signs the sorted query or actual serialized body with key and timestamp.

For [spot exchange information](https://www.mexc.com/api-docs/spot-v3/market-data-endpoints/exchange-information), distinguish baseSizePrecision (minimum quantity) from baseAssetPrecision (quantity precision) and quoteAmountPrecision (minimum amount). A zero minimum leaves order eligibility unverified. Preserve market reads. Keep parentheses in native base codes such as `GOLD(XAUT)`. Verify the pair against baseAsset and quoteAsset before submitting.

- Check [cash orders](https://www.mexc.com/api-docs/spot-v3/spot-account-trade/new-order) and [cash order status](https://www.mexc.com/api-docs/spot-v3/spot-account-trade/query-order). Keep alphanumeric IDs. A response may omit the client ID.
- For [position history](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-historical-positions), use numbered pages and verify each position ID and update time within the requested interval. Keep funding, fees, close PnL and realized results distinct. Position fields cannot reconstruct a full account ledger.
- Check [contract rules](https://www.mexc.com/api-docs/futures/market-endpoints/get-contract-info) and [order parameters](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/place-order). Preserve contract units, margin mode, native directional codes, existing leverage and the external order ID.
- Identify a [TP/SL plan](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-take-profitstop-loss-order-list) by its own `id`, never `orderId` or `placeOrderId`. [Cancel](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/cancel-tpsl-planned-orders) only a verified pending plan. Missing entries in the native listing leave status unknown.
- A [partial position stop](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/place-tpsl-order-by-position) targets a verified position ID and fixed quantity. Disable reverse orders. [Repricing](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/modify-tpsl-prices-on-a-tpsl-planned-order) preserves quantity and targets a single market TP or SL. Do not infer an OCO guarantee.
- [Trigger plans](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/place-plan-order) require an explicit lifetime. Select `--trigger` for [queries](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-plan-order-list) and [cancellation](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/cancel-planned-orders). A plan ID is separate from the generated order ID. The seven-day scan cannot rule out older orders.
- [Trailing stops](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/place-trailing-order) use `backType=2` for absolute price distances. The public reference does not specify the scale for percentage callbacks. Verify [trailing IDs](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/query-trailing-orders) before [canceling](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/cancel-trailing-order). Both waiting and activated records are pending.
- [Contract order batches](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/batch-place-order) require a market-maker account. Confirm the self-trade prevention setting. Correlate successful order IDs with `externalOid` using [batch query](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/batch-query-orders-by-order-id), never by array index.
- [Position mode changes](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/modify-user-position-mode) span the product. MEXC futures require no active orders, plans or open positions. Never clear them to enable a switch. Verify the new mode separately.
- [Adjust isolated margin](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/modify-position-margin) by verified position ID. Check `im` and `holdVol` afterward. [Leverage reads](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-position-leverage-multipliers) do not establish whether leverage changes would affect both sides.
- [Open positions](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-open-positions) identify isolated or cross margin for each holding via `openType`. There is no inferred symbol default.
- [Cancel ordinary orders](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/cancel-all-orders-under-a-contract) or [cancel TP/SL plans](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/cancel-all-tpsl-planned-orders) with a nonempty contract. Omitting the symbol can cancel orders across the account. Verify all pages of the same scope before and after.
- Treat a missing ID as unknown. Reconcile by [external ID](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-order-by-external-id) before any further action. A placement receipt alone cannot establish TP or SL status.

For [historical fills](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-historical-order-deal-details), freeze the requested time range. Verify native pagination and distinct deal IDs, including for partial fills of one order.

Native linear contracts include `_USDC`. Require the matching quote and settlement coins, API availability and explicit contract size.

For inverse perpetuals verify `quoteCoin=USD` and `settleCoin=baseCoin` in the [contract rules](https://www.mexc.com/api-docs/futures/market-endpoints/get-contract-info). Preserve `contractSize` in USD.

For [cash trades](https://www.mexc.com/api-docs/spot-v3/spot-account-trade/account-trade-list), keep alphanumeric order and execution IDs. Split saturated time windows. Never assume an exact full page proves completeness.

Filter [spot orders](https://www.mexc.com/api-docs/spot-v3/spot-account-trade/all-orders) by creation time. Split full windows. Keep original quote quantities separate from executed base volume.

Sign the encoded [spot batch](https://www.mexc.com/api-docs/spot-v3/spot-account-trade/batch-orders) on one pair. Check each newClientOrderId against success and failure rows.

[Symbol cancellation](https://www.mexc.com/api-docs/spot-v3/spot-account-trade/cancel-all-open-orders-on-a-symbol) includes OCO. Supply one exact symbol and verify the post-cancellation open list.

Preserve the contract code and settlement coin across [trade history](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-historical-order-deal-details) and closed positions. Fee currency is a separate field.

[Order history](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-all-historical-orders) and [trigger](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-plan-order-list), [TP/SL](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-take-profitstop-loss-order-list) and [trailing](https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/query-trailing-orders) families have independent IDs and state codes. The generated order on a TP/SL plan is placeOrderId. Its orderId can be the parent.

The base asset settles inverse contracts. Keep the USD contract value separate from the settlement coin when querying strategy children.
