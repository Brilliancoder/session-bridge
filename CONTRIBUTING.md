# Contributing to `session-bridge`

Thanks for helping make `session-bridge` better!

## Development Setup

Clone the repository and install in editable mode with test dependencies:

```bash
git clone https://github.com/jordanrburger/session-bridge.git
cd session-bridge
pip install -e ".[dev]"
```

Run the test suite and privacy scanner before submitting a PR:

```bash
pytest -v
python scripts/privacy_scan.py
```

## Project Rules

1. **Zero third-party runtime dependencies:** Everything under `src/session_bridge/` must use only the Python 3.9+ standard library (`from __future__ import annotations`).
2. **Tests live in `tests/`:** Add or update unit tests under `tests/` so CI runs them automatically across Linux and macOS (Python 3.9–3.13).
3. **One issue per PR:** Keep changes focused on a single issue and avoid bundling unrelated refactors.
4. **No secrets or machine paths:** Never commit real email addresses, tokens, or personal home directory paths. `scripts/privacy_scan.py` checks this in CI.

## Claiming an Issue & Opening a PR

1. Comment on the issue you'd like to work on so others know it's claimed.
2. Reference the issue in your PR description (e.g., `Fixes #12`).
3. Please keep **"Allow edits by maintainers"** checked on your pull request so maintainers can push minor formatting or test-location fixups directly instead of bouncing your PR back for small nits.
