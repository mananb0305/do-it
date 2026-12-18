## Summary

<!-- What this changes and why -->

## How you tested it

<!-- Commands run and environment details (e.g., offline pytest, Hyprland, KDE Plasma Wayland, X11) -->

## Checklist

- [ ] `make test` passes offline (no network, no real input injection; uses fakes / `httpx.MockTransport` / synthetic frames)
- [ ] Dry-run stays the default; any input injection goes through `act/executor.py`, `safety/safeguard.py`, and the kill switch
- [ ] No vendor SDKs added (provider adapters use `httpx` directly) and no remote telemetry or analytics
- [ ] Any new dependency in `pyproject.toml` is pinned to an exact version with the reason explained
- [ ] No secrets, API keys, or personal data in code, tests, fixtures, or screenshots (gitleaks clean)
- [ ] Relevant documentation updated (`README.md`, `docs/`, `CHANGELOG.md`, etc. if applicable)

See [CONTRIBUTING.md](../CONTRIBUTING.md).
