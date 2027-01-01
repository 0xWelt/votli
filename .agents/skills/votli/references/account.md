# Account

## Local setup

Check `vt status` or `vt --venue VENUE status` offline. A configured key still needs verification. The owner runs `vt login` or `vt logout` in a trusted terminal without `--product`. Omit `--venue` for the interactive selector. Enter cancels.

Credentials are plaintext in `~/.votli/config.toml`. Never inspect the file or handle secrets. For a PEM API signing key, the owner enters one line in the hidden local prompt with literal `\n` separators. Logout removes only the selected local entry. The exchange key remains active.

If the CLI moves, run `vt skill install` to refresh the directory link, then reload the agent. `vt skill uninstall` removes the managed link.

## Authorized reads

If a command asks for an address, confirm the trading account or subaccount. An API signer may have a different address. Public accessibility does not grant permission to share a person's account data. Keep spot balances and margin summaries separate. Never add them together without establishing how the account is funded.

| Command | What to verify |
| --- | --- |
| `account get-permissions` | Read `scope` and `tradeScope` before interpreting `canTrade`. Null or omitted flags are unknown. A key can authenticate while the account or instrument remains ineligible. |
| `account get-balance` | Distinguish available funds from equity. Select `--asset` when `balanceAssetRequired` is true. |
| `account get-positions` | Match symbol, side, mode, margin and available size. Keep a position’s notional limit separate from remaining opening capacity. An empty result cannot establish account settings. Account for pending closes and active protection. |
| `account get-greeks` | Select a single uppercase `--asset` or omit for all. These native totals can include exposures beyond options. Keep valuation bases separate. Blank Greeks and unavailable timestamps remain unknown. |
| `account get-leverage-brackets` | Read `basis` and `tierUnit` for the native floor and cap. Preserve any adjustment coefficient separately. These account brackets cannot establish current leverage or capacity. |
| `account get-max-order-size` | Read `maxSizeScope` and supply the requested price, leverage, margin mode or side. For `order_price_type` supply `--order-price-type` from `maxSizePriceTypes`. Read the native `quantityUnit` separately from the collateral asset. A single-order ceiling does not establish available capacity. |
| `account get-fee-rates` | Interpret decimal rates using `scope` and `positiveMeans`. An `account_product` schedule can omit market-specific adjustments. Instrument `public_fee_rates` are published fractions and can differ from personal rates. Verify actual charges in fills or bills. |
| `account get-bills` | Where available, use `--asset` for spot bills and `--symbol` for contracts. For account-wide offset pages, keep `--from-ts`, `--to-ts` (Unix seconds) and `--bill-type` fixed. Check `offsetMayShift` and `nextOffset`. Check `billFilters` and `identityFields` before paging or deduplicating. Hold the window fixed for `nextPage` and split it if `narrowWindow` is true. Check the returned scope and settlement status. An asset ledger can span markets. Preserve native signs and fee currencies. Keep fees, funding, realized results and adjustments separate. When `symbolCoverageVerified` is false, the matching records cannot establish total PnL. |
| `account get-non-funding-ledger-updates` | Use one address-wide result across products. Preserve separate events under the same hash, fees and token units. Check `partialDetails` before interpreting a change. A transfer can move funds inside the same account. |
| `account get-funding-payments` | Match the trading account and market. Use the signed payment and stated currency. Public rates cannot establish the account amount. Account for Indexer lag and shifting page offsets. For ranged results, resume at the inclusive `nextStartTime` and reconcile overlapping records. A full address page may have no matches for this coin. |
| `account get-position-history` | Compare `positionHistoryKind` with `historyKind`. Updates, closes and realized PnL describe different events. Never reconstruct position cycles from fills. |

For a custom history window provide both `--start-time` (inclusive) and `--end-time` (exclusive) in UTC milliseconds. Preserve the native timestamps and check for truncation. Use `--export-dir` only with permission and a private directory.

## Changes need separate approval

Confirm the target and any `--scope` (symbol, product or account). Inspect current values and blocking orders or positions before previewing a change. Never clear orders or change settings as a side effect of a trade.

- `account get-position-mode` and `account set-position-mode` inspect or switch between hedge and one-way. Check `positionModeScope` and `positionModeReference`. Account scope can span multiple products. Inspect read and write support independently. A symbol used for a read may identify a wider write scope.
- `account get-margin-mode` can report portfolio margin in addition to cross or isolated. Check `marginModeScope` and the account model. Verify `account set-margin-mode` support independently. When `selectedPerOrder` is true, `activePositionModes` describes existing positions. An empty list leaves the next order’s mode undecided.
- `account get-leverage` and `account set-leverage` read both sides or set `--leverage` for the selected margin mode. Check `leverageScope` before comparing expiries. When `sharedAcrossSides` is true, both values describe a single setting. A `leverageSource` of `open_position` describes existing exposure. An `isolated_setting` can exist without a position. Null means no observed value for that side. Check `leverageWriteModes` before changing leverage, then `isolatedHedgeLeverage` and whether the value applies to one or both sides.
- `account adjust-isolated-margin` adds or reduces collateral on an existing isolated position. Give `--direction` and a positive `--amount` in the settlement asset. Verify the expected margin change and unchanged position size.

Inspect `verified` and read back the affected state after acceptance. Never repeat a relative adjustment on an uncertain result.

For `external_eip712`, the owner verifies the production endpoint, domain, API signer, user address and exact message on a trusted terminal. A private query can also require a signature. Check the nonce unit separately from the optional deadline. Keep the signed value out of arguments and chat. Do not assume a read signature is harmless or reusable.
