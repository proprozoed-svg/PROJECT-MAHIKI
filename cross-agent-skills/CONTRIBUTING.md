# Contributing

Thanks for looking. These tools are small on purpose. Keep changes that small too.

## Setup
```
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e .
python -m unittest discover -s tests -v
```

## Rules
- Every behaviour change gets a test in `tests/`.
- No new runtime dependencies without a strong reason. The package has none today.
- Tests must pass on Ubuntu, macOS and Windows (CI runs all three).
- Destructive-command rules: add a regex and a test for a command that must be blocked and one that must stay allowed.
- Do not weaken a guard to make a test pass.

## Pull requests
- One change per PR. Say which complaint or user problem it answers.
- Update CHANGELOG.md under "Unreleased".
- Do not change the version number; maintainers do that at release time.

## Releases
See RELEASE.md. Only maintainers push tags.
