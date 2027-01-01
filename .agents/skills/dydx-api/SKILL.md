---
name: dydx-api
description: Check dYdX Chain Indexer and native node semantics while developing Votli.
---

Use the mainnet [Indexer HTTP API](https://docs.dydx.xyz/indexer-client/http) for queries. Verify fields against its [schema](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/services/comlink/public/swagger.json). Preserve the USD ticker, USDC margin asset, CLOB pair ID, atomic resolution, step quantums, price exponent and subticks. Check the [official market calculations](https://github.com/dydxprotocol/v4-clients/blob/main/v4-client-py-v2/dydx_v4_client/node/market.py). Reject nonrepresentable amounts without rounding.

[Historical funding](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/services/comlink/src/controllers/api/v4/historical-funding-controller.ts) is newest first with an inclusive `effectiveBeforeOrAt` cursor. Stop at the lower bound. Keep public rates separate from subaccount payments.

Use an explicit [subaccount](https://docs.dydx.xyz/concepts/trading/accounts). Check the production [subaccount ID](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/packages/postgres/src/stores/subaccount-table.ts) and [order ID](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/packages/postgres/src/stores/order-table.ts) derivations. The Indexer can lag the chain. Best-effort states are provisional.

The [funding payment route](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/services/comlink/src/controllers/api/v4/funding-payments-controller.ts) reads `createdOnOrAfter` and `showZeroPayments`. Zero payments are excluded by default. Keep the [signed amount](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/services/roundtable/src/scripts/update_funding_payments.sql) and signed position size. The perpetual ID and CLOB pair ID are separate identifiers.

For [fill pages](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/services/comlink/src/controllers/api/v4/fills-controller.ts), send the ticker with `marketType=PERPETUAL`. Pages start at one and follow event order. Check the returned offset, page size and total. Both creation ceilings are inclusive. Order expiry is unrelated.

The [position history controller](https://github.com/dydxprotocol/v4-chain/blob/main/indexer/services/comlink/src/controllers/api/v4/perpetual-positions-controller.ts) takes a subaccount, status and creation ceilings. Its limit applies across markets. Filter locally and preserve the count before filtering. Closing time and opening time describe separate events.

Keep [full-node REST](https://docs.dydx.xyz/interaction/endpoints) separate from the Indexer. Check the network returned by the latest block. The [transaction service](https://github.com/cosmos/cosmos-sdk/blob/main/proto/cosmos/tx/v1beta1/service.proto) distinguishes synchronous CheckTx from committed execution.

For [conditional orders](https://github.com/dydxprotocol/v4-chain/blob/main/proto/dydxprotocol/clob/order.proto), flag 32 and Unix expiry apply to both placement and cancellation. Explicitly set STOP_LOSS or TAKE_PROFIT and the trigger subticks. [Activation](https://github.com/dydxprotocol/v4-chain/blob/main/protocol/x/clob/keeper/untriggered_conditional_orders.go) can use oracle or bounded trade prices. [Chain validation](https://github.com/dydxprotocol/v4-chain/blob/main/protocol/x/clob/types/message_place_order.go) requires immediate execution for reductions. Check the original UUID across trigger states and fills.

Use [trading rules](https://docs.dydx.xyz/interaction/trading) for flags and lifetimes, the official [transaction builder](https://github.com/dydxprotocol/v4-clients/blob/main/v4-client-py-v2/dydx_v4_client/node/builder.py) for direct signing and [protocol messages](https://github.com/dydxprotocol/v4-chain/blob/main/proto/dydxprotocol/clob/tx.proto) for the wire format. Only accept a signature over one locally constructed order or cancellation. No arbitrary messages, transfers or delegated authenticators.
