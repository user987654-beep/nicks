# Changelog

## 0.4.16

- Record each Evil Nick call before dispatch: retry feedback, exact prompts, session identity and time
  budget. A resumed debate continues that call. It no longer rebuilds a different prompt in the same
  directory. A reply that completed before an interruption is reused and applied exactly once. Protocol
  attempts are counted from the debate log, so a restart does not reset them.
- Resend the exact tool-less request, including the role's transcript, when an interrupted call is resumed.
  Each attempt keeps its directory, so the journaled context calls are reused without new inference.
- Retry an interrupted tool-less context call at most once, with its original request. The interrupted
  attempt and its dispatch journal are kept, and the retry is journaled. A changed request is still
  refused. Time already spent is charged, so a resume does not renew the delivery budget. Writable and
  tool-using calls get no new replay.
- Allow rereading an original, notes or index page. Delivery stops with `context_no_progress` after three
  consecutive requests that bring no new page. An invalid page request no longer restarts the original-page
  delivery. Calls recorded with the v0.4.15 instruction wording keep their request identities.
- Headless Claude hosts run `dev debate start|turn|resume` as monitored background tasks. They wait for the
  completion notification and stop the task with TaskStop at the deadline. The host checks at launch that
  Bash, Monitor and TaskStop are available. Host usage is summed over all turns. The workflow and skills
  are updated.
- Time a debate spends waiting for `resume` is no longer charged to its time budget.
- To continue a debate interrupted under v0.4.15, upgrade and run `nicks dev debate <plan> resume`. It
  finds the interrupted retry from its saved request evidence and reuses its completed context calls.

## 0.4.15

- Register dynamically loaded test modules in `sys.modules` before executing
  their code, so unittest runs `setUpModule`, `tearDownModule` and module cleanups.
  Run each file's suite before restoring the previous registry entry, including
  when loading fails. Equal filenames in different directories stay isolated.
- Preserve existing test IDs, raw failure records and fixture-to-test attribution.
  Module teardown and cleanup failures block affected accepted contract tests;
  uncertain-only failures and explicit method skips retain their treatment.
- Attribute baseline fixture errors to real test IDs during admission and freeze,
  including methods blocked by setup. Keep file-specific raw fixture evidence so
  equal synthetic error IDs cannot overwrite or misattribute failures.
- Publish regressions comparing actual callback execution with ordinary unittest,
  including the real SQLite-backed integration gate and verification sandbox.
  Existing verification records are retained; rerun integration verification to
  exercise previously omitted module fixtures. v0.4.14 recovery and log-tail
  deduplication are unchanged.

## 0.4.14

- Associate unittest fixture errors with affected frozen accepted test IDs, so
  passing methods cannot hide class teardown or cleanup failures. Preserve raw
  results, uncertain-only behavior and explicit method skips.
- Freeze partial-task automatic rework logs from exact UTF-8 bytes after checking
  execution-time hashes, preserving LF, CRLF and bare CR output.
- Recover previously paused newline-normalized evidence only when the original
  log matches its recorded hashes and exactly explains the normalized copy.
  Retain frozen records, artifact identities, completed work and review receipts;
  modified or unavailable original logs remain integrity failures.
- Publish offline correction regressions. Complete evidence delivery, provider
  budgets and v0.4.13's lossless log-tail deduplication are unchanged.

## 0.4.13

- Compare frozen accepted test IDs with actual integration results. Import and
  class setup failures cannot silently erase accepted contract tests; uncertain
  tests remain nonblocking.
- Require verbatim quotes from original or binding approved requirements,
  preserving case, whitespace and punctuation, including planned-module imports.
- Deliver complete mandatory Claude competition packets without the per-file
  truncation cap. Oversized mandatory context is rejected before inference, with
  existing material and serialized request limits retained.
- Compare frozen competition packets and repair patches as exact UTF-8 bytes,
  allowing CRLF-preserving resume while still detecting actual modifications.
- Render exact duplicate verification-log tails as compact suffix references
  when this saves space. Full logs, stored records, hashes and historical
  rendering remain intact. Publish offline regressions for these paths.

## 0.4.12

- Deliver one shared Delta requirements context across investigations, challenge,
  deliberation and final ballots. New bindings avoid repeated request, verification
  and diff bodies; historical bindings and receipts retain their original bytes.
- Supply validated approved specifications to Plan Critic, Evil's planning debate
  and re-attacks, and adversarial test generation and mechanical correction.
- Accept contract-test quotes from binding approved requirements, including tests
  importing planned modules. Assumptions, suggestions and unsupported quotes do
  not become binding; pending intake cannot be treated as approved.
- Freeze approved requirements before competing proposals dispatch; preserve them
  through both isolated proposals, comparison, challenges, reconciliation, repair
  and ratification without repeating completed model calls.
- Publish offline regressions in `tests/test_release_v0412.py`. Provider limits,
  personalities, independent ballots and consensus rules are unchanged.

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
