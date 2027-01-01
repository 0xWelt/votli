---
name: opinion-api
description: Verify Opinion Open API and CLOB semantics when developing Votli prediction actions.
---

# Opinion

- [Open API](https://docs.opinion.trade/developer-guide/opinion-open-api/overview) market data is anonymous. Validate the native errno envelope and keep apikey off public requests.
- Separate [categorical market IDs](https://docs.opinion.trade/developer-guide/opinion-open-api/market) from binary child IDs. A listing can omit token or condition IDs. Verify both labels on the binary detail.
- Match the [token book](https://docs.opinion.trade/developer-guide/opinion-open-api/token) to the token and question ID. Book and trade times are milliseconds. History uses seconds.
- Check the [resolution phase](https://docs.opinion.trade/developer-guide/opinion-open-api/resolution) and final result token. A proposal can change during a dispute.
