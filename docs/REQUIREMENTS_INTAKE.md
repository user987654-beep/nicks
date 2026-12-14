# Initial feature requirements intake

Intake runs before initial `dev plan` (including `--file`) and `dev deliver`. It checks product
intent against available project context, leaving implementation decisions to Architect Nick.
It uses the existing subscription policy, read-only snapshot and bounded request transport.
It adds no planner, review council or execution stages. Existing plans and judicial resumes
continue without intake. Rework uses its existing validated remediation contract.

Clear requests proceed without questions. Otherwise the host relays up to three consequential
questions per round, with optional recommendations labeled as suggestions. Blank input, EOF,
unattended execution and suggested defaults never count as user answers or approval. Later
questions must depend on previous answers; repeated question IDs/text are rejected and intake
stops after six assessment rounds instead of looping. Semantic assessment is performed by the
host/model; Python enforces the state, answer and confirmation boundaries.

## Interactive hosts and terminals

The host retains the exact original request, reviews context and operates intake for the user;
the user need not author JSON. A terminal `plan`/`deliver` can ask questions directly. For host
tools or a separate conversation, these commands return JSON and retain progress on disk:

```sh
nicks dev intake --repo . --request-file request.txt
nicks dev intake --repo . --request-file request.txt --answers-file answers.json
# Read the complete candidate at spec_file and obtain user confirmation first:
nicks dev intake --repo . --request-file request.txt --accept-spec SHA256
nicks dev plan --repo . --request-file request.txt --architect
```

`answers.json` maps question IDs to the user's actual answers, for example
`{"final":"Include final multi-task rejection, with one correction attempt."}`. Partial answers
are saved immediately. Intake returns exit 5 while questions or confirmation remain, 0 when
accepted. Planning refuses pending intake. Question suggestions are stored separately from
answers. `spec_file` identifies the candidate; `spec_id` is the SHA256 of its exact UTF-8 bytes.
Show material interpretations, acceptance examples, decisions and remaining assumptions before
confirming this identity. If the user rejects the interpretation, revise the candidate from
their feedback and obtain approval before importing it with `--approved-spec`.

An existing host may submit its context-grounded review using `--assessment-file review.json`
instead of calling another model. The required assessment shape is:

```json
{
  "spec": {
    "behavior": ["Return zero for average([])."],
    "scope": ["Empty input only."],
    "constraints": ["Preserve nonempty input behavior."],
    "acceptance_examples": ["average([]) == 0"],
    "exclusions": [], "decisions": [], "assumptions": [], "terminology": []
  },
  "context_checked": ["app.py: average divides by the input length."],
  "material_interpretations": [],
  "questions": []
}
```

Questions have `id`, `question`, `why`, optional `suggestion` (text or null), and `depends_on`
(prior answered IDs; empty for the first round). Every spec field is a list of strings; use an
empty list for unspecified details. Never invent criteria to fill a template. A host assessment
does not authorize its suggestions. Only a faithful extraction without questions, assumptions
or material interpretations proceeds automatically. Clarified specifications require confirmation.

## Unattended use and persistence

`--approved-spec spec.json` explicitly asserts prior user approval. The file contains the spec
fields above plus `original_request` matching the exact request, including whitespace. Its
bytes are retained unchanged. `--skip-clarification` records an explicit opt-out and carries
the original request forward without inventing decisions. Neither flag is an implicit default.
Previously accepted intake also works unattended. Without these, an automatic assessment can
accept a clear request, but pending questions/interpretations stop before Architect dispatch.

Intake lives under `$NICKS_HOME/intake/<identity>/`, keyed by repository, base commit and exact
request. CLI responses contain paths and pending questions; complete requests and histories stay
on disk to avoid overflowing the host's context. Rounds, answers, candidate identity and acceptance survive restart. Accepted specs
cannot be replaced for that identity. New intent is a new request. Plans archive `feature-spec.json`
and record its identity in their detail; Architect receives it alongside the original request.
Delivery passes the same bytes to the headless host and its plan registration. Large requests,
embedded attachments and histories use the existing lossless evidence bundles / tool-less relay;
keep attachment contents in the request or available repository context, without truncating them.

The low-level Python `dev.create_plan` remains a manifest registrar for trusted internal callers
and existing workflows; initial product entry points and host instructions enforce intake.

## Adapted principles

