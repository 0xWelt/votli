# Foreground sessions

Start `vt --venue VENUE --product PRODUCT session` once. Keep that process open and send one command per line, starting with the module. Use shell-style quoting for spaces. No shell expansion or command execution occurs. Read one complete JSON line per command and check its `exitCode` and `status` before proceeding. A bad command does not terminate the session. Use `exit` or close stdin to release connections.

Use public reads and offline previews only. Discover support and help outside the session. Start a separate process to change the venue or product. The session reuses HTTP connections and rate limits, never an earlier command's result or permission.

Example input for an OKX USDT perpetual session:

```text
market get-ticker --symbol BTC-USDT-SWAP
market get-order-book --symbol BTC-USDT-SWAP --limit 5
exit
```

## Structured input

Use `session --jsonl` for an agent. Send a JSON object with exactly two keys. Use a distinct `id` of 1 to 64 ASCII letters, digits or `._:-` characters. Supply `argv` as a list of strings, one per token. Close input to finish. Match the returned `id` even on command errors. Read the complete command response under `result`. Malformed envelopes return a null ID. Keep session IDs separate from client and exchange order IDs.

```json
{"id":"quote-1","argv":["market","get-ticker","--symbol","BTC-USDT-SWAP"]}
```

For independent public reads only, send one JSON array of up to eight such objects on a single line. Use distinct IDs within the group. The existing venue limits still apply. Results arrive in input order, one line per request, before processing the next input line. Invalid framing, duplicate IDs, private operations or writes reject the whole group with a null ID. Individual argument or API errors appear under the affected ID. Keep dependent operations on separate lines.
