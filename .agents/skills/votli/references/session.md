# Connections and foreground sessions

## Independent commands

Run a standalone `vt --venue VENUE --product PRODUCT market COMMAND` for a single public query. Separate invocations of the same installation and user can share an HTTP pool per venue and product over a private local Unix socket. The first query starts a local process on demand. It exits after 30 seconds without clients. No setup or background command is required.

Standalone public watches share the same service. For example, a running `vt market watch-ticker --symbol BTC-USDT-SWAP --follow` can supply a fresh quote to `vt --transport auto market get-ticker --symbol BTC-USDT-SWAP` in another terminal. Each watcher has its own bounds. Closing one client ends its subscription without stopping other clients.

Standalone account and order lookups and authenticated watches can also share connections. Public calls use the public pool. For private connection reuse, check `interactiveSession` and use a saved profile. The flag describes session support. Redirected streams work too. Check the active account before each request. Active callers cannot switch accounts. A new profile gets a separate pool after the last active caller leaves. Private pools expire after 30 seconds of inactivity even if public watches are running. File exports run directly.

For an approved single order or native batch supporting both `interactiveSession` and `wait`, use the existing `--submit --wait` with default routing. Independent commands can reuse the private connections. A live preview must reach that client and the required subscriptions and checks must succeed before submission. The handoff is automatic and scoped to this command. It does not authorize another order. Keep each separately authorized order on its own invocation and [verify its receipt](receipts.md) before the next. On an ambiguous handoff, use the client identifiers in `events` to reconcile. Never replay the order.

Set `VOTLI_DAEMON=0` to run directly. If local IPC is unavailable, the CLI can run directly before forwarding. It never repeats a forwarded operation on connection loss. Help, capability discovery and offline previews do not start the service.

## Routing

Use `--transport auto` (default), `rest` or `ws` before the module or before `session`. A per-command choice only affects that command. In Python use `with exchange.using_transport("ws"):` around calls. Check `transports` on the command in capabilities for WS support.

In auto mode, an equivalent active watch can serve an existing read. The symbol, product, depth and exchange session must match. If present, `wsDepths` lists the exact book sizes available on WS. Check the read's `maxAgeMs` in capabilities. Local receipt age and exchange update age must both meet that limit. A gap, stop or stale view restores the REST read. Check the returned `transport`. A forced WS read waits up to eight seconds for a synchronized view if needed. Some streams require public REST instrument checks or initial depth snapshots. A forced route never substitutes another operation. A recent-trade query still needs its history endpoint.

Standalone calls sharing the local service and commands in a foreground session use the same routing rules, with separate pools. A second matching query within 30 seconds starts a shared public watch. Cold reads still use REST while the stream synchronizes. A forced WS query starts warming immediately. Each pool retains up to eight such views, each expiring after 30 seconds without another matching query. Forced REST calls bypass warming. Pass `--transport auto` explicitly to see `rest` as well as `ws` on eligible reads.

## Foreground sessions

Start `vt --venue VENUE --product PRODUCT session` once. Keep that process open and send one command per line, starting with the module. Use shell-style quoting for spaces. No shell expansion or command execution occurs. Read one complete JSON line per command and check its `exitCode` and `status` before proceeding. A bad command does not terminate the session. Use `exit` or close stdin to release connections.

Use public reads and offline previews. For a private read, watch or live order, check `interactiveSession` in command capabilities. Obtain specific permission and use one request at a time. A session accepts piped input, uses a saved profile and refuses a change of identity. Never supply credentials in a session command. Discover support and help outside the session. Start a separate process to change the venue or product. The session reuses HTTP connections and rate limits, never an earlier command's permission.

Example input for an OKX USDT perpetual session:

```text
market get-ticker --symbol BTC-USDT-SWAP
market get-order-book --symbol BTC-USDT-SWAP --limit 5
exit
```

Send `session-status` on its own line (JSON Lines `{"id":"health","argv":["session-status"]}`) or use `exchange.session_status()` inside an open Python context. This local check never opens a connection or extends its lifetime. Inspect connection state, successful reconnects, subscription confirmations and `lastUpdateAgeMs` since receipt. A quiet channel can be healthy. Use `views[].reusable` to check whether a matching snapshot can use WS. The CLI also returns active `watchIds` for `unwatch`.

## Order execution

