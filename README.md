# Council of Nicks

*Many Nicks. One codebase. No single Nick gets the final word.*

Council of Nicks builds and reviews software with independent AI agents, automated verification, and a three-judge verdict.

Run every workflow—guided, unattended delivery, rework, and competing implementations—from Claude Code or Codex CLI. Choose your Claude subscription, your ChatGPT/Codex subscription, or both independently of the host.

## Meet the Nicks

| Nick | Job description |
|---|---|
| <img src="docs/images/architect-nick.png" alt="Architect Nick holding a wrench" width="160"> | **Architect Nick** — A mad genius who turns your wild ideas into plans the Shortys can actually build. Manic laughter included. |
| <img src="docs/images/good-nick.png" alt="Good Nick with a halo and an accepted stamp" width="160"> | **Good Nick** — A fair-minded mentor who wants you to succeed. Spots what works, explains what doesn’t, and keeps the fire extinguisher within reach. |
| <img src="docs/images/evil-nick.png" alt="Evil Nick grinning in a red-lined cape" width="160"> | **Evil Nick** — Hates everything, especially you and your changes. Fights every line of code and keeps your failing tests in a trophy cabinet. |
| <img src="docs/images/neutral-nick.png" alt="Neutral Nick looking unimpressed in a suit and tie" width="160"> | **Neutral Nick** — A gray suit with a spreadsheet for a soul. Hears everyone out, then votes for whichever option makes the most profit. |
| <img src="docs/images/shortys.png" alt="The Shortys, the Nicks’ workforce" width="320"> | **The Shortys** — Less genius, zero prestige, all the grunt work. They carry out the Nicks’ grand plans. Quantity has a quality of its own. |

## How it works

![Council of Nicks workflow: plan and debate, build, blind reviews, reconcile and fix, then the Nickquisition approves or rejects the result.](docs/images/council-of-nicks-flowchart.png)

1. **Plan.** Architect Nick splits a feature into bounded, testable stories. Evil Nick challenges the plan in a BET / CALL / FOLD debate.
2. **Build.** A worker implements each task in an isolated worktree. Scope checks and tests gate integration.
3. **Review.** Three independent blind reviews inspect the integrated change by default. Findings are reconciled and fixes verified.
4. **Judge.** Good Nick, Evil Nick, and Neutral Nick investigate, deliberate, and vote. All three valid ballots are required; two out of three decide. Confirmed new test regressions can still block approval.
5. **Rework.** Each verified task rejection and the final plan rejection independently get one bounded automatic correction. Repairs start from the exact rejected revision; Delta Nickquisition checks unresolved blockers and regressions introduced by the correction. A second rejection in the same scope requires user intervention.

The Python orchestrator manages execution, evidence, verification, and vote counting. No single agent can approve a change. Independent sessions may use the same model.

## Two ways to build

- **Default:** One implementation per task, independent blind reviews, reconciliation, and final judgment.
- **Competition:** Two independent implementations of one selected story, a third comparison, implementer challenges, and one verified selection before judgment.

## Install and configure

Requires Python 3.10+, Git, Linux bubblewrap, and the CLI(s) logged in to the subscriptions you use.

```sh
./install.sh
```

The installer provides skills for Claude Code and Codex CLI, backed by the same `nicks` CLI and engine.

Choose **one** subscription configuration:

```sh
nicks config set subscriptions claude-only  # Claude subscription
nicks config set subscriptions codex-only   # ChatGPT/Codex subscription
nicks config set subscriptions both         # Both subscriptions
```

You can also use `auto` to detect available subscription logins. For subscription-only operation, set Restricted mode **before initialization**:

```sh
nicks config set mode restricted
nicks init
nicks doctor
nicks config show
```

The default Hybrid mode also permits free/local routes. Use `nicks config set mode hybrid` to enable it.

## v0.3.3: bounded development context and admission recovery

Judicial routing checks the complete serialized request and reserves runner metadata
before choosing inline delivery. Requests that do not fit use the existing immutable
paged evidence protocol without raising execution limits or shortening originals.

