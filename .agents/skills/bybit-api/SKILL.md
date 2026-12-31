---
name: bybit-api
description: Use for Bybit V5 linear USDT perpetuals, unified-account reads, order references and fill history in Votli.
---

# Bybit V5

Follow the [Votli skill](../votli/SKILL.md). Select `--venue bybit`. Use linear USDT perpetual symbols such as BTCUSDT. Use a unified account and an HMAC key. Never request or print credentials. Check capabilities first. Distinguish current orders from conditional orders and recent results from history. Match orderId or orderLinkId exactly. A missing result does not prove an order failed.

[Authentication](https://bybit-exchange.github.io/docs/v5/guide) · [Instruments](https://bybit-exchange.github.io/docs/v5/market/instrument) · [Positions](https://bybit-exchange.github.io/docs/v5/position) · [Orders](https://bybit-exchange.github.io/docs/v5/order/open-order) · [Closed PnL](https://bybit-exchange.github.io/docs/v5/position/close-pnl)