Studied Matt Pocock's [grill-me](https://github.com/mattpocock/skills/blob/main/skills/productivity/grill-me/SKILL.md),
[grill-with-docs](https://github.com/mattpocock/skills/blob/main/skills/engineering/grill-with-docs/SKILL.md),
[grilling](https://github.com/mattpocock/skills/blob/main/skills/productivity/grilling/SKILL.md) and
[to-spec](https://github.com/mattpocock/skills/blob/main/skills/engineering/to-spec/SKILL.md).
The adaptation keeps context-first investigation, dependency-aware questions, explicit decisions,
precise domain vocabulary and synthesis of agreed behavior. It deliberately omits exhaustive
interviews, mandatory PRDs/ADRs, issue-tracker publishing and implementation-design questioning.
No external workflow framework or skills are installed.

## Implementation and rework

The engine validates the approved specification before constructing worker or
review context. Clarification-only exclusions reach the initial Shorty, automatic
corrections, and the first manually authorized `dev rework` child and its reviews.
Subsequent rework inherits the same approved requirements without another intake
or model call. Invalid or missing originals stop dispatch.

Rendered context uses references for exact repeated text and records, including
repeated task instructions. Every distinct requirement, exclusion, blocker and
verification obligation remains present. The approved JSON document is decoded
only after checking its original SHA-256; original bytes, frozen contracts and
existing receipts are retained unchanged. New delivery renderings are versioned
so a pre-existing interrupted delivery keeps its original identity on resume.


## Planning and competing proposals

Plan Critic, Evil's planning debate (including fresh re-attacks), and the adversarial
test designer receive the validated approved specification. A mechanical correction
pass retains the same requirements. Pending intake is never promoted to approval.
Contract tests may cite exact quotes from the original request or approved behavior,
scope, constraints, acceptance examples, exclusions, decisions or terminology. This
also applies when a test imports a module the plan has not implemented yet.
Assumptions, suggestions and unsupported planner claims are not binding quote sources.

Competing development freezes the request and approved specification before either
proposal dispatches. Both isolated proposals and the bounded repair inherit those
exact bytes and digest. Comparison, challenges, reconciliation and ratification read
the same requirements in their stage packet, alongside the permitted story scope.
Changed requirements cannot silently alter an in-progress competition. Completed
results and historical packets are reused under their original bindings.

New Delta judicial bindings render requirements once in the shared context; final
ballot instructions reference that evidence instead of repeating it. Every distinct
obligation, blocker, result and original response remains available. Old instruction
bindings, manifests and delivery receipts are not rewritten during resume.

### Verbatim test evidence and complete competition context

A contract-test quote must be an exact substring of an original or binding
approved requirement. Case, spaces, tabs, line endings and punctuation are not
normalized. This also applies when a test imports a module the plan will create.
Missing accepted contract-test results block integration even when the runner
finishes after an import or class setup failure. A class teardown or cleanup
failure also blocks affected accepted tests whose methods passed. Original
results and fixture-to-test associations are retained; unrelated classes,
uncertain-only failures and explicit method skips remain nonblocking.

Generated test modules are registered under their existing module names before
execution, so unittest can find and run module setup, teardown and cleanups.
Each file's suite finishes before the previous module registry entry is restored;
equal filenames in different directories cannot replace each other's fixtures.
Module fixture errors retain their original result IDs and tracebacks and are
associated with the affected accepted or uncertain tests using file identity.
Admission also attributes fixture errors to real test IDs, including methods
prevented from running by setup, so those tests survive freezing. A failed module load
does not leave a partially initialized replacement in the module registry.
Historical verification records are not rewritten; repeat integration
verification to exercise module fixtures omitted by earlier versions.

Claude competition reviewers receive the complete mandatory `packet.md`, including
approved requirements, story acceptance and prior responses. It is never cut by
the optional file excerpt limit. Mandatory packets must fit the existing 240 KB
material budget and the complete serialized request budget; otherwise the call
is rejected before inference. Frozen packets retain exact UTF-8/CRLF bytes on
resume. New review jobs replace an already embedded log-tail suffix with a
byte-length/SHA256 reference only when smaller; persisted originals and historical
job renderings remain unchanged.

Partial-task automatic corrections preserve verification logs as exact UTF-8
bytes, including CRLF and bare CR output. To resume an affected older run, use
`nicks nickquisition run <parent-job>` as usual. Recovery checks the original log
against both recorded hashes and verifies that universal-newline conversion
exactly explains the frozen copy. The delivered view records this recovery while
the frozen copy, source log, artifact identity and completed work remain intact.
Missing or modified originals still block recovery. Existing deadlines and
attempt limits apply; recovery does not repeat completed verification or reviews.