Released INCOMPLETE Delta rounds with terminal malformed scope ballots have an explicit
user-authorized recovery command: `nicks nickquisition retry-ballots JOB --round SOURCE_ROUND
--reason "user authorization" --max-seconds 3600`, followed by `nickquisition run JOB`.
It preserves every original ballot and opens one new round for three fresh judgments,
with a separately recorded deadline and exact schema guidance. Repeating the command
does not renew the budget; substantive rejection, missing execution and integrity failure
remain ineligible.

Architect, automatic rework and implementation requests retain large original requirements,
verdicts and amendment history in immutable, SHA-256 indexed evidence. File-capable models get
read-only mounts inside their execution sandboxes. Tool-less workers receive every original
page through the orchestrator and can retrieve their archived private notes. Private holdout
files are not added to worker evidence. Small requests remain inline.

Admission measures the complete prompt and serialized runner metadata, including Unicode and
JSON escaping. The 600,000-byte/character limit reserves 60,000 for downstream framing. An
index or accumulated notes cannot silently replace or truncate the original obligations.

A local rejection before model dispatch is recorded as `admission-failed`, with no implementation
charge. Confirmed and uncertain dispatches remain charged; an executed worker that makes no
changes still consumes its attempt. Automatic correction reservations resume in place, keeping
their original limits and deadline.

Inspect historical 0.3.2 size-gate failures in the original journal without running models:

```sh
NICKS_HOME=/original/engine_state nicks dev recover-admission PLAN
```

The command reports `recoverable` only with positive local rejection evidence and a matching
oversized archived prompt, or a new durable admission record. Missing or contradictory evidence
leaves the attempt charged. After inspecting the report, add `--apply` to append the correction.
Original attempts, errors, timestamps and events remain intact. Repeating the operation is safe.
It restores only wrongly consumed implementation eligibility; it does not reset model retries,
deadlines or correction limits. To verify a backup first, point `NICKS_HOME` at a disposable SQLite
backup and pass `--evidence-root /copied/plan-directory`.

### Existing judicial recovery

Large review briefs and historical diffs are delivered as immutable, hash-checked evidence.
Every request includes instructions, indexes, metadata and private notes in its 600,000-byte
and 600,000-character budget. Pages shrink to the available space without changing original
page identities. If mandatory notes or metadata cannot fit, delivery stops explicitly.

Resume an interrupted judicial job in its original state, including a failure during Good
Nick's initial investigation before any round exists:

```sh
NICKS_HOME=/original/engine_state nicks nickquisition run JOB
```

Accepted receipts, archived attempts, reviewer identity and acknowledgment retry allowances
are retained. No replacement candidate or development rerun is needed. `nickquisition scale`
is only for eligible historical rounds that already exist. Automatic rework behavior is unchanged.

A malformed page acknowledgment (including a premature ballot instead of an acknowledgment)
uses the same single retry as an incorrect page or manifest identifier. On resume, an archived
malformed pending response can use that allowance if it is still unspent. The original response
and failure remain archived; only a fresh valid acknowledgment can accept the page. Restarting
does not replenish the allowance or repeat locked ballots. Evidence corruption and uncertain
interrupted inference still stop without retry. This recovery applies to both host skills.

Retries explicitly explain the acknowledgment format and defer final-answer instructions until
the completion phase. The correction is included in request budgeting; original evidence is
delivered in contiguous ranges when necessary. Saved final responses are verified and reused
after a crash. Uncertain final invocations stop without repeating a substantive decision.

If the automatic page retry is exhausted, explicit user authorization can grant one further
attempt for a named failed page in the current judicial round:

```sh
nicks nickquisition retry-page JOB --failed-step nickquisition/round-1/final-delivery/neutral/SCOPE/steps/000008 --reason "User authorized recovery of this failed page"
nicks nickquisition run JOB
```

