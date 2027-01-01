# Products and sizing

Read `products` in `vt --venue VENUE capabilities`. The list identifies the products available on that platform. Repeat discovery with the exact venue and product before preparing a request. A shared venue name does not imply shared account access. Check each command’s `access` even for market data. Use `vt login` only for an adapter with a local credential profile. Keep an address, account or subaccount tied to its original platform and network.

Use `defaultPositionMode` only when the selected adapter reports it. It describes a request default, not the account. If `positionSideRequired` is true, pass an explicit supported side.

Before sizing, check the native `--symbol`, base, quote, settlement and trading status against the current instrument rules. Respect tick size, quantity step and bounds. Never carry approval, quantities or IDs across products, even if the symbol matches.

## Choose the product

| `--product` | What to verify |
| --- | --- |
| `spot` | An unleveraged cash pair. Check spendable balances and pending orders. Omit derivative flags. Check `attachedProtection` and native exit support separately. |
| `prediction` | Match the [event, contract and outcome](prediction.md) before interpreting quantities or prices. |
| `swap` | Use [on-chain swaps](swaps.md). Verify the chain, addresses, raw token amounts and routing before acting. |
| `usdt_perpetual`, `usdc_perpetual` | Check quote and settlement currencies separately. Check the native unit and multiplier. A public listing alone does not establish trading support. |
| `usd_perpetual` | Check the native symbol and lot precision. For multi-collateral contracts verify the account’s collateral and profit currency separately. |
| `coin_perpetual` | Verify the settlement coin and the contract face value. |
| `usdt_futures`, `coin_futures`, `usd_futures` | Check the exact series, `rule_type` when present and `expires_at` in UTC milliseconds. A perpetual-style contract with an expiry is still dated. Recheck pre-market terms after conversion. Preserve `view_only` and `session_open` on brokered products. |
| `option` | Match `underlying`, `expires_at`, `strike_price`, `strike_currency` and `option_type`. Quote `--price` in `premium_currency` and check `price_bands` at that premium. Buying a put to open is a long position. |

For inverse contracts, multiply the contract count by `contract_size` to get face notional in `contract_value_currency`. For dated products recheck active terms with `--check`. An offline preview cannot verify expiry or liquidity.

## Choose the quantity

- Use a positive `--quantity` for a single sized order. Give `--unit` explicitly even when `unitRequiredForQuantity` is false. Votli does not convert units. For a notional request agree on the reference price, rounding and tolerance before proceeding.
- For spot read `limitUnits`, `marketBuyUnits` or `marketSellUnits` for the selected side and order type. `base` denotes asset quantity. `quote` denotes the amount to spend or receive.
- For derivatives use `nativeUnit` (`contract` or `base`) consistently across an order, batch or tier schedule. Check `entryLeverageRequired` for entries. Omit quantity units on reads.

## Choose the derivative direction

Match `--position-mode` and `--margin-mode` to the account and check `positionModes` and `orderMarginModes`. Specify `--position-mode one-way` for net positions, including on changes and cancellations that take this flag. Check the command default and supported modes for this route. Never switch account mode to fit an order.

| `--position-side` | Open with `--side` | Close with `--side` |
| --- | --- | --- |
| `long` | `buy` | `sell` |
| `short` | `sell` | `buy` |

For a sized close check `reduceOnly` and request `--reduce-only` with the closing side. Inspect `effect`, `reduceOnlyRequested` and `reduceOnlyVia` in the preview. Stop if the intended reduction cannot be guaranteed. A net position can change before a resting order fills. Recheck exposure after execution.
