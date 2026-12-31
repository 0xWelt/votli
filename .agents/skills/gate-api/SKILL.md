---
name: gate-api
description: Use for Gate API v4 USDT perpetual contract rules, dual-mode positions and order reconciliation.
---

# Gate futures

Follow the [Votli skill](../votli/SKILL.md). Inspect `vt --venue gate capabilities`. Use direct USDT perpetual contracts such as BTC_USDT. Gate returns decimal contracts when the decimal size header is set. Check each contract's size increment and multiplier separately. Never assume a quantity is in base currency. Verify futures access and position mode separately from API key write authority.

[Gate futures](https://www.gate.com/docs/developers/apiv4/en/futures/) · [Authentication](https://www.gate.com/docs/developers/apiv4/en/#authentication)
