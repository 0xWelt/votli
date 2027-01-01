# Protection and triggers

Distinguish a new order's attachments, protection on an existing position and an independent conditional order. Confirm the trigger source, level and child execution separately. Never substitute another price source, execution type or pair of independent orders.

## Protect spot holdings

Use `trade place-algo-order` for an independent cash exit. Specify its actual buy or sell side, base quantity and trigger. A sell TP triggers above the last price, a sell SL below it. Buys reverse these directions. Check `exitOrderTypes` before selecting market execution or supplying `--tp-limit` or `--sl-limit`. Only combine both triggers if `oco` is true. For a buy, check `ocoBuyLimitRequired` before requesting market execution. Inspect existing orders and funded balances first. Follow the receipt lookup and verify the resulting order after a trigger.

If the intended side is in `bracketSides`, `--bracket LIMIT STOP` places a resting limit linked to a stop. If `bracketStopLimit` is true, supply a third price for the stop execution limit. Review the repricing rules and what happens on a partial fill. Do not combine it with explicit trigger legs.

Some cash exits use a separate ID. Check each operation separately. Supply `--algo-type` from `cashAlgoTypes` where required. Some groups are visible only through the member orders. Templates can become new orders as fills arrive. A list cancellation affects the whole group. Inspect every member, including pending exits, and obtain explicit approval for that scope. Use the strategy ID for cancellation and verify each affected order in `groupLookups`. Reconcile fills separately.

## Protect an entry

If `attachedFullPosition` is true, an attachment can exit the entire position, including earlier fills. Confirm that scope separately before using `--protect-full-position`. Check `attachedMarketOnly` and `attachedDefaultTrigger`. Never use this for a fixed-size exit.

- For fixed prices check `attachedProtection` and `attachedTriggerTypes`. Use `--tp` or `--sl` for trigger levels and `--tp-type` or `--sl-type` for their sources. When `sharedAttachedTrigger` is true, both legs use one source. Check `attachedLimitRequired` for mandatory execution prices.
- The child defaults to market execution. Check `attachedLimitProtection` before adding `--tp-limit` or `--sl-limit`. A triggered limit can remain unfilled.
- For spot, check `attachedProtection` for limit entries. Market entries also require the selected unit in `attachedMarketBuyUnits` or `attachedMarketSellUnits`. Check `attachedTimeInForce` for a limit entry. If `attachedLimitRequired` is true, each trigger needs an explicit execution limit. A buy exits by selling and a sell exits by buying. Confirm the actual fill, available assets and each active exit. A parent receipt alone cannot verify coverage. A group receipt may include inactive template IDs. Use the supplied lookup to locate the entry and verify the resulting live orders separately.
- Where `buyBracket` is true, `--bracket LIMIT STOP` attaches a resting sell limit with a stop that reprices it. Use a cash market buy or taker-eligible GTC limit buy. A limit fill can disable the stop. Never translate a market exit request into this order.
- For dynamic market attachments check `dynamicProtection`. `--tp-pct` and `--sl-pct` are positive percentages of the actual average fill (1 means 1%). For multiple increasing TP levels check `splitTakeProfit` and supply `--tp-quantities` totaling the order size. Omit tier quantities for a single TP.

Offline preview of a short entry with two take-profit levels and one stop. Never submit this example.

```sh
vt --venue okx --product usdt_perpetual trade place-order --symbol BTC-USDT-SWAP --side sell --position-side short --margin-mode cross --unit contract --quantity 3 --order-type market --tp-pct 2.25 8 --tp-quantities 1 2 --sl-pct 3 --trigger-type last
```

## Protect an existing position

- `trade place-algo-order` creates fixed-size TP or SL. Inspect `positionTriggerTypes`, `positionLimitProtection` and `pairedProtection`. If `positionLimitRequired` is true, every trigger needs a matching limit. Count a verified linked pair once and independent conditions separately against available size. Include other closing orders.
- `trade place-batch-algo-orders` submits independent closing conditions. Check `algoBatchLimit`. Repeat `--order tp TRIGGER QUANTITY [LIMIT]` or the corresponding `sl` row with a common `--trigger-type`. Siblings can stay live after one triggers.
- `trade amend-algo-order` changes an eligible strategy by `--algo-id`. Check `amendOco` separately. `trade cancel-algo-order` cancels the selected strategy. Obtain separate approval and verify remaining coverage after either change.
- `trade place-trailing-stop` tracks a fixed size or a whole position. Check `trailingScope` before choosing quantity and unit or `--full-position`. Select one supported `--callback-pct` (1 means 1%) or `--callback-distance` (price units). Check `trailingActivationRequired` before omitting `--activation-price` and verify the trigger basis. Use `--trigger-type native` only when the user accepts venue-controlled tracking. When `trailingPriceMatches` lists choices, confirm the required execution depth with `--price-match`.

## Independent price triggers

`trade place-trigger-order` submits a conditional entry or exit. Check `triggerOrderTypes`, `triggerPriceTypes` and, for exits, `triggerCloseModes`. Set `--trigger-type`, `--trigger-direction` and `--trigger-price` separately from the child order. For an entry, supply `--leverage` if `entryLeverageRequired` is true. When `triggerValidityHours` lists choices, confirm one and pass `--validity-hours`. Only a limit child takes `--price`. For `triggerMarketPriceRequired`, confirm the separate `--execution-price` on market triggers. It may be subject to venue slippage rules. When `triggerReduceOnly` is true, pass `--reduce-only` and verify a matching position. Confirm closing intent for a reduction. This trigger cannot attach protection.

When `triggerFullPosition` is available, use `--full-position` only for an approved market close of the entire matching exposure at trigger time. Omit quantity, unit and reduce-only. A price protection threshold can delay activation. If the receipt points to an ordinary order, follow that ID and compare its original and current order type.

For `conditionalOrderFlag`, use the reported flag for both placement and cancellation with a stateful expiry. Use `--trigger-type native` only with approval for the protocol trigger basis. For an IOC market child confirm its price bound. Check `reduceOnlyTimeInForce` before requesting a reduction. Verify the original order UUID before and after activation.

Check the reference before approval and again before submission. If `triggerDirection` is inferred, a crossing in transit can change the outcome. Verify the triggered child and its fills. Never submit the child yourself.

## Verify protection

Inspect the parent, actual fills, `protectionScope`, `protectionStatus`, active legs, binding, remaining quantities, trigger sources, execution prices and expiry. A partial fill may lack protection. Treat `protectionVerified` set to false or missing evidence as unconfirmed coverage.
