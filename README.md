# Council of Nicks — Certified token-burner™

*We took the simplest part of software development — asking an AI to write code — and added bureaucracy, politics, three judges, and a frightening token bill.*

Council of Nicks builds and reviews software with independent AI agents, automated verification, and a three-judge verdict.

Version 0.4.16 makes interrupted design debates resumable without repeating completed work. A resumed Evil Nick call continues with its original request and retry feedback, and reuses completed context calls. An interrupted tool-less context call is retried once. Rereading a context page is allowed, within a limit. Headless Claude runs long debate commands as background tasks and waits for them to finish. Debates interrupted under v0.4.15 resume from their saved evidence.

Run every workflow—guided, unattended delivery, rework, and competing implementations—from Claude Code, Codex CLI or Google Antigravity. Choose any combination of your Claude, ChatGPT/Codex and Google Antigravity subscriptions independently of the host.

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

1. **Clarify and plan.** Initial requirements intake checks consequential ambiguities, saves user answers and confirms material interpretations. Clear requests proceed immediately. Architect Nick receives the accepted specification and original request, then splits the feature into bounded, testable stories. Evil Nick challenges the plan in a BET / CALL / FOLD debate.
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

The installer provides skills for Claude Code, Codex CLI and Google Antigravity (`agy`), backed by the same `nicks` CLI and engine.

Choose **one** subscription configuration:

```sh
nicks config set subscriptions claude-only  # Claude subscription
nicks config set subscriptions codex-only   # ChatGPT/Codex subscription
nicks config set subscriptions both         # Codex + Claude
nicks config set subscriptions antigravity-only  # Google Antigravity subscription
nicks config set subscriptions all          # All three
nicks config set subscriptions codex,antigravity  # Any explicit set
```

You can also use `auto` to detect available subscription logins. For subscription-only operation, set Restricted mode **before initialization**:

```sh
nicks config set mode restricted
nicks init
nicks doctor
nicks config show
```

The default Hybrid mode also permits free/local routes. Use `nicks config set mode hybrid` to enable it.

Codex's Astra models use up the Codex 5-hour usage limit much faster than Sol, so Nicks never uses them by
default. Codex roles start on the newest Sol model in Codex's own model catalog; model lists name families
(`sol`, `terra`, `astra`), so new model versions are picked up without configuration changes. If your plan has
headroom, opt in:

```sh
nicks config set high-usage-models on    # Astra becomes eligible and is preferred for Codex roles
nicks config set high-usage-models off   # the default
```

## Use it

Nicks checks for stable releases in the background without installing anything.
Use `nicks update --check` to check explicitly and `nicks update` to update a clean
public Git installation. Set `NICKS_NO_UPDATE_CHECK=1` to disable automatic checks.
Use `nicks update --check --force` for a fresh lookup; active checks and installation
safety checks still apply. Identical notices appear at most once per 24 hours.
See [update instructions](docs/UPDATES.md) for cache behavior, JSON output and
unsupported installations, and the [changelog](CHANGELOG.md) for release notes.

The release includes self-contained offline regressions. The v0.4.15 suite also
exercises the installed bubblewrap verification jail. Run them from the checkout:

```sh
NICKS_NO_UPDATE_CHECK=1 python3 -m unittest discover -s tests -p 'test_release_v041*.py' -v
```

In Claude Code, start with `/nicks dev "Describe the feature"`. In Codex CLI, use the installed `nicks` skill. The underlying CLI is the same:

```sh
nicks review master
nicks dev deliver --repo . --request "Describe the feature" --max-seconds 3600
```

Delivery launches one headless host session as Architect Nick: Claude Code (Opus or Sonnet), Codex CLI or Google Antigravity. If only one subscription is authorized, that one hosts. Otherwise `NICKS_HOST=claude|codex|antigravity` chooses, or the host is drawn at random. The Claude Code skill sets `NICKS_HOST=claude`. Claude and Antigravity hosts get only file and shell tools inside the same jail and drive the same `nicks` commands.

Before a new feature reaches Architect, [requirements intake](docs/REQUIREMENTS_INTAKE.md) checks its intended behavior against project context. Unattended callers can supply `--approved-spec spec.json` or explicitly opt out with `--skip-clarification`; unanswered questions never become invented defaults. Accepted intake is reused, and execution/rework/judicial resumes do not repeat it.

Delivery returns an `engine_state` path and plan/job IDs. Use that state to inspect the result or explicitly authorize rework of a concluded rejection:

```sh
NICKS_HOME=/path/from/engine_state nicks dev status PLAN
NICKS_HOME=/path/from/engine_state nicks nickquisition verdict JOB --json
NICKS_HOME=/path/from/engine_state nicks dev rework PLAN --from REJECTED_JOB --max-seconds 3600
```

Each rework returns its own state and IDs. Use those for inspection and any separately authorized next cycle. A completed workflow can end in REJECT; completion is not approval.

Amending an approved plan invalidates its current approval. After executing the new tasks,
review the current plan again; historical verdicts remain available for the revision they judged.
Status, reports and recovery distinguish that history from approval of the current work.

Evidence delivery preserves original bytes and uses verified references for duplicate content.
Small mandatory documents share pages, and each judge uses inline delivery when its reachable
providers can accept the complete request. Larger requests retain paged delivery and resumable
receipts; an interrupted review keeps its frozen delivery contract.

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
