# Copilot instructions: aiostudiolive

aiostudiolive is an asyncio, stdlib-only Python client for PreSonus StudioLive Series III mixers (UCNet, TCP 53000). Home Assistant (`switch180/ha-presonus-studiolive`) depends on it, so keep the public API stable and the package free of runtime dependencies.

## Before you finish any change
- `ruff check .`, `ruff format --check .`, `mypy` (strict) and `pytest` must pass.
- Add or update tests against `aiostudiolive.testing.FakeMixer`. Tests never talk to real hardware; the `live` marker is opt-in only.
- Update `CHANGELOG.md` and the docs in `docs/` when behaviour changes.

## Invariants (flag any change that weakens these)
- **Never expose the console access code.** `permissions/access_code` must never be logged, put in an exception message or returned unredacted; `State.redacted()` is the only export path.
- **Parsers fail closed.** Every length or offset read from the network is bounds-checked. Decompression keeps `MAX_DECOMPRESSED` / `MAX_CHUNKED_TOTAL`. UBJSON nesting stays limited.
- **No network I/O except to the configured console** (and UDP discovery on 47809). No telemetry, no downloads.
- **Terminology:** "volume" is the fader level (`<ch>/volume`, 0..1). Preamp gain (`preampgain`, analog sources only) and send level (`<src>/auxN`) are separate things; keep the names distinct.
- **Workflows:** every action pinned to a full commit SHA with a version comment; `permissions: {}` at the top with least privilege per job; `persist-credentials: false` on checkout; never check out or run pull-request code in `workflow_run` / `pull_request_target` jobs. PyPI publishing happens only from `release.yml` in the `pypi` environment.
- **Versions come from git tags** (hatch-vcs). Don't hard-code a version, and don't commit to `main` from workflows.

## No protocol specs in this repository
Don't publish wire-format or API specifications in this repository: no protocol docs pages, frame or field tables, message-code lists, or reverse-engineering notes in docs, docstrings, the README or PR descriptions. Code may implement the protocol; documentation covers how to *use* the library.

## Porting from upstream
The TypeScript reference is featherbear/presonus-studiolive-api (MIT). Port behaviour and protocol knowledge, not code style, and credit the source commit in the PR description. Don't copy code from repositories without a license.
