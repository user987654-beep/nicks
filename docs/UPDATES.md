# Updates

Nicks checks the stable version tags published at
[user987654-beep/nicks](https://github.com/user987654-beep/nicks) when invoked,
including commands run by the Claude Code, Codex and Antigravity skills.
Versions use semantic precedence: 0.4.10 is newer than 0.4.9. Prerelease tags
are ignored. Checking never installs anything or calls an AI provider.

Automatic checks run in a detached background process with a ten-second overall
network deadline. The first invocation starts the check; a later invocation can
show the cached result. Successful checks are shared across invocations for 24
hours in `$XDG_CACHE_HOME/nicks/updates.json` (normally `~/.cache/nicks`). A lock
and durable reservation prevent duplicate concurrent checks, and nested Nicks
processes inherit a suppression marker. Failures are silent and back off from
one hour to 24 hours for automatic checks. Explicit commands can retry failed
checks immediately. A starting background process holds a short reservation;
an active check always retains the lock until its bounded lookup finishes.

Notifications show installed and available versions plus `nicks update` on
stderr for interactive terminals and the three skills. Ordinary redirected
automation and `--json` commands receive no notification. Set
`NICKS_NO_UPDATE_CHECK=1` to disable automatic checks and notices entirely.
An identical installed/available version pair is announced at most once per
24 hours across sibling invocations and concurrent workflows. A different
available version can be announced immediately; suppressed JSON output does not
consume the notification.

```sh
nicks update --check          # explicit check, using the shared 24-hour cache
nicks update --check --json   # one JSON result; exit 1 if unavailable/pending
nicks update --check --force  # fresh lookup, bypassing a successful cached check
nicks update                 # explicitly install the latest known stable release
nicks update --force         # fresh lookup, then the same safe installation checks
```

Explicit commands still work with `NICKS_NO_UPDATE_CHECK=1`. They bypass failure
backoff, and `--force` also bypasses the successful 24-hour cache. Neither option
duplicates an active check or a background process's startup reservation. If a
checker dies during startup, explicit retry is possible when that short
reservation expires. `--force` never overrides installation safety checks.
Successful update JSON reports `previous_version`, the resulting `installed`
version and `update_available: false`; `--check` reports the current installation
without changing it. No credentials or repository contents are sent to GitHub;
the check requests public tag metadata only.

## Supported installation

The updater supports a clean clone of the public repository installed with
`./install.sh`. It resolves the imported package through symlinks to find that
installation, regardless of the directory where you run Nicks. Your current
project is never used as an update target. CLI and skill symlinks keep pointing
to the updated installation.

The installation must have the public origin, generated release manifest, and
HEAD at its installed release tag. Local tracked changes, unreleased commits,
divergent history and conflicting local release tags cause refusal. Git also
protects untracked and ignored files that would be overwritten; unrelated files
such as bytecode caches are retained. The updater does not stash, reset, clean,
run Git hooks or run the installation script. It fetches only the selected
stable tag from the fixed public HTTPS origin, verifies its recorded Git object
identity and release version, then fast-forwards the installation. No new Python
dependencies are needed. Git download commands have a 30-second timeout.

Save or commit installation edits yourself before retrying. Inspect an
interrupted update with `git -C /path/to/nicks status`; do not discard changes
just to make an update succeed. Private development checkouts, linked worktrees,
redirected Git worktrees, archives and package-manager installations are unsupported for automatic
installation. `nicks update --check` remains available for them. Use the original
package manager, or install a separate public clone in a new directory:

```sh
git clone https://github.com/user987654-beep/nicks.git ~/nicks &&
cd ~/nicks &&
./install.sh
```

The updater verifies the public tag identity over HTTPS; this is not a signed
release or package-signature verification system.