Use the actual job-relative failed-step path. The command records authorization without running
inference. It rejects accepted steps, another job/round/member, corrupt output and locked ballots.
The normal delivery path revalidates the full evidence chain and consumes the grant before
inference. Repeating the same authorization never resets it; a further failure requires another
explicit user decision. The original automatic allowance and all prior outputs remain unchanged.
Failed explicit invocations remain spent even when the automatic retry was used on an earlier
page. Governing development/rework deadlines are still enforced by the existing caller; ordinary
standalone recovery keeps its existing per-invocation timeout rather than creating a new global
deadline contract.

Run the offline recovery regressions with `python3 -m unittest discover -s tests -v`.

After this release is published, upgrade the checkout used by the installer:

```sh
git fetch origin --tags
git switch --detach v0.3.3
./install.sh
nicks --version
```

Keep the original `NICKS_HOME` and evidence archives. Pip installations can reinstall from the
updated checkout with `python3 -m pip install --upgrade .`.

## Use it

In Claude Code, start with `/nicks dev "Describe the feature"`. In Codex CLI, use the installed `nicks` skill. The underlying CLI is the same:

```sh
nicks review master
nicks dev deliver --repo . --request "Describe the feature" --max-seconds 3600
```

Delivery launches one headless host session as Architect Nick: Claude Code (Opus or Sonnet) or Codex CLI. If only one subscription is authorized, that one hosts. With both, `NICKS_HOST=claude` or `NICKS_HOST=codex` chooses, and Codex is the default. The Claude Code skill sets `NICKS_HOST=claude`. A Claude host gets only file and shell tools inside the same jail and drives the same `nicks` commands.

Delivery returns an `engine_state` path and plan/job IDs. Use that state to inspect the result or explicitly authorize rework of a concluded rejection:

```sh
NICKS_HOME=/path/from/engine_state nicks dev status PLAN
NICKS_HOME=/path/from/engine_state nicks nickquisition verdict JOB --json
NICKS_HOME=/path/from/engine_state nicks dev rework PLAN --from REJECTED_JOB --max-seconds 3600
```

Each rework returns its own state and IDs. Use those for inspection and any separately authorized next cycle. A completed workflow can end in REJECT; completion is not approval.

For new development plans, `dev_auto_rework_limit` defaults to `1`. Set it to `0` in
configuration or use `nicks dev plan ... --auto-rework-limit 0`
(`dev deliver` accepts the same option). Each task and the final plan review have separate
allowances, retained across restarts.
`nickquisition run` and `convene` automatically correct a released, verified rejection of a
current task review or a completed plan, including plans with multiple tasks. Final corrections
use the native whole-plan child workflow and can address findings across original tasks.
Resume with the same `nickquisition run JOB` or `dev execute PLAN`.
The original verdict remains REJECTED; the result separately identifies the correction job
and, for whole-plan corrections, the integrated successor plan and engine state.
Three fresh blind reviews, reconciliation, verification and Delta judging are required.
Another rejection stops for user intervention. Incomplete judging uses existing recovery and
never creates another correction. Legacy reviews without frozen development provenance and
stale candidates require explicit intervention. Interrupted reconciliation retains its response
for manual recovery; its inference is not replayed. A native host interrupted before recording
an accepted plan also requires intervention; recovery never launches a replacement host.

For one ready story in an existing prepared plan, opt into competition:

```sh
nicks dev compete PLAN TASK --max-seconds 1800
```

Competition uses Codex Luna when Codex is authorized and Claude Haiku otherwise. Haiku proposals are tool-less and applied by Python. The comparison and challenges see the packet inline, with earlier turns replayed verbatim.

From inside Claude Code, run `deliver`, `rework`, and `compete` as background commands. They outlast the 10-minute foreground limit.

Resume interrupted Council reviews with `nicks resume JOB` in that job's state. See the [workflow guide](nicks/WORKFLOW.md) for planning, integration, judging, and stage-specific recovery.

## The rules

- **Blind reviews.** Reviewers don't see each other's findings before submitting.
- **Evidence over confidence.** Tests, diffs, raw outputs, dissent, and decisions are preserved.
- **No silent approvals.** Missing or invalid ballots leave judgment incomplete; failed checks stay visible.
- **Small, verifiable stories.** Every change has a bounded scope and acceptance criteria.
