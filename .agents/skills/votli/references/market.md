# Market data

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
| `market get-candles` | Choose `--interval` and `--limit` using `candleIntervals` and `candleLimit`. Bars ascend by `openTime`. When `candleWindow` is true, use paired `--start-time` (inclusive) and `--end-time` (exclusive) in UTC milliseconds to select openings. Respect `candleWindowDays` if present. Follow each `remainingWindows` range with unchanged symbol and interval. A short page cannot guarantee complete coverage. Follow returned boundaries for monthly bars since some venues use fixed durations and others use calendar months. Check `includesOpenCandle` and `missingIntervals` when present. `intervalElapsed` compares the scheduled close with request time. Trust `closed` only when explicit. Never fill gaps. |
| `market get-open-interest` | Compare `quantityUnit`, `scope` and `interval` before comparing totals. Native scope may leave counting conventions unspecified. |
| `market get-funding-rate` | Check `kind` and `sourceField` for the current or latest rate. `nextFundingTime` identifies a scheduled event. |
| `market get-funding-rate-history` | Inspect settled rates oldest first within `fundingHistoryLimit`. If `fundingHistoryWindow` is true, select `fundingTime` with the same paired UTC bounds and follow `remainingWindows`. Keep millisecond offsets. Funding rates are signed decimal fractions. Check for gaps before aggregating them. An account payment requires separate evidence. |

Read sizes and `volume` in `quantityUnit`. Read `baseVolume` in `baseUnit` and `quoteVolume` in `quoteUnit` when provided. Treat missing values as unknown. Exchange times are epoch milliseconds unless stated otherwise. Local `receivedAt` alone cannot establish freshness.
