---
name: forecastex-api
description: Check IBKR Web API contract identification, access and order semantics for ForecastEx development.
---

# ForecastEx through IBKR

- Require an existing [IBKR SSO bearer](https://www.interactivebrokers.com/docs/web-api/authentication/oauth-2/authenticated-requests) with an authenticated [brokerage session](https://www.interactivebrokers.com/docs/web-api/authentication/sessions). Never obtain or renew a token, initialize a competing session, or switch accounts. Use intercepted data only.
- Check the [category tree](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/event-contracts/categorization) and [underlying contracts](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/event-contracts/markets-and-strikes). Restrict exchange data to FORECASTX. Do not trade the underlier, a product conid or a category ID.
- Bind [both outcome conids](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/event-contracts/contract-details) to the correct side, expiration and question. A strike can have a descriptive label. [Rules](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/event-contracts/contract-rules) and [trading hours](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/event-contracts/trading-schedule) describe timing. They cannot confirm final settlement.
- Observe [request limits](https://www.interactivebrokers.com/docs/web-api/v1/pacing-limitations) across clients sharing a session. Adapter pacing is local to one exchange instance.

- Verify [authentication](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/session/authentication-status) and the [selected account](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/accounts/receive-brokerage-accounts). Never change the session. Check [portfolio membership](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/portfolio/portfolio-accounts) before [USD cash](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/portfolio/portfolio-ledger) or [positions](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/portfolio/positions-by-conid). Do not expose other accounts or unrelated assets.
- Use an underlier search before the [snapshot](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/market-data/live-market-data-snapshot). Respect [data availability](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/market-data/market-data-availability) flags and keep last-price prefixes.

- An [order status](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/order-monitoring/order-status) lookup can return 503 for an uncached, closed order. The [live snapshot](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/order-monitoring/live-orders) has a 1,000 order cap and covers today. Never treat a missing record as proof of rejection. Preserve [execution reports](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/order-monitoring/trades) for the exact question and distinguish [netting](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/event-contracts/executions-and-netting) from a purchase.