Use a separate line per order or native batch. Only submit a specifically approved plan with an explicit `--submit` on that request. Recheck the live preview on stderr and read the final JSON before sending the next command. When supported, add `--wait` for [execution and protection checks](receipts.md). An active matching watch shares its subscription with the wait. After the last waiter leaves, the session unsubscribes and can keep the connection idle for up to 30 seconds. Each new wait checks subscription readiness again. Closing the session releases the socket. Subsequent orders default to preview again.

Keep a unique request ID for every JSON Lines submission and a new client order ID when supplied. A repeated submission ID is rejected within the session. Reconcile every unknown or partial result by its original identifiers. Do not create a new ID to bypass this check. Piped commands can submit live orders. Send only trusted, individually authorized commands and verify each result before sending the next. Keep stdout and stderr separate.

## Structured input

Use `session --jsonl` for an agent. Send a JSON object with exactly two keys. Use a distinct `id` of 1 to 64 ASCII letters, digits or `._:-` characters. Supply `argv` as a list of strings, one per token. Close input to finish. Match the returned `id` even on command errors. Read the complete command response under `result`. Malformed envelopes return a null ID. Keep session IDs separate from client and exchange order IDs.

```json
{"id":"quote-1","argv":["market","get-ticker","--symbol","BTC-USDT-SWAP"]}
```

For independent public reads only, send one JSON array of up to eight such objects on a single line. Use distinct IDs within the group. The existing venue limits still apply. Results arrive in input order, one line per request, before processing the next input line. Invalid framing, duplicate IDs, private operations or writes reject the whole group with a null ID. Individual argument or API errors appear under the affected ID. Keep dependent operations on separate lines.

## Subscribe to several instruments

Where `maxSymbols` permits it, repeat `--symbol` on a public watch. For Python use `symbol=(first, second)`. Each channel uses one native subscription for the new symbols. Read `instId` on every update. A connection gap may name the full group in `instIds`. The event limit covers the whole subscription. For a one-shot check, the first update may cover only one symbol. Use `--duration` or `--follow` to collect more. Each instrument keeps its own book and latest quote.

## Keep watching during other commands

Add `--follow` to a watch in a foreground session. The local `started` event gives the subscription ID. Wait for an actual update before using any data. Keep reading lines while sending other commands. In text mode the session assigns an ID such as `watch-1`. In JSON Lines mode the request ID is the subscription ID. Use a fresh ID for each other command. Match streamed `event` objects and the final `result` by ID.

Stop one subscription with `unwatch ID`. This ends the local watch only. EOF stops all watches and exits. Finite watches finish before the next input line.

```jsonl
{"id":"live","argv":["market","watch-ticker","--symbol","BTC-USDT-SWAP","--follow"]}
{"id":"end","argv":["unwatch","live"]}
```

## Private updates

Use the original read-only lookup in the same session to check a receipt. Keep the venue, product, symbol and order ID fixed. These snapshots use REST independently of any active watch.

Use `trade watch-orders` with an exact symbol. The `snapshot` event reports pending orders from REST after subscription confirmation. Only updates count toward `--max-events`. After a `gap`, a recovery snapshot contains changes from a bounded check of open and recent completed orders. Recovery follows native cursors for orders, strategies and fills. Check `possiblyTruncated` for a page limit or a stalled cursor. Even a complete snapshot only covers the venue's retention window. Never infer a fill or cancellation from absence. Recheck specific order IDs independently. Attached parameters alone cannot prove protection.

For spot orders, read `quantityUnit` and `fillUnit` separately. A quote-sized market order reports fills in the base asset. Do not subtract the two quantities.

Use `trade watch-fills` to follow personal executions. Deduplicate by instrument and trade ID and order by `fillTime`. Each fill uses its own size and fee. Never sum cumulative order quantities. Recovery snapshots can contain newly discovered fills. Reconcile gaps and truncated pages against fill history.

Use `trade watch-algo-orders` for supported native strategies. Check the product’s strategy types first. Match the strategy ID and client label. A triggered strategy can create a separate order. Verify each generated order ID and its fills independently. Check the exact strategy again before relying on a live stop. Silence cannot prove it remains active.

Use `account watch-positions` for a single contract. Check position ID, margin mode and side. A signed net quantity can be negative. Missing rows in partial updates do not imply zero. Recheck positions after gaps. Position changes alone cannot establish which order filled.

Use `account watch-balance` to monitor the settlement currency. For spot, specify one asset with `--asset BTC`. Check available balance and equity separately. An omitted currency gives no new balance. Recheck with `account get-balance` before using available funds.
