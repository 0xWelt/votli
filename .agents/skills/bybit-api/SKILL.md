---
name: bybit-api
description: Use for Bybit V5 linear USDT perpetuals, unified-account reads, order references and fill history in Votli.
---

# Bybit V5

Follow the [Votli skill](../votli/SKILL.md). Select `--venue bybit`. Use linear USDT perpetual symbols such as BTCUSDT. Use a unified account and an HMAC key. Never request or print credentials. Check capabilities first. Distinguish current orders from conditional orders and recent results from history. Match orderId or orderLinkId exactly. A missing result does not prove an order failed.

[Authentication](https://bybit-exchange.github.io/docs/v5/guide) · [Instruments](https://bybit-exchange.github.io/docs/v5/market/instrument) · [Positions](https://bybit-exchange.github.io/docs/v5/position) · [Orders](https://bybit-exchange.github.io/docs/v5/order/open-order) · [Closed PnL](https://bybit-exchange.github.io/docs/v5/position/close-pnl)

Bybit accepts a single native create, amend, cancel or batch call per write. Market protection uses fixed trigger prices only. Position stops in Partial mode are attached to a position and can be resized by the venue. Editing one leg can break its pairing. Do not infer a fill or protection from acceptance. Check `trade get-open-algo-orders` and positions.

[Create](https://bybit-exchange.github.io/docs/v5/order/create-order) · [Batch](https://bybit-exchange.github.io/docs/v5/order/batch-place) · [Stops](https://bybit-exchange.github.io/docs/v5/position/trading-stop) · [Amend](https://bybit-exchange.github.io/docs/v5/order/amend-order)

Position index 0 selects one-way. Index 1 selects the long hedge position and 2 the short hedge position.
