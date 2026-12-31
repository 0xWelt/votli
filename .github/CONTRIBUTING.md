# Contributing to Votli

Discuss one change and its acceptance criteria before coding. Use a clean branch and synthetic examples. Never include real account data, credentials, logs or exports.

See [the development guide](../AGENTS.md) for checks. Cover failure paths and document differences in native exchange behavior. Update the [agent skill](../.agents/skills/votli/SKILL.md) and applicable venue references when commands change.

Leave `__version__` unchanged unless the PR is intended to publish a release. Merging a higher stable version into `main` automatically publishes to PyPI and creates the corresponding GitHub Release.

Open a single-commit PR against main. Include the reason, affected venues, offline test results and known limitations. Report vulnerabilities [privately](SECURITY.md).
