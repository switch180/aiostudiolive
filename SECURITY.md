# Security policy

Report vulnerabilities privately through GitHub's **Report a vulnerability** button (Security tab). Please don't open a public issue.

## Scope and design
- The library talks only to the console you configure (TCP 53000) and listens for UDP discovery broadcasts on 47809. UCNet is unauthenticated and unencrypted on the LAN; keep consoles on a trusted network segment.
- Every packet parser bounds-checks lengths and fails closed. Decompressed state is capped at 64 MiB.
- The console's state includes its access code in plain text. The library never logs it, and `State.redacted()` masks it.
- Releases are built and published by GitHub Actions with PyPI trusted publishing (OIDC). No long-lived tokens are stored.

## Review log
- 2026-12: initial security review. See the release notes for v0.1.0.
