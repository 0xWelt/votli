# Prediction markets

Set `--product prediction`. Check capabilities and help before each operation. Verify the account, product and permissions even for market data.

## Identify the contract

1. Find the question with `market get-events` and `market get-event`. Keep pagination filters unchanged. For recurring events use `market resolve-series` and `market get-timeline`. Pin the exact window. Stop on rollover or expiry. Never carry approval into the next window.
2. Match `market get-instruments` and `market get-instrument` to the question, rules, expiry, timezone and protocol version. Check the parent, child, any fallback and both outcome labels. Preserve IDs as text. Never guess a missing mapping.
3. When a token or side index identifies the outcome, pass the child market as `--symbol` and the exact ID as `--outcome`. If each side has its own tradable contract ID, that ID is the symbol. Verify the outcome separately from the order direction.
4. Check `market get-contract-rules` for the source and expected times, and `market get-trading-schedule` for regular exchange hours. A deadline alone does not settle an event.

## Verify a quote and order

Check capabilities before using `market watch-order-book`, `market watch-trades` or `market watch-ticker`. Some market streams require a signed handshake. For `private_read` streams, use the existing interactive profile and keep ordinary public reads independent. Where an outcome ID is required, include `--outcome` alongside `--symbol`. A gap invalidates the previous view. Wait for a fresh snapshot before comparing levels.

- For `market get-recent-trades`, match the selected market and each outcome. Separate taker direction and token quantity from collateral cost. A transaction hash may cover multiple executions. Public activity cannot establish a private fill.
- For `market get-price-history`, check the time unit. Where offered, select `--interval`, `--start-at` with optional `--end-at`, or `--as-of`. Keep the original outcome and filters on every page. Inspect `resolutionSeconds` per observation. An empty series gives no price. Check `lookbackSeconds` separately from observation spacing. Some histories include fallback values or a final payout.
- `market get-trading-schedule` gives exchange hours and maintenance. Check the session time zone, individual market cutoff and any pause separately.
- For `market get-candles` with `--period-interval` in minutes, use inclusive candle end times in Unix seconds for `--start-ts` and `--end-ts`. Select `--source live` or `historical` by market archival status. Keep YES bid, ask and trade prices separate. Empty trade prices give no execution evidence.
- Check `quantityUnit` and `scope` on `market get-open-interest`. Keep gross market value distinct from contract counts. Missing data cannot establish zero exposure.
- Match `market get-order-book`, `market get-ticker` and `market get-price-history` to the same outcome. Verify scale, time units, subscription and freshness. Never infer a live price from a halt, delayed feed, previous close or last trade. Check the book’s own price basis. With unified YES pricing, both sides quote YES. A pair of native bid ladders keeps each outcome’s own prices. Never synthesize the opposite book.
- If supported, check `account get-trading-rules` for account eligibility, contract, tick, minimum and time in force. An unavailable public check grants no permission for a private read. Only the owner supplies a session credential at login. Use the selected account. Brokerage cash covers the whole account.
- Confirm size units, price bounds and self-trade behavior. A market buy can spend quote currency without a price cap. Verify existing exposure on both sides. An opposite purchase may automatically offset or reverse a position.
- Verify the signer, funding wallet, signature type, spender and operator. Obtain permission before `account check-approval` sends an address to a public API or RPC node. Check the chain and block or cached timestamp. An operator flag and an allowance are separate. For a Safe, match its owner and funding address. Confirm existing approvals. Never grant them, switch wallet mode or sign for the user. Check unsigned terms such as expiry and post-only too.

Use `trade place-batch-orders` within `batchLimit`. When `batchOutcomes` is available, repeat `--order OUTCOME_ID PRICE QUANTITY` with one market, side, unit and policy. When `priceBasis` is YES, use `--order SIDE YES_PRICE COUNT [CLIENT_ID]` with one subaccount and ticker. Check aggregate balances, approvals and every signature. Never retry a batch following missing or partial results.

For `trade cancel-order --order-ids`, confirm every native ID and check the maker, market and unmatched size. Stay within `cancelLimit`. When `batchLimitByAccount` is set, the tier and write capacity are checked at submission. Other requests can still consume the available tokens. Reconcile partial results by ID and check concurrent fills.

Use `trade decrease-order` for an approved reduction in outstanding contracts. Specify `--unit contract` and either `--reduce-by` or `--reduce-to`. Verify the original order and any intervening fills. Reducing to zero requests removal of all remaining size. Never fall back to another action.

## Reconcile

Use `trade get-order-queue-position` for an exact order or `trade get-order-queue-positions` for one subaccount filtered by market list or event. Only same-price, same-side contracts ahead count. A zero count cannot prove a fill. Recheck an order that changed during the lookup.

Read `account get-redemptions` for the exact funding wallet. Use `--condition` for a single condition ID. Keep the original query and follow the account cursor even if the requested wallet has no matches on this page. Verify any subsequent transfer separately.

Use `account get-positions-snapshot` with `--address` and `--date YYYY-MM-DD` for a closed UTC day. Keep the date and wallet fixed across cursors. Read daily totals once from the first page. Check `priceSource` and the share threshold before comparing valuations. Settlement values cannot confirm a redemption.

For history with `--address` and `--outcome`, supply the original market and exact side index. Use UTC milliseconds for fill bounds. Order and fill limits can apply to the entire address before filtering. `outcomeSettled` refers to the market, independently of order status or a payout.

For `trade get-fill-history` with `--signer` and `--maker`, match the funding wallet to the condition. Use paired UTC millisecond bounds aligned to seconds for older matches. Multiple orders can share a transaction hash. Check the settlement state on each match.

For `trade get-order-history` with `--statuses`, repeat the flag to narrow the states. A full page with `possiblyTruncated` and no cursor cannot establish complete history.

Use the native order ID or a unique client reference. Compare order history and fills on the same market and subaccount. Never guess between similar orders or repeat a submission. Separate maker and taker fills, resting size, unfilled cancellations and broker netting. Verify both positions.

Use `market get-resolution` for adjudication and `account get-settlements` for actual payout and fees. Match currency, account and partition. A proposal, closed book, or price of one cannot prove payout. A zero signed fee field cannot prove zero fees.
