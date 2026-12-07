# Security policy

Report vulnerabilities privately through GitHub's **Report a vulnerability** button (Security tab). Please don't open a public issue.

## Scope and design
- The library talks only to the console you configure (TCP 53000) and listens for UDP discovery broadcasts on 47809. UCNet is unauthenticated and unencrypted on the LAN; keep consoles on a trusted network segment.
- Every packet parser bounds-checks lengths and fails closed. Decompressed state is capped at 64 MiB.
- The console's state includes its access code in plain text. The library never logs it, and `State.redacted()` masks it.
- Releases are built and published by GitHub Actions with PyPI trusted publishing (OIDC). No long-lived tokens are stored.

## Review log
- 2026-12-07: multi-agent security review (parsers, secrets, workflows, integration, card) with adversarial verification. 11 findings confirmed and fixed in v0.1.0: bounded decompression and decoding, validated chunk reassembly, resilient read loop, no reconnect leak on failed connect, type-checked console values, prompt-injection-safe upstream watcher, same-repo-only Copilot handoff, isolated release builds.
