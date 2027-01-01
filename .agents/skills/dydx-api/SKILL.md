---
name: dydx-api
description: Check dYdX Chain Indexer and native node semantics while developing Votli.
---

Use the mainnet [Indexer HTTP API](https://docs.dydx.xyz/indexer-client/http) for queries. Verify fields against its [schema](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/services/comlink/public/swagger.json). Preserve the USD ticker, USDC margin asset, CLOB pair ID, atomic resolution, step quantums, price exponent and subticks. Check the [official market calculations](https://github.com/dydxprotocol/v4-clients/blob/main/v4-client-py-v2/dydx_v4_client/node/market.py). Reject nonrepresentable amounts without rounding.

Use an explicit [subaccount](https://docs.dydx.xyz/concepts/trading/accounts). Check the production [subaccount ID](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/packages/postgres/src/stores/subaccount-table.ts) and [order ID](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/packages/postgres/src/stores/order-table.ts) derivations. The Indexer can lag the chain. Best-effort states are provisional.

Keep [full-node REST](https://docs.dydx.xyz/interaction/endpoints) separate from the Indexer. Check the network returned by the latest block. The [transaction service](https://github.com/cosmos/cosmos-sdk/blob/main/proto/cosmos/tx/v1beta1/service.proto) distinguishes synchronous CheckTx from committed execution.
