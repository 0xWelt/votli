# On-chain swaps

Discover the `swap` product. Check command access first. A developer API key is separate from wallet signing. Never enter a seed phrase or a wallet private key.

1. Inspect `market get-supported-chains` for the chain and protocols. Use `market get-tokens` to check token addresses and decimals. A name or ticker alone cannot establish identity.
2. Request `market get-quote` with the exact chain, swapper, token addresses, raw integer amount and slippage in percent. For exact input the amount belongs to the input token. For exact output it belongs to the output token.
3. Verify the quote ID, route, recipient, fees and slippage bounds. Preserve the complete `quoteJson` value. Reject an unexpected route or signing requirement. Never imply the quote grants spending permission or executes anything.
