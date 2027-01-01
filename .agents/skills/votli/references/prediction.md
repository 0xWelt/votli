# Prediction markets

Select `prediction` explicitly. Check capabilities and command help for the venue, native identifiers, price units and available actions.

1. Use `market get-events` and `market get-event` to locate the exact event and its markets. Follow any native cursor with the same filters. Inspect settlement rules, expiry, timezone and disambiguating details before choosing a market.
2. Use `market get-instruments` and `market get-instrument` for the native market symbol and outcomes. Preserve the protocol version, condition and exact outcome ID as text. Use the ID returned for the intended label. Stop on missing or conflicting mappings.
3. Match `market get-order-book` and `market get-ticker` to that same outcome. Check quote direction, timestamp, depth, tick and minimum size. Never synthesize an opposite quote or assume the last trade is executable.
4. Use `market get-resolution` to inspect the venue's adjudication. A closed market, a proposal or a price of one does not establish a payout. Verify final settlement separately.

Use the authorized funding address for position and order checks. Distinguish the API signer, funding wallet and native signature type. Account for raw balance units and allowance spender separately. A match may leave an unfilled remainder. Inspect your own maker legs, the taker side and settlement status before reporting fills.
