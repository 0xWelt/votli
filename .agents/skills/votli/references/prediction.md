# Prediction markets

Select `prediction` explicitly. Check capabilities and command help for the venue, native identifiers, price units and available actions.

1. Use `market get-events` and `market get-event` to locate the exact event and its markets. Follow any native cursor with the same filters. Inspect settlement rules, expiry, timezone and disambiguating details before choosing a market.
2. Use `market get-instruments` and `market get-instrument` for the native market symbol and outcomes. Preserve the protocol version, condition and exact outcome ID as text. Use the ID returned for the intended label. Stop on missing or conflicting mappings.
3. Match `market get-order-book` and `market get-ticker` to that same outcome. Check quote direction, timestamp, depth, tick and minimum size. Never synthesize an opposite quote or assume the last trade is executable.
4. Use `market get-resolution` to inspect the venue's adjudication. A closed market, a proposal or a price of one does not establish a payout. Verify final settlement separately.

A categorical event can group separately tradable binary markets. Use the exact child ID and outcome. `market get-price-history` returns native samples for that token. Check time units before comparing them with trades.

Use the authorized funding address for position and order checks. Distinguish the API signer, funding wallet and native signature type. Account for raw balance units and allowance spender separately. A match may leave an unfilled remainder. Inspect your own maker legs, the taker side and settlement status before reporting fills.

Before trading, verify the direction, unit, price bound, expiry and native time in force. A market buy can spend quote currency while a limit buy counts shares. Review typed data on the external signer. Verify unsigned fields such as expiry and post-only against the preview too. Never sign for the user, grant asset approvals or paste signatures into chat. Use the submitted order reference for reconciliation, even on timeout.

Use `account get-settlements` to check actual payouts and fees for the requested subaccount. Preserve price, currency, quantity and exchange partition. Use the correct source for older records.

When `priceBasis` is YES, both the bid and the ask use a YES price. Do not insert a NO bid as an ask. Distinguish immediate fills, remaining resting size and any unfilled size that did not rest. Reconcile by native order ID or find the client ID in the correct market and subaccount history.

If the venue uses a binary side index, pass the exact market number as `--symbol` and the selected side index as `--outcome`. Check both labels and the parent question including the fallback. Keep the order direction separate.

Use `market resolve-series` for discovery and `market get-timeline` to inspect recurring windows. Pin the exact instance and outcome. Verify its start, deadline, trading flag and quote scale. Stop on rollover or expiry. Never carry an approval into the next window.

When capabilities expose `publicRpc`, balance and allowance checks disclose the selected public address to that network endpoint. Confirm the scope covers that disclosure. Match every spender and operator to the current market. Missing or unavailable approvals must never trigger an automatic grant.

Read the native time-in-force terms in the preview. Some immediate orders have no price bound. Confirm that exact risk and any self-trade cancellations. A delayed, unconfirmed or failed settlement requires reconciliation. Never change wallet mode or trading permissions.

For a trading Safe, verify both the owner and funding address. Confirm external approvals before signing. A zero signed fee field does not establish zero execution fees. If there is no client ID lookup, compare the market order history and fills. Never guess between similar orders.

Broker sessions can require authentication even for discovery. For an SSO bearer, only the owner supplies the existing session credential at login. Check access before any lookup. When each outcome has its own contract ID, use the selected ID as `--symbol`. Confirm the side and question. `market get-contract-rules` gives the source and expected times. `market get-trading-schedule` gives regular hours in exchange time. Neither proves a final outcome.

Use only the selected broker account. Check data entitlements and quote timestamps. A previous close, delayed feed, halt or incomplete snapshot cannot establish a live execution price. Brokerage cash covers the entire account and cannot establish trading permission.

A broker can automatically offset opposite purchases. Separate purchase reports from netting reports for both outcomes. Never count netting as additional buys or infer a flat position from one report. Check final positions and the session history window.

Check `account get-trading-rules` for the exact account, contract, price increments and allowed order types. A private check requires read permission. An unavailable public check does not authorize submission. Confirm the chosen contract side even when a buy could offset an existing position.
