# Market data

## Live updates

Some incremental books require an initial public REST snapshot. Allow time for synchronization. A depth limit bounds the returned view. Do not assume the feed covers changes outside the venue's snapshot range.

Read the unit on each public trade. When an event includes `baseUnit` and `quoteUnit`, quantity is in the base asset and price is quoted per base unit. Keep the native symbol and product with the trade ID.

Use `market watch-order-book` for a synchronized book. Set `--limit` for depth per side. For fixed-depth feeds, consult `wsDepths` and `defaultDepth`. Discard the old view on a gap. Wait for a new synchronized update before using either side. Check `timestamp`, `sequence` and warnings. Sequence numbers and resets follow venue rules.

Use `market watch-ticker` for native ticker updates. Only rely on bid and ask fields when provided. Check the `transports` of `market get-ticker` before assuming that a watch can serve a snapshot. Check the exchange timestamp before use. Silent markets may produce no new quote. Public streams can share a connection within the same exchange session.

Use `market watch-mark-price` for the venue's mark. Check `source`, `price` and `timestamp` before use. Keep the mark separate from the last trade.

Use `market watch-index-price` with a contract symbol. Match `instId` to the request and, where supplied, `indexId` to the exchange index. Only `source=index` describes the index.

Use `market watch-funding-rate` for rates. Check `kind` and `sourceField`. `nextFundingTime` is the settlement time of the displayed rate. Confirm actual past settlements with `market get-funding-rate-history`. A cached rate expires at settlement even if recently received.

Use `market watch-candles` with an advertised `--interval`. Revisions of the same `openTime` update a single bar. Use the venue's `closed` flag for finality. After a gap, query historical candles separately. No watch fabricates missing bars.

Use `market watch-open-interest` for the venue's outstanding quantity. Check `quantityUnit`, `baseUnit`, `scope` and `timestamp`. `baseAmount` and `usdValue` are optional exchange figures.

Use `market watch-liquidations` for native events. Check `nativeScope`, the product and each event's `instId`. Only request a symbol where the channel supports that filter. Updates can be sampled and omit events. Never infer totals or personal fills from this stream.

Look up `market watch-trades` in capabilities. It uses a native public WebSocket and retains the venue's trade aggregation and native size. Each line is an update, a gap or a final result with counts. In a JSON Lines session, consume every `event` for the request ID until its `result`. Treat gaps and silent timeouts as incomplete. Reconcile gaps separately. An aggregate can represent multiple matches.

Set `--max-events` and/or `--duration` in seconds. The first bound reached stops the watch. With no flags the default is one update within 30 seconds. Use `--follow` alone for continuous monitoring. Use a standalone command or an individual session request, outside concurrent read groups.

Preserve the native symbol’s case and punctuation. Quote symbols containing parentheses in the shell, for example `--symbol 'GOLD(XAUT)USDT'`. If the venue uses numeric identifiers, verify the order asset, pair index and token IDs separately. Some markets constrain price by both significant figures and decimal places. Oracle, mark and midpoint values cannot establish a last execution price. Keep indicative funding separate from settled history.

## Resolve the instrument

- `market get-instruments` searches the selected product. Where available, combine `--base` with a case-insensitive symbol substring via `--search`. Supply the underlying if `catalogBaseRequired` is true. Where returned, `sourceCount` counts fetched rows. `excluded` counts rejected rows by `exclusionReasons` (product, availability, symbol, unsupported features or invalid rules). `filtered` counts valid rows outside your search. `unverifiedOrderRules` counts matches with a rule gap. `catalogScope` distinguishes a snapshot within the selected scope from one page. For a page, check `firstPage`, `hasNextPage` and `possiblyTruncated`. Continue with `nextCursor` or `nextPage` under the same filters. The final page alone can omit prior records. Use the exact symbol lookup to investigate. Never infer account eligibility from a catalog.
- `market get-instrument` returns the rules for one native `--symbol`. Use it to validate the selected series and its current rules before preparing an order. Keep the symbol on subsequent reads. If `order_rule_gap` is present, public data is available but the named order rule is unverified. Stop before submitting.

## Choose the data source

| Command | How to interpret the result |
| --- | --- |
| `market get-ticker` | Compare last, bid and ask. Check their timestamps before using a quote. |
| `market get-mark-price` or `market get-index-price` | Verify `source`, `price` and `timestamp` for the requested reference. Never substitute a different trigger basis. |
| `market get-order-book` | Check supported depths and price basis. Some event books contain bids for two different outcomes. Stop on a crossed or incomplete book. |
| `market get-recent-trades` | Public trades are newest first. `takerSide` identifies the aggressor. Public prints cannot confirm a private fill. |
| `market get-candles` | Select `--interval` and `--limit` from `candleIntervals` and `candleLimit`. Check `missingIntervals` and `includesOpenCandle`. `intervalElapsed` only compares timestamps. Trust `closed` when explicitly supplied. |
| `market get-option-summary` | Specify one complete series. Read native and Black-Scholes Greeks separately. Forward prices and volatilities are distinct from premiums and account exposure. |
| `market get-long-short-ratio` | Select `--sample` and the native `--period` from capabilities. Each defaults to the first listed value. Compare only matching cohorts, time buckets, scope and denominators. Distinguish each side’s share of the sample from the long-to-short quotient. Missing values stay unknown. |
| `market get-position-tiers` | Check `scope`, `tierUnit` and the requested margin mode. Public tiers do not establish account eligibility, current leverage or remaining order capacity. |
| `market get-open-interest` | Compare `quantityUnit`, `scope` and `interval` before comparing totals. Native scope may leave counting conventions unspecified. |
| `market get-funding-rate` | Check `kind` and `sourceField` for the current or latest rate. `nextFundingTime` identifies a scheduled event. |
| `market get-funding-rate-history` | Use `fundingHistoryLimit`. Settled rates are signed decimal fractions. Verify account payments separately. |

Read sizes and `volume` in `quantityUnit`. Read `baseVolume` in `baseUnit` and `quoteVolume` in `quoteUnit` when provided. Treat missing values as unknown. Exchange times are epoch milliseconds unless stated otherwise. Local `receivedAt` alone cannot establish freshness.

## Replay market data

- Check `candleWindow` or `fundingHistoryWindow` before passing both `--start-time` (inclusive) and `--end-time` (exclusive) in UTC milliseconds. Use the exact `openTime` or `fundingTime` without rounding.
- Respect `candleWindowDays` for the whole request. A page may also be capped by `candlePageLimit` or `candlePageDays`. Follow every `remainingWindows` range with the same symbol and interval. Monthly bars can follow a calendar or a fixed duration.
- Check ascending timestamps, duplicates and gaps across pages. Check `retentionLimit` when present. A short page cannot prove full retention. Never fill gaps with synthetic data.
