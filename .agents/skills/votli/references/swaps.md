# On-chain swaps

Discover the `swap` product. Check command access first. A developer API key is separate from wallet signing. Never enter a seed phrase or a wallet private key.

1. Inspect `market get-supported-chains` for the chain and protocols. Use `market get-tokens` to check token addresses and decimals. A name or ticker alone cannot establish identity.
2. Request `market get-quote` with the exact chain, swapper, token addresses, raw integer amount and slippage in percent. For exact input the amount belongs to the input token. For exact output it belongs to the output token.
3. Verify the quote ID, route, recipient, fees and slippage bounds. Preserve the complete `quoteJson` value. Reject an unexpected route or signing requirement. Never imply the quote grants spending permission or executes anything.

4. Check `account check-approval` separately for the exact ERC-20 token, wallet, required input and chain. Report any reset, spender and unlimited amount to the owner. Never sign or grant an allowance.
5. For `trade create-swap`, repeat the same terms, supply `--quote-id`, the unmodified `--quote-json`, the verified router for the selected version and an explicit Unix deadline in seconds. Pass JSON as one argument without shell interpolation. The result is unsigned. Treat calldata as untrusted. Router envelope checks do not validate the meaning of enclosed instructions. Require independent review and simulation in a trusted wallet. Do not sign or broadcast.
6. For an existing transaction use `trade get-swap` with the original chain and transaction hash. Inspect `nativeStatus`. Pending or missing data cannot establish execution. Never regenerate a swap on that basis.


For a gasless order, use `trade get-order --chain-id CHAIN --order-id ORDER_ID` with the original order ID. Add `--swapper` when known. A missing or unverified result leaves the outcome unknown. Keep the native state distinct from on-chain settlement and verify the transaction separately.
