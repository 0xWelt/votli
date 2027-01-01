# Orders

## Signed precheck

When `orderPrecheck` is present, `trade place-order --precheck` uses the local terminal and signed account access. Use it alone, without `--check` or `--submit`. Match the exact terms and units. Review any `notEvaluated` fields, especially market size adjustments.

| Kind | What to inspect |
| --- | --- |
| `margin_change` | Current requirements and signed deltas in USD |
| `margin_rates` | Pre/post initial and maintenance rates as fractions. Use `precheckMarginModes` for estimates and `orderMarginModes` for placement |
| `order_preview` | Requested size, estimated total, commissions and warnings |
| `test_order` | Signed request validation only. No matching, margin guarantee or receipt lookup |
| `edit_preview` | Use `trade amend-order --precheck` only with `amendPrecheck`. Check the existing order, fills and new total |

An estimate cannot confirm acceptance, fills or protection. For options, verify the premium currency, expiry, strike, right and any closing warning. A position-wide exit includes earlier fills. Never switch to submission on failure.

## Externally signed requests

Check the selected route’s `signature` field. For `external_l1`, pass the trading user’s `--address`, the exact `--symbol` and its numeric `--asset-id`. Use `--unit base` and a unique `--client-id` when placing an order. For batches, attach distinct client IDs to each row when the command accepts them. Keep the signed row order intact. Keep `--nonce` (signer timestamp in milliseconds) and any `--expires-after` unchanged between preview, check and submission. The signer must allocate a fresh nonce for each new action.

After explicit approval, the owner signs the exact mainnet `payload.action` with the same nonce, optional expiration and no vault. Preserve field order and decimal strings. The owner enters the resulting JSON signature (`r`, `s`, `v`) in the hidden terminal prompt. Never ask for keys, enter secrets in arguments or relay a signed payload. Stop if the signer or terms cannot be verified.

For EIP-712, verify the domain, signer, funding account and typed message. Preserve nonce units. Never reuse a signature across reads or writes. Keep the API identity separate from the wallet signature. Verify returned IDs before reconciliation.

For `cosmos_direct`, match the trading address, subaccount, CLOB pair, client ID, flags, network and expiration. Use block height for short-term actions and Unix seconds for stateful actions. Recheck the current chain head. Only the owner signs the exact displayed SignDoc with a trusted external signer after reviewing its sole message, sequence, account number and fee. The owner enters the compact signature as base64 at the terminal. An accepted CheckTx still requires reconciliation.

## Place an order

Use `trade place-order` for one order. Check command help for the order type, price bound and signing requirements. Some native immediate orders require a price, while others have no bound. Verify `limitOrder` or `marketOrder`, the exact side and native size. An entry without protection parameters is unprotected. State this in the preview. Never omit requested protection.

When `orderClientInput` is true, pass a fresh `--client-id` to name a single parent order, or omit it for automatic generation. Check the exact ID in the preview and receipt. Keep the product and full contract symbol with the ID, including expiry for dated orders. Check `clientIdNotice` when present. A repeated ID may return an older order. A lookup can outlive the venue’s uniqueness guarantee. Never resubmit an uncertain order based on a reused ID.

Check how the selected route combines `--time-in-force` and `--post-only`. Use only supported combinations. GTC stays open until filled or cancelled. IOC cancels any unfilled remainder. FOK requires a full fill or expires. A crossing post-only order can be cancelled or rejected.

For self-trade prevention check `orderStpModes` or `batchStpModes` and any `stpTimeInForce` restrictions. Confirm which side can expire, including existing resting orders. Use `--self-trade-prevention` for an explicit choice. Recheck the mode after amendments.

If `limitPriceMatches` is present, a single limit can use `--price-match` instead of `--price`. Confirm the side and depth. The exchange selects the price at acceptance. A checked book level is only a reference.

For `--time-in-force gtd`, pass `--good-till-date` as a whole-second Unix time in milliseconds when offered. Confirm the time and zone before signing. Reconcile the actual cancellation and any fills.

For a native iceberg, check `displayQuantityField` and the pair’s `displayAllowed` and `displayMaxParts`. Set `--display-quantity` in base units on a GTC limit. `--quantity` remains the total. Verify `displayPostOnly` and `displayAttached` separately. Do not replenish slices locally.

Offline example of discovering the arguments and previewing a cash order. Never submit the example.

```sh
vt --venue okx --product spot capabilities
vt --venue okx --product spot trade place-order --help
vt --venue okx --product spot trade place-order --symbol BTC-USDT --side sell --order-type limit --unit base --quantity 0.001 --price 100000 --post-only
```

## Execution strategies

For `trade place-iceberg-order`, provide a total base quantity and fixed limit price. Choose either `--sub-size` in the same unit or `--order-count` within `icebergMaxChildren`. Price is fixed across native children. Taker fees can apply. Reconcile by strategy ID.

