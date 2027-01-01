---
name: uniswap-api
description: Check Trading API contracts and wallet boundaries for the Uniswap adapter.
---

Use the [official OpenAPI specification](https://trade-api.gateway.uniswap.org/v1/api.json), [integration guide](https://developers.uniswap.org/docs/trading/swapping-api/start-building/integration-guide) and [quote reference](https://developers.uniswap.org/docs/api-reference/aggregator_quote). Keep API-key headers local. Check chain and token identities on every leg. Pin one router version and Permit2 mode across related requests. Keep quote fields intact and avoid binary floating point for amounts and slippage.

Use [gasless order status](https://developers.uniswap.org/docs/api-reference/get_order) with the original `orderId`. The `Limit` filter corresponds to `DutchLimit`. Check the response chain and any known swapper. Never print signatures or encoded orders. Only interpret settlement amounts on a filled order.

Use [check approval](https://developers.uniswap.org/docs/api-reference/check_approval), [create swap](https://developers.uniswap.org/docs/api-reference/create_swap_transaction) and [swap status](https://developers.uniswap.org/docs/api-reference/get_swaps) independently. Decode only the [ERC-20 approval](https://eips.ethereum.org/EIPS/eip-20) or [Universal Router execution envelope](https://github.com/Uniswap/universal-router/blob/main/contracts/interfaces/IUniversalRouter.sol) as applicable. EVM broadcast is unavailable through the [submit endpoint](https://developers.uniswap.org/docs/api-reference/submit).
