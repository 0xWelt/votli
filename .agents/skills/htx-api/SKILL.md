---
name: htx-api
description: Check HTX spot, USDT-M V5 futures, market data and Signature V2 fields when developing Votli.
---

# HTX REST

Read V1 top traders on [linear markets](https://huobiapi.github.io/docs/usdt_swap/v1/en/#general-query-top-trader-sentiment-index-function-account), [inverse swaps](https://huobiapi.github.io/docs/coin_margined_swap/v1/en/#query-top-trader-sentiment-index-function-account) or [inverse delivery](https://huobiapi.github.io/docs/dm/v1/en/#query-top-trader-sentiment-index-function-account). Delivery shares span expiries. Preserve the locked-account share separately from net long and net short.

[Contract K-lines](https://huobiapi.github.io/docs/usdt_swap/v1/en/) use second bounds and a two-year page span. Daily, weekly and monthly samples start at midnight UTC+8. The spot endpoint returned recent data even with these bounds. The V5 funding history endpoint accepts milliseconds but truncates start times to seconds. Round the lower bound up to avoid repeating the previous settlement.

Preserve Han characters in the native USDT swap code. Match both the base symbol and the complete contract_code, including the hyphen.

Use the [Votli workflow](../votli/SKILL.md). Intercept private traffic and test with synthetic values. For the HMAC variant of [Signature V2](https://www.htx.com/en-us/opend/newApiPages/?id=5582), sort the query keys, use the actual hostname and UTC timestamp, and keep POST business fields in the body. Never expose a signed URL.

- Read [spot order and account parameters](https://huobiapi.github.io/docs/spot/v1/en/#trading). Resolve a single working spot account. Use lower-case native symbols on the wire.
- Use [contract specifications](https://www.htx.com/en-us/opend/newApiPages/?id=8cb802c2-77b5-11ed-9966-0242ac110003) and [mark candles](https://www.htx.com/en-us/opend/newApiPages/?id=8cb80ba5-77b5-11ed-9966-0242ac110003) on the public feed. Keep contracts and base amounts separate. Use V5 for [open interest](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b97fb53f2) and [funding](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b97d0c0bf).
- [Key permissions](https://www.htx.com/en-us/opend/newApiPages/?id=7ec52c92-7773-11ed-9966-0242ac110003) require a parent key. Match the active key alone and return flags only. Confirm eligibility separately. [Linear fees](https://www.htx.com/en-us/opend/newApiPages/?id=8cb831de-77b5-11ed-9966-0242ac110003) distinguish open, close, maker, taker and delivery. Match the full contract code and business type.
- Query [user order limits](https://www.htx.com/zh-cn/opend/newApiPages/?id=8cb76025-77b5-11ed-9966-0242ac110003) by native price type. Check open and close ceilings separately from available size.
- [Position mode changes](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-1959443cae3) span the product. HTX USDT-M uses `single_side` and `dual_side`. Verify the new mode separately.
- [V5 leverage](https://www.htx.com/zh-cn/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-1957f4a3b67) is shared under cross margin. Specify one side in isolated hedge mode. [Margin changes](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b93271fc2) need a matching isolated position and a fresh check of its USDT margin and volume.
- Use V5 for [mode](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-1959442c16b), [positions](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19594266bd8), [orders](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19588768fe7) and [cancellation](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-1958947efe6). Keep client IDs as positive signed 64-bit decimal strings. Verify [order identity](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-196a8401f83) and [conditional orders](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b9754d736) independently.

A standalone [strategy order](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b933812c9) uses `mark` for mark price. The [ordinary order](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19588768fe7) uses `market` for attached stops. Match the strategy client ID and one native ID before reporting acceptance.

A standalone trigger uses the last traded price and a limit child. Verify the trigger direction before sending. HTX infers the direction on acceptance. The strategy endpoint does not document reduce-only on one-way triggers.

For [trailing stops](https://www.htx.com/zh-cn/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b72756dd7), `callback_rate` is a fraction. Use `active_price` as in the native example. Specify a matching depth, and distinguish the local last-price reference from the venue-controlled tracking basis.

The [V5 contract cancellation](https://www.htx.com/zh-cn/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-1957df6feb3) excludes strategy orders and covers both directions. Always include the full contract code. For a [full exit](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-1958953a715), verify margin mode and position side before and after.

The [V5 batch route](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-1958935dae1) takes one array. Match each `client_order_id` and result code. The example length does not establish a maximum. Check attached triggers separately.

A [V5 strategy lookup](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b96340830) needs its family and a unique native or client ID. Verify the contract, side and state before [cancellation](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b935d4997). The ID of a generated ordinary order is a separate reference.

Use [V5 financial records](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b930b8bee) for contract bills. Keep the signed amount, currency and native type. Check the type before combining realized results, settlements, fees or funding.

For [V5 executions](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-195898804f0), freeze a [48-hour window](https://www.htx.com/zh-cn/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-1957e2a0e6a). Split full pages by time and reject incomplete or inconsistent results. Keep query IDs separate from trade and order IDs.

The [coin swap order API](https://www.htx.com/en-us/opend/newApiPages/?id=5d519ef5-77b6-11ed-9966-0242ac110003) uses contract accounts. Preserve the current leverage and the explicit limit and trigger prices. Query [matching fills](https://www.htx.com/en-us/opend/newApiPages/?id=5d51abec-77b6-11ed-9966-0242ac110003) in the v3 envelope and verify the exact contract.

Use [V5](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19588768fe7) with a dated contract for cross USDT futures. For [coin delivery](https://www.htx.com/en-us/opend/newApiPages/?id=28c30d8e-77ae-11ed-9966-0242ac110003) pass the exact contract code. The [account](https://www.htx.com/en-us/opend/newApiPages/?id=28c3070c-77ae-11ed-9966-0242ac110003) spans several expiries, so filter positions and order records by the full contract code.

Page [cash matches](https://huobiapi.github.io/docs/spot/v1/en/#get-the-trade-history) over at most 48 hours with the internal record ID. Exclude non-spot sources after pagination.

[Search historical orders](https://huobiapi.github.io/docs/spot/v1/en/#search-historical-orders) in windows up to 48 hours. Match the working cash account before reporting a terminal order. Canceled API orders have only two hours of retention.

[Account history](https://huobiapi.github.io/docs/spot/v1/en/#get-account-history) covers one hour per request. Pass next-id as from-id within that hour and pace each page. Keep account identifiers private.

Use [one batch](https://huobiapi.github.io/docs/spot/v1/en/#place-a-batch-of-orders) with the working spot account, unique client IDs and explicit spot source. Check success and failure arrays on ID-based cancellation.

For [open-order cancellation](https://huobiapi.github.io/docs/spot/v1/en/#cancel-open-orders), send the exact symbol and working spot account. A positive next-id indicates more targets. Never issue another cancellation automatically.

A [spot stop-limit](https://huobiapi.github.io/docs/spot/v1/en/#place-a-new-order) uses the regular account-scoped order endpoint. Send stop-price, execution price and gte/lte operator separately. Track through the normal order ID or client ID.

[Classic coin swaps](https://huobiapi.github.io/docs/coin_margined_swap/v1/en/) use the V3 exact endpoints. Keep the minimum query ID separate from the unique fill ID. A match ID can repeat. The seven-day window is subject to two-hour retention for canceled API limit orders.

For Classic inverse strategies use the default TP/SL family, `--trigger` or `--trailing`. Detail checks pending orders then up to 90 days of terminal records. History covers terminal strategies created in seven days. Use the family and native strategy ID together. Reconcile linked ordinary orders separately.

Coin swap batches carry up to ten plain limit orders, with individual client references and one-based receipt indexes. Cancel up to ten ordinary IDs or select one contract-wide scope (ordinary, trigger or TP/SL). Recheck active orders after a cancellation.

For inverse swaps, specify native margin and whole contracts. Classic accepts a single limit TP or SL, a last-price trigger with a limit child, or an activated trailing close with explicit optimal depth and a percent callback. A missing receipt requires inspecting the matching pending family and terminal history. Never infer a client strategy ID. [HTX request definitions](https://github.com/HuobiRDCenter/huobi_java_contract/tree/main/src/main/java/com/huobi/api/request/coin_swap/trade).

Query [terminal orders](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19589bc57bc) by margin mode and [strategy history](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-19b979b0aa2) by native family. Both share a frozen 48-hour window with fills and bills. Keep delivery codes intact and require cross margin for dated USDT contracts.

V5 dated USDT contracts use the full delivery symbol and cross margin. [Bulk cancellation](https://www.htx.com/en-us/opend/newApiPages/?id=8cb89359-77b5-11ed-9966-195894d0de8) accepts up to ten ordinary IDs. Check each active order and match cancellation results by ID, including on swaps.

[Inverse delivery](https://huobiapi.github.io/docs/dm/v1/en/) uses V3 order and execution lists with distinct native filter names. Attribute only ledger rows explicitly tagged with the requested delivery code. Check strategy families separately on V1 and keep both the asset and maturity.

Never cancel delivery orders by asset alone. The ordinary pending list covers all expiries. Verify every page and submit only the requested date code. For a cancellation by ID confirm the same order and contract before using the family route.
