---
name: kalshi-api
description: Verify Kalshi event markets, native order book direction, fixed-point units and resolution when developing Votli.
---

# Kalshi Predictions

Use the [read and trading hosts](https://docs.kalshi.com/getting_started/api_environments) and the current [OpenAPI specification](https://docs.kalshi.com/openapi.yaml).

- Preserve distinct event and market tickers. Check [market lifecycle](https://docs.kalshi.com/getting_started/market_lifecycle) and [historical data](https://docs.kalshi.com/getting_started/historical_data). A disputed result can still change.
- [Exchange hours](https://docs.kalshi.com/api-reference/exchange/get-exchange-schedule) use Eastern wall time for weekday sessions. Preserve midnight pairs, multiple sessions and the UTC offsets on effective dates and maintenance windows. Check market status and deadlines separately.
- For [live candles](https://docs.kalshi.com/api-reference/market/get-market-candlesticks), resolve the event and parent series. [Archived candles](https://docs.kalshi.com/api-reference/historical/get-historical-market-candlesticks) use a different route and dollar field names. Use the market settlement cutoff to select the source. Both bounds include the period end. Omit synthetic pre-window candles.
- Expose [both bid ladders](https://docs.kalshi.com/getting_started/orderbook_responses) separately. Follow [order direction](https://docs.kalshi.com/getting_started/order_direction) and [fixed-point units](https://docs.kalshi.com/getting_started/fixed_point_migration). Never infer a NO bid from a YES bid.
- [API keys](https://docs.kalshi.com/getting_started/api_keys) use Ed25519 or RSA-PSS. Sign the millisecond timestamp, uppercase method and full path. Exclude query and body. Scope direct-member queries to one subaccount. Preserve [exchange shard](https://docs.kalshi.com/getting_started/exchange_sharding) identity.
- [Queue counts](https://docs.kalshi.com/api-reference/orders/get-order-queue-position) can outlive an order. Verify the resting state and subaccount. [Filtered lists](https://docs.kalshi.com/api-reference/orders/get-queue-positions-for-orders) require a market list or one event. The event filter does not prove that trading is still open.
- [Batch create V2](https://docs.kalshi.com/api-reference/orders/batch-create-orders-v2) processes each YES bid or ask in request order. Verify every client reference, fill and remaining quantity. A 201 can include individual errors. Reconcile duplicate and pending IDs before taking further action.
- [V2 decrease](https://docs.kalshi.com/api-reference/orders/decrease-order-v2) applies to the resting quantity. Sign the original order path with its shard and subaccount. Use only one of `reduce_by` and `reduce_to`. Compare `remaining_count` and concurrent fills.
- [V2 batch cancellation](https://docs.kalshi.com/api-reference/orders/batch-cancel-orders-v2) takes a list of IDs and scopes. Verify the [tier maximum and per-item errors](https://docs.kalshi.com/getting_started/order_errors#batch-requests) separately from [token cost](https://docs.kalshi.com/getting_started/rate_limits). Timeouts and unavailable results are ambiguous. Recheck remaining size after concurrent fills.
- [Native V2 orders](https://docs.kalshi.com/api-reference/orders/create-order-v2) use a single YES price for bids and asks. [Amend](https://docs.kalshi.com/api-reference/orders/amend-order-v2) specifies total count including prior fills. Route [cancels](https://docs.kalshi.com/api-reference/orders/cancel-order-v2) to the original shard. Preserve [uncertain receipts](https://docs.kalshi.com/getting_started/order_errors) for lookup.
