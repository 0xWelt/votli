# Developing Votli

Development never authorizes account access or live trading. Use a temporary HOME, synthetic credentials and intercepted requests. Keep shared offline inputs under [tests/fixtures](tests/fixtures/). Never import test cases into another suite. Never read personal configuration, use real keys or call private endpoints.

## Architecture

The [Exchange](src/votli/core/exchange.py) base owns a session and provides typed module bindings. Products bind only native operations. The [product registry](src/votli/registry.py) maps each venue and product to a concrete adapter. Use `PRODUCTS` for that mapping and `ALL_VENUES` for all registered names. Use one async context per exchange, created with `OKX()`, `Binance()` or `create_exchange(name)`. Each owns one aiohttp pool and composes three modules. Use the shared `Exchange.execute()` lifecycle. Keep local checks in `_validate_request`, product-specific dispatch in `_dispatch` and receipt enrichment in `_event`. Only the CLI serializes output.

Keep one directory per venue under [exchanges](src/votli/exchanges/). Register each adapter once by venue and product. A venue may combine order books, event contracts and other products. Put reusable rules under [products](src/votli/products/) and keep venue-specific wire formats, signing and endpoints together. Derive its command catalog and access level from bound request types. Derive each product catalog from the union of enabled operations across its venues. Never branch on a venue category. Use `Features` for custom operations. Cash and derivative order books extend `OrderFeatures` separately. Keep [core](src/votli/core/) independent of product implementations, installed venues and the CLI. Keep the visible fields, choices, extra requirements and serialized metadata with the capability model. Declare `public_reads` when public reads differ from the market module. Never classify a write as a read. Never fall back to another product for execution.

The default product is `usdt_perpetual`. Use `create_exchange(name, product="spot")` for cash. Pass `product="usdc_perpetual"` for the registered USDC contracts. Use `coin_perpetual` for inverse perpetuals. Keep USD face values separate from base settlement and require an explicit collateral asset for balance queries. [Dated contracts](src/votli/products/market/expiry.py) use `coin_futures` or `usdt_futures`. Require a matching active delivery date, collateral and native quantity unit. Preserve the exact series for later lookups. For [options](src/votli/products/derivatives/options.py), verify the underlying, expiry, strike, right, multiplier, premium currency and every applicable price band. Never infer the premium from the index, the strike or an implied volatility. Reconcile numeric order IDs independently of client-defined labels. Check the product-specific registry before using any operation. Keep product selectors, native symbols, quantities and settlement currencies in sync through preview and receipt lookup. [Derivatives](src/votli/products/derivatives/base.py) and cash orders share [book and fee queries](src/votli/products/market/base.py). For [prediction markets](src/votli/products/prediction.py), validate the native market, event, outcome and settlement separately. Preserve decimal identifiers as text. A closed book alone provides no evidence of resolution. [Spot](src/votli/products/spot/base.py) has separate operation bindings, [models](src/votli/products/spot/models.py) and one `spot.py` in each adapter. Keep official REST paths and private adapters separate by product. Tests must check both cash and perpetual routing in the same process. Every spot receipt lookup includes the product.

| Module | Responsibility |
| --- | --- |
| `market` | Instrument rules, tickers, candles, and applicable reference prices and funding rates |
| `account` | Permissions, fees, available size, margin, balances, positions and history |
| `trade` | Ordinary and algo orders, fills and their history |

[Typer](src/votli/cli/arguments.py) and Python bind the same [shared requests](src/votli/core/models.py) and [derivative models](src/votli/products/derivatives/models.py). For example, `exchange.trade.place_order(...)` maps to `vt trade place-order`. Use snake_case for Python and kebab-case for CLI operations and fields. Add each method in its module, test both interfaces and update the installed skill source. Keep the [JSON protocol](src/votli/cli/protocol.py) stable across venues. Write one final object to stdout and keep live preview events on stderr as well as in the final object. Preserve exchange codes separately from process exits. Use [order references](src/votli/products/receipts.py) for native acknowledgements and keep lookups executable as read-only commands. Keep contract size and price checks on derivative legs. A cancel preview must never submit.

