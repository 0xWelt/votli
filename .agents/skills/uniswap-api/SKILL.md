---
name: uniswap-api
description: Check Trading API contracts and wallet boundaries for the Uniswap adapter.
---

Use the [official OpenAPI specification](https://trade-api.gateway.uniswap.org/v1/api.json), [integration guide](https://developers.uniswap.org/docs/trading/swapping-api/start-building/integration-guide) and [quote reference](https://developers.uniswap.org/docs/api-reference/aggregator_quote). Keep API-key headers local. Check chain and token identities on every leg. Pin one router version and Permit2 mode across related requests. Keep quote fields intact and avoid binary floating point for amounts and slippage.
