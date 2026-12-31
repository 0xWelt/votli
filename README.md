<h1 align="center">
  <img src="docs/logo.jpg" alt="" width="64" height="64" valign="middle" /> Votli
</h1>

<p align="center">
  <a href="https://github.com/0xWelt/votli/stargazers"><img src="https://img.shields.io/github/stars/0xWelt/votli?style=flat" alt="GitHub Stars" /></a>
  <a href="https://github.com/0xWelt/votli/actions/workflows/lint.yml"><img src="https://github.com/0xWelt/votli/actions/workflows/lint.yml/badge.svg?branch=main" alt="Lint" /></a>
  <a href="https://github.com/0xWelt/votli/actions/workflows/pytest.yml"><img src="https://github.com/0xWelt/votli/actions/workflows/pytest.yml/badge.svg?branch=main" alt="Pytest" /></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.14-3776ab" alt="Python 3.14" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-lightgrey" alt="License MIT" /></a>
</p>

<p align="center"><sub><a href="docs/README.zh-CN.md">简体中文</a></sub></p>

## Supported Exchanges

<p>
  <a href="https://www.okx.com/"><kbd><img src="https://www.google.com/s2/favicons?domain=www.okx.com&amp;sz=64" alt="" width="16" height="16" valign="middle" /> OKX</kbd></a> &nbsp;
  <a href="https://www.binance.com/"><kbd><img src="https://www.google.com/s2/favicons?domain=www.binance.com&amp;sz=64" alt="" width="16" height="16" valign="middle" /> Binance</kbd></a>
</p>

## Install

From the repository root, use [uv](https://docs.astral.sh/uv/getting-started/installation/) with Python 3.14.

```sh
uv tool install .
vt --version
vt skill install
```

For local development, use `uv tool install -e .`. Reload your agent to discover the skill in `~/.agents/skills/votli/` (macOS/Linux).

The installer links the entire `~/.agents/skills/votli` directory to the bundled skill. If the tool moves, run `vt skill install` again. Use `vt skill uninstall` to remove only the link.

---

[Contributing](CONTRIBUTING.md) · [Report a vulnerability](SECURITY.md) · [MIT](LICENSE) © 2026 0xWelt