Account access and live operations retain interactive terminal checks. Keep [capability discovery](src/votli/cli/capabilities.py) offline and derive it from the operation registry and adapter flags. Opt in to exact request types and features in each adapter. New operations default to unsupported. Test any venue exceptions. Capability flags describe adapter support only. Validate product and account restrictions before submitting. Share argument, precision and result conventions. Bind `network_scope` to the product's allowed HTTPS origins and local credential scope. Omit the account for routes without local credentials. Keep profile storage in [auth](src/votli/auth/profiles.py) independent of venue clients. Only explicitly interactive flows may prompt for missing values. Keep signing, native capabilities, request parameters and receipt handling inside each adapter. Use `Product` for a scoped identifier, `Pair` when base and quote are known, and [book](src/votli/products/market/book.py) for native bid and ask levels. Keep transport, response parsing and decimal rules in [core](src/votli/core/). Share market formats under [products](src/votli/products/market/). A venue may share code across its own products. Never import another venue, the concrete registry or the CLI from a venue adapter. Use native REST adapters and an aiohttp session per venue. A native write must keep preview, preflight and its single dispatch separate. Only verify external signatures for the reviewed payload and network. Exercise wallet-based protocols with ephemeral test identities and intercepted requests. Check official documentation for field semantics. Never replay a write. Install all venues by default. Keep OKX as the default venue. Test venue isolation, unsupported operations without requests and ambiguous receipts without retries.

Keep [README](README.md) installation-only and synchronize [Simplified Chinese](docs/README.zh-CN.md). Maintain all operational instructions in the [standalone skill](.agents/skills/votli/SKILL.md) and the venue references under `.agents/skills/`. Keep skill paths stable. Edit sources only. Use agent-dev-tricks, uv and update-skill where available.

## Checks

Use Python 3.14, uv.lock and Hatchling. Keep .python-version, pyproject.toml, Ruff and ty targets aligned. Prefer narrow types and read-only collections. Reserve casts for test doubles and explain diagnostic suppressions.

```sh
uv lock --check
uv run --extra dev --frozen pre-commit run --all-files
uv run --exact --extra dev --frozen pytest
uv build
```

Review the distribution patterns in [pyproject.toml](pyproject.toml) when changing files. Build only from reviewed clean sources. Verify skill metadata, examples and links. Follow [CI](.github/workflows/pytest.yml) to test wheel and editable installs outside the checkout with isolated HOME, UV_TOOL_DIR and UV_TOOL_BIN_DIR. Compare the installed skill to its source.

Use a single commit per PR and `type(scope): summary` for both titles. Request review. Before an authorized squash merge, fetch and rebase onto origin/main, verify the sole parent and check CI on that exact commit.

## Release

A stable `__version__` increase in [src/votli/__init__.py](src/votli/__init__.py) on `main` publishes Votli. Treat a version bump as a release decision. Leave the version alone for routine changes. Use one canonical `X.Y.Z` string. The [release workflow](.github/workflows/release.yml) compares the push endpoints without importing the package. Registry edits with the same version do nothing.

The read-only build checks the exact commit, tests both installations and builds from a Git archive. The isolated publish job uses PyPI Trusted Publishing for `0xWelt/votli`, `release.yml`, environment `pypi` restricted to the `main` branch. Keep credentials out of the repository. Once PyPI confirms both SHA-256 digests, the workflow creates `vX.Y.Z` and a GitHub Release with generated notes at the tested commit.

To recover a failed release, rerun the original run or dispatch **PyPI release** from `main` with the full SHA of the version bump on main. Matching files are reused. Stop on mismatched or yanked files, conflicting tags, drafts or prereleases. Never move a published tag or rebuild from a different commit to fill a gap.
