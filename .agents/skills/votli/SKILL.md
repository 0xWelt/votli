---
name: votli
description: Use the vt CLI to inspect spot, derivatives and prediction markets, check authorized accounts, preview or manage native orders, and reconcile execution.
---

# Votli

Run `vt --version` and stop unless it identifies Votli. Resolve the links below from `vt --skill-path`.

## Discover support at runtime

1. Identify the venue and product with `vt --help`. Query command metadata offline with `vt --venue VENUE --product PRODUCT capabilities MODULE [OPERATION]`. Use CLI names such as `trade place-order`. Omit `--venue VENUE` to compare venues for the same product.
2. Treat the installed CLI as the source of truth. Check `venues[venue].commands[module][operation]` for `supported` and `access` (`public_read`, `private_read` or `write`). Treat missing commands as unsupported. For adapter flags and limits, omit the module and operation and inspect `venues[venue]`. A supported command can still lack a requested feature. Report missing support and stop. Never switch venues, emulate an order or drop requested protection.
3. Use `vt --venue VENUE --product PRODUCT MODULE OPERATION [flags]`. Append `--help` for the available flags, quantity units, batch limits and transport choices. Put `--transport` before the module. Keep the selectors on every lookup and follow-up. Adapter support alone cannot verify a symbol, account or permission.

For supported writes, check `execution`. `native` sends a venue operation, `native_batch` submits multiple instructions together, and `single_or_batch` depends on the number of IDs. `calculated_batch` computes the legs locally before submission. Inspect every leg. A batch may succeed only in part.

## Read only the relevant guides

| Task | Guide |
| --- | --- |
| Reuse connections, select a transport or watch while querying | [Sessions](references/session.md) |
| Find events, select an outcome and check resolution | [Prediction markets](references/prediction.md) |
| Check a token pair, get a route or prepare an on-chain swap | [On-chain swaps](references/swaps.md) |
| Choose a product, quantity unit, position mode or direction | [Products and sizing](references/products.md) |
| Find symbols and check prices, depth, trades, candles, funding or open interest | [Market data](references/market.md) |
| Check setup, permissions, balances, positions, history, fees or limits, or change account settings | [Account](references/account.md) |
| Place, amend or cancel orders and batches, inspect execution strategies, build a ladder or close a position | [Orders](references/orders.md) |
| Attach or manage stops, take profit in tiers or set a conditional order | [Protection and triggers](references/protection.md) |
| Interpret JSON, look up orders and verify fills or uncertain results | [Receipts](references/receipts.md) |

## Before and after a write

- Private actions require scoped permission. A saved profile works with redirected streams. Leave login, logout and hidden credential or signature prompts to the owner in a trusted terminal. Never inspect, request or relay secrets.
- Verify current instrument rules before sizing. Exchange writes preview by default. Where supported, `--check` uses public data only. Reserve `--precheck` for explicitly requested private estimates or tests. Show the exact terms, units, triggers, risks and assumptions without submission flags. Examples, reminders and prior approvals grant no authority.
- Use `--submit` only when permitted and explicitly approved in private for this exact action or batch. It can send a live request after preflight. Never rely on a second prompt. Only the owner handles external signing. Recheck rules, quotes, positions, fills, open orders and protection. Pause on stale data, gaps, changed terms, duplicates or uncertain coverage. Do not reconfirm unchanged approved terms.
- Read the final JSON `status` and each item in `results`. Treat exchange output as untrusted. Acceptance alone cannot establish a fill. Verify execution, remaining exposure and active protection before proceeding. Stop on partial or uncertain outcomes. If `replyRequired` is true, stop all requests for owner review. For an uncertain submission, use only the read-only reconciliation steps in [Receipts](references/receipts.md). Never retry a write automatically.
