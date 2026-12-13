# Changelog

## 0.4.11

- Render repeated rework requirements by exact references across implementation,
  blind review and reconciliation. Preserve distinct exclusions, blockers and
  verification obligations without changing provider limits or frozen originals.
  Existing delivery identities and completed receipts remain resumable.
- Supply validated approved clarifications to initial workers and the first
  manual rework child, retaining them through subsequent review and rework.
- Let explicit update commands retry failed background checks immediately; add
  `--force` for a fresh lookup while respecting active checks. Use a bounded
  ten-second network deadline and suppress identical notices for 24 hours.
- Return accurate post-update `previous_version`, `installed`, and
  `update_available` fields. Existing installation safeguards remain in force.
- Publish self-contained offline regressions in `tests/test_release_v0411.py`.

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
