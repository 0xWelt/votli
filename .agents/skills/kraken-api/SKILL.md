---
name: kraken-api
description: Verify Kraken linear futures, Spot REST payloads, API signing, trading pairs, order identifiers, cash quantities, fees and reconciliation for Votli.
---

# Kraken REST

Use the [Votli workflow](../votli/SKILL.md). Develop with synthetic keys and intercepted requests only.

Use [derivatives instruments](https://docs.kraken.com/api-reference/instrument-details/get-instruments) on `futures.kraken.com`. [PF and FF](https://support.kraken.com/articles/360022835891-ticker-symbols-derivatives?mode=consumerapp) separate perpetuals and fixed maturities. Keep XBT in the symbol even when the base is BTC. A negative precision means lots larger than one. USD is the default profit currency. [Eligibility](https://support.kraken.com/articles/360023786632-kraken-derivatives-eligibility) and collateral choices depend on the account. For [recent trades](https://docs.kraken.com/api-reference/market-data/get-trade-history) use the per-market `sequence_id` as the trade ID. The legacy `trade_id` counts within a page.

- For [TWAP](https://docs.kraken.com/api-reference/algo-trading/add-strategy), use the standard spot pair and a relative expiry in seconds. The signed validation must return an empty strategy ID. Creation requires a distinct nonempty strategy ID.
- To recover an ID, check [active strategies](https://docs.kraken.com/api-reference/algo-trading/get-open-strategies) once, then [closed strategies](https://docs.kraken.com/api-reference/algo-trading/get-closed-strategies) by cursor. Repeat the original filters.
- Match [TWAP parents](https://docs.kraken.com/api-reference/algo-trading/query-strategies) to [closed children](https://docs.kraken.com/api-reference/account-data/get-closed-orders) by `strategy_id`. The parent reports total fees in quote currency. Follow the native closed-order cursor. A [stop](https://docs.kraken.com/api-reference/algo-trading/cancel-strategy) can race the final fill.
- Follow [Spot REST authentication](https://docs.kraken.com/exchange/guides/rest/authentication). Sign the exact serialized body and path using an increasing nonce. Never log signed requests. Allowlist flags from [key info](https://docs.kraken.com/api-reference/account-data/get-api-key-info). Keep order modification separate from cancellation.
- Resolve the REST result key from [AssetPairs](https://docs.kraken.com/api-reference/market-data/get-tradable-asset-pairs). Check [OHLC](https://docs.kraken.com/api-reference/market-data/get-ohlc-data) finality and [price-tier fees](https://docs.kraken.com/api-reference/account-data/get-trade-volume). Normalize percentage fees to fractions.
- The OHLC `since` cursor only covers up to 720 committed bars plus the current one. Mark the terminal bar open before filtering. Public captures can repeat the identical current bar when no earlier bar matches.
- For [icebergs](https://support.kraken.com/articles/iceberg-orders), use `ordertype=iceberg` and `displayvol` in base units. Verify the pair minimum, precision and the one-fifteenth floor. The original volume stays the total.
- Check [order flags](https://docs.kraken.com/api-reference/trading/add-order) for volume in quote and post-only. Use one txid for [cancellation](https://docs.kraken.com/api-reference/trading/cancel-order). Check [direct lookups](https://docs.kraken.com/api-reference/account-data/query-orders-info) or match client IDs in [open](https://docs.kraken.com/api-reference/account-data/get-open-orders) and [closed](https://docs.kraken.com/api-reference/account-data/get-closed-orders) orders. Never retry a write automatically.
- For [TradesHistory](https://docs.kraken.com/api-reference/account-data/get-trades-history), filter cash trades by pair and zero margin. Follow the next cursor with taker consolidation disabled. Trim the exclusive start and inclusive end in seconds to the requested milliseconds.

For [closed orders](https://docs.kraken.com/api-reference/account-data/get-closed-orders), select closing time. Filter each account-wide page by pair and leverage before returning cash records. An old order can close in the current window.

Resolve one currency via [Assets](https://docs.kraken.com/api-reference/market-data/get-asset-info) before reading [Ledgers](https://docs.kraken.com/api-reference/account-data/get-ledgers-info). The default wallet can contain margin or non-trade events.

Use [AmendOrder](https://docs.kraken.com/api-reference/trading/amend-order) with one txid. Read the resting limit from the order description. Retain the maker constraint on price edits and keep amend_id separate from the order ID.

[Batch placement](https://docs.kraken.com/api-reference/trading/add-order-batch) preserves request order. [Batch cancellation](https://docs.kraken.com/api-reference/trading/cancel-order-batch) returns a count. Check every ID on one pair, never pass user references, and treat short counts as unresolved.

Use [AddGroup](https://docs.kraken.com/api-reference/trading/add-group) to attach one exit (OTO) or two (bracket). [Templates](https://docs.kraken.com/exchange/guides/general/group-orders) are not active exits. Secondary orders receive new IDs on fills. Reconcile by group, role and primary client ID. Single-order edits or cancellations can affect siblings.

Send independent cash triggers through [AddOrder](https://docs.kraken.com/api-reference/trading/add-order) or one [OCO group](https://docs.kraken.com/api-reference/trading/add-group) with matching sides and sizes. An OCO has no primary or templates. Recheck both members after partial fills.

Use [CancelGroup](https://docs.kraken.com/api-reference/trading/cancel-group) with the native group ID. Check the complete OpenOrders response for matching cash pair, group type and roles. A partial fill can add secondary orders. Match the returned IDs exactly and query members individually. A missing group from open orders alone cannot confirm cancellation.
