# Changelog

All notable changes to `fix-ledger`. The version in `pyproject.toml` and in `CITATION.cff` matches the newest entry.

## 0.1.1, 2026-12-26

The documentation is extended. The tool does not change.

- The README has sections for the reason, the features, the security notes and the citation.
- The repository has a changelog, a contributing guide, a security policy, a code of conduct, a citation file and templates for issues and pull requests.

## 0.1.0, 2026-12-26

The first version on PyPI.

- `fix-ledger add` records a fix with a guard, a shell command that exits 0 while the fix holds. It refuses a guard that fails.
- `fix-ledger check` reruns every guard and reports a row as holding, reopened or blind.
- An optional notify command runs when a row changes to reopened or blind.
