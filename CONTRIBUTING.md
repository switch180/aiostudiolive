# Contributing

## Checks

`ruff check .`, `ruff format --check .`, `mypy` (strict) and `pytest` must pass. Tests run against `aiostudiolive.testing.FakeMixer`; the `live` marker is opt-in only.

## Prereleases for integration testing

Work on a feature branch (with a draft PR) or on `dev`; CI runs on pushes to `dev` and on every PR.

To test a library change in Home Assistant before a stable release:

1. Tag a prerelease above the current stable version, e.g. `v0.3.0a1`, `v0.3.0a2`, and push the tag. The release workflow publishes it to PyPI (as a prerelease) and creates a GitHub prerelease. The public docs are not updated for prereleases.
2. In [ha-presonus-studiolive](https://github.com/switch180/ha-presonus-studiolive), pin exactly that version (`aiostudiolive==0.3.0a1`) on its `dev` branch and tag an integration prerelease. See that repository's CONTRIBUTING.md.
3. Before the integration's change is merged to its `main`, merge the library change here, tag a stable release, and pin that instead. A prerelease pin never reaches the integration's `main`.

Versions come from git tags (hatch-vcs); don't hard-code one.
