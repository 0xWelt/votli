---
name: coinbase-api
description: Check Coinbase Advanced Trade cash and CDE futures markets, CDP signing, cash quantities and order reconciliation when developing Votli.
---

# Coinbase Advanced Trade

Follow the [Votli workflow](../votli/SKILL.md). Use ephemeral synthetic keys and intercepted requests. Never access credentials or private APIs in development.

For [CDE deliveries](https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/guides/futures), verify `product_venue=FCM`, the `cde` venue, contract code, root unit, UTC expiry and trading session. Read the tick from `price_increment`. A series with [perpetual funding](https://help.coinbase.com/en/derivatives/perpetual-style-futures/settlement-and-other-mechanics) can have a placeholder date. Keep it out of delivery lookups. A public session or quote does not prove [brokerage eligibility](https://help.coinbase.com/en/derivatives/general/how-to-trade).

- Check the [REST specification](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/advanced-trade-spec.yaml) against the [API overview](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/introduction). Keep the market endpoints public. Inspect product status and the exact pair. Check the [maker-side convention](https://docs.cdp.coinbase.com/coinbase-app/introduction/changelog) for public trades.
- Use [CDP ECDSA signing](https://docs.cdp.coinbase.com/coinbase-app/authentication-authorization/api-key-authentication). Bind a fresh short-lived JWT to the method, host and path. Keep signed headers out of diagnostics. Read the three `key_permissions` flags with view access and omit portfolio identifiers.
- [Edit Order Preview](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/edit-order-preview) checks an existing resting limit by exchange ID. Send a price and a new total base size above the amount already filled. Check the separate `errors` array.
- [Preview Order](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/preview-orders) uses the native spot configuration without a client ID. Inspect `errs`, warning codes and commissions. Keep preview IDs out of fill reconciliation.
- Check [order configuration](https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/guides/orders). Native orders and one-ID cancellation acknowledgements require identity checks. The order-ID path requires an exchange ID. Search paginated cash history for an exact client ID when necessary.
- [List Fills](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/list-fills) filters by sequence timestamps. Follow opaque cursors and review trade times, reversals and each size denomination separately.

For [historical orders](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/list-orders), specify the Advanced Trade source and product. Page by cursor using a fixed half-open creation window. Pending changes do not establish a completed order.

[Edit Order](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/edit-order) requires both limit price and size. Check the resting order configuration first. Keep attached-order changes outside ordinary edits.

Match [cancellation lists](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/cancel-order) by order ID. Refuse mismatched products or missing rows. No published batch maximum is assumed.

[Attached brackets](https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/guides/orders) use trigger_bracket_gtc without child size. [Spot rules](https://help.coinbase.com/en/coinbase/trading-and-funding/advanced-trade/order-types) allow buy entries. A partial entry activates a corresponding exit, and a partial exit can disable the stop. Check the native child ID.

Use standalone [stop-limit or sell bracket orders](https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/guides/orders) in order_configuration. The stop direction is relative to the last trade. An independent order must specify base size.
