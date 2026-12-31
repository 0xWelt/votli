# Developing Votli

Development never authorizes account access or live trading. Use a temporary HOME, synthetic credentials and intercepted requests. Never read personal configuration, use real keys or call private endpoints.

## Architecture

[OKX](src/votli/cex/okx/adapter.py), [Binance](src/votli/cex/binance/adapter.py), [Bybit](src/votli/cex/bybit/adapter.py), [Bitget](src/votli/cex/bitget/adapter.py) and [Gate](src/votli/cex/gate/adapter.py) inherit [CEX](src/votli/cex/base.py). Use one async context per exchange, created with `OKX()`, `Binance()` or `create_exchange(name)`. Each owns one aiohttp pool and composes three modules.

The default product is `usdt_perpetual`. Use `create_exchange(name, product="spot")` for cash. Both products share the CEX session and operation descriptor. [Spot](src/votli/cex/spot/base.py) has a separate registry, [models](src/votli/cex/spot/models.py) and one `spot.py` in each adapter. Keep official REST paths and private adapters separate by product. Tests must check both cash and perpetual routing in the same process. Every spot receipt lookup includes the product.

| Module | Responsibility |
| --- | --- |
| `market` | Public instrument rules, tickers, candles, and applicable reference prices and funding rates |
| `account` | Permissions, balance, positions, bills and position history |
| `trade` | Ordinary and algo orders, fills and their history |

[Typer](src/votli/cli/arguments.py) and Python bind the same [Pydantic requests](src/votli/models.py). For example, `exchange.trade.place_order(...)` maps to `vt trade place-order`. Use snake_case for Python and kebab-case for CLI operations and fields. Add each method in its module, test both interfaces and update the installed skill source. Keep the [JSON protocol](src/votli/cli/protocol.py) stable across venues. Write one final object to stdout and keep live preview events on stderr as well as in the final object. Preserve exchange codes separately from process exits. Keep receipt lookups executable as read-only commands. A cancel preview must never submit.

Account access and live operations retain interactive terminal checks. Keep [capability discovery](src/votli/cli/capabilities.py) offline and derive it from the operation registry and adapter flags. Opt in to exact request types and features in each adapter. New operations default to unsupported. Test any venue exceptions. Capability flags describe adapter support only. Validate product and account restrictions before submitting. Share argument, precision and result conventions. Keep native capabilities, request parameters and receipt handling inside each adapter. Put shared checks in [common](src/votli/cex/common.py). Never import one adapter from the other. Use native REST adapters and an aiohttp session per venue. Check official documentation for field semantics. Never replay a write. Install all venues by default. Keep OKX as the default venue. Test venue isolation, unsupported operations without requests and ambiguous receipts without retries.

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

Only publish after explicit approval. Review the tagged commit on main and use a stable GitHub Release tagged `vX.Y.Z` matching the package version. Keep local files out of distributions by building from a Git archive. Never publish a working-tree build.

The [release workflow](.github/workflows/release.yml) skips private repositories and prereleases. Before the first public release, protect the pypi environment and configure a PyPI Trusted Publisher for 0xWelt/votli, release.yml and environment pypi. Only the isolated publish job gets OIDC permission. Never store a PyPI API token in this repository.
