---
name: bitget-api
description: Use for Bitget Classic cash spot and USDT perpetual orders, market rules, authorized account queries and receipt checks.
---

# Bitget

The public [V3 liquidation channel](https://www.bitget.com/legacy-docs/uta/websocket/public/Liquidation-Channel) covers Classic and unified accounts. Per symbol and position side it reports only the largest liquidation each second. `amount` is quote currency. Do not treat it as a base quantity or a total.

## Classic V2

[Candle updates](https://www.bitget.com/zh-CN/docs/classic/websocket/contract/public/Candlesticks-Channel) carry quote volume at index 6 and USDT value at index 7. No finality flag is supplied. Keep `closed` null.

Check `nativeChannel` for [depth](https://www.bitget.com/zh-CN/docs/classic/websocket/contract/public/Order-Book-Channel). The full `books` stream links updates by `pseq`. A display limit only selects the leading levels. Fixed-depth channels publish complete snapshots.

On the [futures ticker](https://www.bitget.com/zh-CN/docs/classic/websocket/contract/public/Tickers-Channel), require `symbolType=1` for perpetuals. Use `holdingAmount` for open interest and `nextFundingTime` for the next settlement.

Keep [heartbeats](https://www.bitget.com/legacy-docs/classic/quickStart/websocket-intro) running during active streams. Match each confirmation to its product, channel and symbol. The [trade channel](https://www.bitget.com/zh-CN/docs/classic/websocket/contract/public/New-Trades-Channel) publishes taker executions. Use REST for historical trades.

Keep [active account and position ratios](https://www.bitget.com/docs/catalog/classic-common-apidata/classic-common-apidata) separate. The public daily series requires `1Dutc`. The server selects the window. Retain the latest requested observations.

Use [spot history](https://www.bitget.com/legacy-docs/classic/spot/market/Get-History-Candle-Data) with an aligned exclusive end time. [Contract history](https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market) accepts both bounds over at most 90 days. Query the current candle endpoint for unfinished intervals.

## Cash spot

Use `--venue bitget --product spot` for Classic spot. Market buys require quote amounts. Market sells and limits use base size. Preserve the native coin name even if its exchange symbol is uppercase. [Market](https://www.bitget.com/docs/catalog/classic-spot-market/classic-spot-market) · [Orders](https://www.bitget.com/docs/catalog/classic-spot-trade/classic-spot-trade) · [Assets](https://www.bitget.com/docs/catalog/classic-spot-account/classic-spot-account)

## USDT perpetuals

Use the exact USDT symbol including Han characters. Verify baseCoin and quoteCoin and encode the query once.

Follow the [Votli skill](../votli/SKILL.md). Select `--venue bitget` for Classic USDT-FUTURES. Check `vt --venue bitget capabilities` before composing an operation. Stop if the account uses an incompatible API. Never read or enter the passphrase. Confirm the symbol, position mode, margin mode and exact quantity. Pending conditional reads cover profit_loss orders, not other trigger families.

[Markets](https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market) · [Account](https://www.bitget.com/docs/catalog/classic-contract-account/classic-contract-account) · [Position](https://www.bitget.com/docs/catalog/classic-contract-position/classic-contract-position) · [Trade](https://www.bitget.com/docs/catalog/classic-contract-trade/classic-contract-trade) · [Trigger orders](https://www.bitget.com/docs/catalog/classic-contract-plan/classic-contract-plan)

Classic hedge mode encodes the position side in the native side field and the effect in tradeSide. Do not invert the CLI side. For protected batches verify that no position already exists on that side. A change to quantity or price replaces an ordinary order asynchronously and loses attached protection. Only unfilled, unprotected entries can be replaced. Inspect the old order and query the new client ID. Never submit a second order to restore missing protection. A standalone profit or loss plan is not a linked OCO pair.

One-way uses the actual buy or sell side without tradeSide and uses reduceOnly YES for closing orders.

Use `step0` on spot and `scale0` for unmerged [Classic futures depth](https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market). Check `bookDepths` to avoid a silent default.

Classic `/api/v2/spot/market/fills` and `/api/v2/mix/market/fills` are public market prints. Do not use them as order receipts.

[Classic open interest](https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market) is quoted in the base asset.

[Trade rate](https://www.bitget.com/docs/catalog/classic-common-public/classic-common) uses the Classic common endpoint with businessType `spot` or `mix`.

[Max open](https://www.bitget.com/docs/catalog/classic-contract-account/classic-contract-account) requires the contract side and order type. `openPrice` belongs to a limit estimate.

Use [moving_plan](https://www.bitget.com/docs/catalog/classic-contract-plan/classic-contract-plan) with `rangeRate` and `triggerPrice`, without `executePrice`. Query it as profit_loss.

The [Classic execution endpoints](https://www.bitget.com/docs/catalog/classic-contract-trade/classic-contract-trade) do not expose a native batch replacement for ordinary orders.

[Adjust margin](https://www.bitget.com/docs/catalog/classic-contract-account/classic-contract-account) uses the signed amount with the isolated hold side. Verify marginSize.

Use `USDC-FUTURES`, `marginCoin=USDC` and `PERP` symbols together. Check [contract details](https://www.bitget.com/api-doc/contract/market/Get-All-Symbols-Contracts) and never substitute `USDT-FUTURES`.

[Classic cash fills](https://www.bitget.com/legacy-docs/classic/spot/trade/Get-Fills) page by `idLessThan` using the trade ID. Preserve the native fee breakdown and timestamps. Check `createdMs` for the archive window.

Follow [spot order history](https://www.bitget.com/legacy-docs/classic/spot/trade/Get-History-Orders) with normal-order filtering and the order ID cursor. Its market sell size documentation differs from [order detail](https://www.bitget.com/legacy-docs/classic/spot/trade/Get-Order-Info). Verify the unit by ID.

Use a [billing cursor](https://www.bitget.com/legacy-docs/classic/spot/account/Get-Account-Bills) based on bill ID. Interpret quantity with the business type. Account changes include events outside trading.

[Native replacement](https://www.bitget.com/legacy-docs/classic/spot/trade/Cancel-Replace-Order) needs a fresh client reference. A failure can leave the old order canceled. [Concurrent fills](https://www.bitget.com/zh-CN/support/articles/12560603777727) reduce what can be rebooked. Reconcile both IDs.

Use single-symbol [entry batches](https://www.bitget.com/legacy-docs/classic/spot/trade/Batch-Place-Orders) and [cancellation batches](https://www.bitget.com/legacy-docs/classic/spot/trade/Batch-Cancel-Orders). For [replacements](https://www.bitget.com/legacy-docs/classic/spot/trade/Batch-Cancel-Replace-Order), retain both references and check each new client ID, including failed rows.

[Cancellation by symbol](https://www.bitget.com/legacy-docs/classic/spot/trade/Cancel-Symbol-Orders) is asynchronous. Check normal and TP/SL [open orders](https://www.bitget.com/legacy-docs/classic/spot/trade/Get-Unfilled-Orders) separately.

Attach spot exits only on a [normal order](https://www.bitget.com/legacy-docs/classic/spot/trade/Place-Order). Pair each preset price with its matching execute price. A separate TP/SL order cannot use these fields.

[Cash plans](https://www.bitget.com/legacy-docs/classic/spot/plan/Place-Plan-Order) use amount for base size and fill_price for the last trade. Reconcile exact IDs in [current](https://www.bitget.com/legacy-docs/classic/spot/plan/Get-Current-Plan-Order) and [history](https://www.bitget.com/legacy-docs/classic/spot/plan/Get-History-Plan-Order) pages. Do not cancel an executing plan.

Use the settlement-specific productType on [fill history](https://www.bitget.com/legacy-docs/classic/contract/trade/Get-Fill-History), [positions](https://www.bitget.com/legacy-docs/classic/contract/position/Get-History-Position) and [bills](https://www.bitget.com/legacy-docs/classic/contract/account/Get-Account-Bill). Filter ledger rows by symbol and settlement coin.

[Order history](https://www.bitget.com/legacy-docs/classic/contract/trade/Get-Orders-History) covers filled and canceled futures orders. Preserve baseVolume on cancellations. [Trigger history](https://www.bitget.com/docs/catalog/classic-contract-plan/classic-contract-plan) documents a required order reference. Verify a known plan ID instead of assuming an unfiltered archive.

[USDC contract requests](https://www.bitget.com/legacy-docs/classic/contract/trade/Batch-Order) require USDC-FUTURES and USDC margin where applicable. [Modify Order](https://www.bitget.com/legacy-docs/classic/contract/trade/Modify-Order) replaces the original asynchronously. Use the new client ID for reconciliation and reject changes that could remove protection.