For `trade place-twap-order`, confirm the total base quantity, order type, price for limits and duration in seconds. Check `twap.seconds`, `twap.types` and any `twap.intervals`. Specify the existing margin mode, position side and position mode for contracts. Review the open or close effect. Only one parent is submitted. Native child prices, fills and fees can vary. Confirm the state even after an accepted receipt.

If submission returns no ID and client lookup is unavailable, use `trade get-strategies` with `--symbol` and `--strategy-type`. Page through candidates with `--cursor`. Even a single candidate requires verification. Never resubmit on a missing receipt.

Use `trade get-strategy` with `--symbol SYMBOL --strategy-id ID` for an execution strategy. When `strategy.client` is true, use `--strategy-client-id` alone in place of the exchange ID. Keep these references separate from stop orders. For `strategy.children=order_ids`, use `--child-order-id` to verify a particular execution. For paged results, pass `nextCursor` back as `--cursor`, even after an empty filtered page. If a parent is archived, use `--history-page` where available. Check remaining quantity and fees in their native units. A stopped strategy can have fills. Missing child data leaves reconciliation open.

Use `trade cancel-strategy` with the exchange strategy ID after checking the parent, outstanding children and existing fills. Obtain a separate approval to stop it. The exchange may still fill an in-flight child. Check `after` and follow `lookup` before any further action.

## Batch entries

- `trade place-batch-orders` takes repeated `--order` rows. Check help for each native row layout and keep client IDs distinct. Use `PRICE QUANTITY` for ordinary limit rows unless the command specifies more fields. Confirm `batchAccount` eligibility and `batchTimeInForce`. Supply `--leverage` for all rows when `entryLeverageRequired` is true. If `batchStpRequired` is true, obtain an explicit policy for the entire batch. Check `batchLimit` and `batchProtection` before using `--order PRICE QUANTITY TP SL`. A null limit means the maximum is unknown. Use base units for spot limit batches. With spot attachments use `PRICE QUANTITY TP SL [TP_LIMIT SL_LIMIT]` and `-` for an unused leg. Respect `attachedLimitRequired` on each row. Verify each requested exit after the parent fills. Never split a batch to bypass a limit. Match every result by its client or exchange order ID, including after a partial response.
- `trade place-ladder` calculates equally spaced price levels locally and sends one native entry batch. Supply `--lot` for offline sizing. Verify the quantities and total across levels.

For external signing, each private snapshot and mutation can require its own signature. Keep the exact product, address and signer across the sequence. Reserve any explicit write nonce for the mutation.

Check the effect of every leg. Match each receipt independently. Never replay a partially accepted batch.

## Amend, cancel or exit

Each change needs explicit approval. Check open quantities and fills immediately beforehand.

| Command | Scope and checks |
| --- | --- |
| `trade amend-order` | Identify the limit order with `--order-id`. Use the new total including fills unless `amendQuantity` is `remaining`. In that case provide the new outstanding size. Check `partialAmend` for omitted fields, `amendUnfilledOnly` for prior fills and `amendReplacesOrder` for replacement. For spot size edits pass `--unit base`. Check `amendReductionOnly` and confirm any new total exceeds fills. Recheck after any concurrent fills. An edit can lose queue priority. A native replacement can cancel the original even when the new order fails. Obtain approval for replacement and check both `originalLookup` and `lookup`. |
| `trade amend-batch-orders` | Check queue priority and original fills. Supply distinct `--order ID PRICE TOTAL` rows for one symbol within `amendBatchLimit`. When `amendQuantity` is `remaining`, pass the new outstanding size and a fresh client ID per row as shown in help. Use `-` for one unchanged field only when partial edits are supported. |
| `trade cancel-order` | Use the exact approved ID and required scope. Follow command help for `--order-id`, `--client-id`, `--order-ids` or `--client-ids`. Keep a single reference type per batch. Respect `cancelLimit`. Strategy IDs are separate. |
| `trade cancel-all-orders` | Confirm one symbol and `--order-kind`. Spot `all` can include linked orders and exits. Check the before and after snapshots. Check `cancelAllKinds` and `cancelAllLimit`. Orders arriving during the request or protective stops may be affected. |
| `trade close-position` | Confirm a whole-position market exit, side, modes and `closePositionMethod`. Omit size, unit and protection. Never substitute a full exit for a partial one. |

For replacements with `amendRequiresNewClientId`, verify each `originalLookup` and `lookup` in `lookups`. Respect `amendTimeInForce`. Never place a fallback if an edit fails.

Verify each order, fills, remaining exposure and active protection. `scopeEmpty` and `positionFlat` describe observations only. Neither establishes what happened to a particular order.
