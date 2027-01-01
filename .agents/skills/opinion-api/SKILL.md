---
name: opinion-api
description: Verify Opinion Open API and CLOB semantics when developing Votli prediction actions.
---

# Opinion

- [Open API](https://docs.opinion.trade/developer-guide/opinion-open-api/overview) market data is anonymous. Validate the native errno envelope and keep apikey off public requests.
- Separate [categorical market IDs](https://docs.opinion.trade/developer-guide/opinion-open-api/market) from binary child IDs. A listing can omit token or condition IDs. Verify both labels on the binary detail.
- Match the [token book](https://docs.opinion.trade/developer-guide/opinion-open-api/token) to the token and question ID. Book and trade times are milliseconds. History uses seconds.
- Check the [resolution phase](https://docs.opinion.trade/developer-guide/opinion-open-api/resolution) and final result token. A proposal can change during a dispute.

- Use the [CLOB account routes](https://docs.opinion.trade/developer-guide/opinion-clob-typescript-sdk/api-references/methods) with a locally configured [API key](https://docs.opinion.trade/developer-guide/opinion-open-api/authentication). Balances use chain_id. Positions, trades and [orders](https://docs.opinion.trade/developer-guide/opinion-open-api/order) use chainId. Preserve the status of every trade. Do not issue keys or request wallet material.

- Follow the [native order model](https://docs.opinion.trade/developer-guide/opinion-clob-typescript-sdk/core-concepts/order) and [signed data](https://docs.opinion.trade/developer-guide/opinion-clob-typescript-sdk/builder-mode/build-order). Verify the [quote contract](https://docs.opinion.trade/developer-guide/opinion-open-api/quote-token) and trading Safe. The signed buy/sell codes 0/1 differ from the 1/2 receipt codes.
- Honor the [documented price range](https://docs.opinion.trade/developer-guide/opinion-clob-typescript-sdk/core-concepts/precision) for placement even when a live book quotes outside it. A signed fee field of zero does not waive [venue fees](https://docs.opinion.trade/trade-on-opinion.trade/fees). Reconcile ambiguous responses using market history. No SDK batch loops or approval grants.
