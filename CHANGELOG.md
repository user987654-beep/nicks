# Changelog

## 0.4.10

- Add optional, cached stable-release notices to CLI and skill invocations, with
  silent offline failure, bounded background checks and concurrent/nested check
  suppression. `NICKS_NO_UPDATE_CHECK=1` opts out.
- Add `nicks update --check` and explicit `nicks update` for clean public Git
  installations. Resolve installation symlinks, verify the release identity and
  preserve local changes and the caller's project. JSON output stays parseable.
- Preserve the exact approved clarification specification and its SHA-256 through
  automatic task and whole-plan corrections, resumed work and subsequent reviews.
  Existing sealed jobs remain compatible; no additional model calls are needed.

See [update instructions](docs/UPDATES.md) for caching and installation limits.
