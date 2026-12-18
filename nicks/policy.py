"""Host metadata and durable provider authorization, independent of agent roles."""
import random
import re
from dataclasses import asdict
from copy import deepcopy

# Subscription providers: CLI kind (policy, Council routes) <-> provider id (billing, judicial records).
KINDS = ("codex", "claude", "antigravity")
LEGACY_KINDS = ("codex", "claude")       # everything a policy saved before Antigravity existed could authorize
PROVIDER_OF = {"codex": "openai", "claude": "anthropic", "antigravity": "google"}
KIND_OF = {v: k for k, v in PROVIDER_OF.items()}
PROVIDER_NAMES = {"openai": "Codex", "anthropic": "Claude", "google": "Antigravity"}
# Named profiles. "both" keeps its original meaning (Codex + Claude), so saved jobs never gain a provider; an explicit
# set such as "codex,antigravity" is also accepted (see profile_kinds).
PROFILES = {"auto", "claude-only", "codex-only", "antigravity-only", "both", "all"}
DEFAULT_COMPOSITION = ["luna", "haiku", "free", "free", "free"]   # `nicks review` (and explicit configurations)
DEFAULT_DEV_WORKERS = ["luna", "free"]   # stored default; in development it means the subscription defaults below
# Potato-tier subscription Shortys, one per provider: the default development workflow uses only these, never free.
DEV_ROLES = ("luna", "haiku", "hydrogen")
POTATO_ROLES = DEV_ROLES                 # also the anchors of the default `nicks review` composition
DEV_REVIEWERS = 3
_rng = random.SystemRandom()             # OS randomness; tests patch this


class NoDevSubscription(ValueError):
    """No potato-tier subscription worker (Codex Luna, Claude Haiku, Antigravity Hydrogen) is available."""
FIELDS = ("host", "subscription_profile", "authorized_subscriptions", "restricted", "role_models", "hybrid_council", "council_subscription",
          "council_composition", "dev_workers", "dev_plan_critic_models", "dev_plan_critic_specs",
          "neutral_openai_models", "neutral_anthropic_models", "neutral_google_models", "google_strong_effort",
          "evil_model", "high_usage_models", "allow_high_usage_models")


def kind_of(provider):
    """codex|claude|antigravity for either spelling (CLI kind or provider id); None if unknown."""
    return provider if provider in KINDS else KIND_OF.get(provider)


def profile_kinds(profile):
    """The provider kinds a subscription profile can authorize, or None if the profile is invalid."""
    if not isinstance(profile, str):
        return None
    named = {"auto": KINDS, "all": KINDS, "both": LEGACY_KINDS, "claude-only": ("claude",), "codex-only": ("codex",),
             "antigravity-only": ("antigravity",)}
    if profile in named:
        return tuple(named[profile])
    parts = [x.strip() for x in profile.split(",")]
    if len(parts) < 2 or len(set(parts)) != len(parts) or any(x not in KINDS for x in parts):
        return None
    return tuple(k for k in KINDS if k in parts)


def canonical_profile(profile):
    """Normalize a profile value (explicit sets in provider order: "antigravity,codex" -> "codex,antigravity")."""
    kinds = profile_kinds(profile)
    if kinds is None:
        raise ValueError("subscriptions must be auto, all, both (Codex + Claude), claude-only, codex-only, "
                         "antigravity-only, or a comma-separated set of codex, claude, antigravity")
    return profile if profile in PROFILES else ",".join(kinds)
HIGH_USAGE_HINT = "enable with `nicks config set high-usage-models on`"


def validate(s):
    if type(s.dev_auto_rework_limit) is not int or s.dev_auto_rework_limit not in (0, 1):
        raise ValueError("dev_auto_rework_limit must be 0 or 1")
    if profile_kinds(s.subscription_profile) is None:
        raise ValueError("unknown subscription_profile: " + str(s.subscription_profile))
    if s.host not in ("auto",) + KINDS:
        raise ValueError("host must be auto, codex, claude or antigravity")
    if type(s.restricted) is not bool or type(s.hybrid_council) is not bool:
        raise ValueError("restricted and hybrid_council must be booleans")
    authorized = s.authorized_subscriptions
    if authorized is not None:
        if not isinstance(authorized, list) or any(p not in KINDS for p in authorized):
            raise ValueError("authorized_subscriptions must list codex, claude and/or antigravity")
        if any(not _profile_allows(s, p) for p in authorized):
            raise ValueError("authorized_subscriptions exceeds subscription profile")
    if not isinstance(s.role_models, dict):
        raise ValueError("role_models must map roles to provider/model lists")
    for role, specs in s.role_models.items():
        if not isinstance(specs, list) or any(not isinstance(x, dict) or
                kind_of(x.get("provider")) is None or
                not isinstance(x.get("model"), str) or not x["model"] for x in specs):
            raise ValueError("invalid provider/model list for role " + str(role))
    if not isinstance(s.council_subscription, dict):
        raise ValueError("council_subscription must be a role mapping")
    for role, spec in s.council_subscription.items():
        if not isinstance(spec, dict) or spec.get("provider") not in KINDS or not isinstance(spec.get("model"), str):
            raise ValueError("invalid subscription worker " + str(role))
    if not isinstance(s.allow_high_usage_models, bool):
        raise ValueError("allow_high_usage_models must be true or false")
    if s.google_strong_effort not in ("low", "medium", "high", "xhigh"):
        raise ValueError("google_strong_effort must be low, medium, high or xhigh")
    for name in ("council_composition", "dev_workers", "dev_plan_critic_models", "neutral_openai_models", "neutral_anthropic_models", "neutral_google_models", "review_context_exclude", "high_usage_models"):
        val = getattr(s, name)
        if not isinstance(val, list) or any(not isinstance(x, str) for x in val):
            raise ValueError(name + " must be a string list")


def _profile_allows(s, provider):
    return provider in (profile_kinds(s.subscription_profile) or ())


def allows(s, provider):
    validate(s)
    provider = kind_of(provider)
    return (provider is not None and _profile_allows(s, provider) and
            (s.authorized_subscriptions is None or provider in s.authorized_subscriptions))


def authorized_kinds(s):
    """Authorized provider kinds, in KINDS order (after resolve())."""
    return [k for k in KINDS if allows(s, k)]


def resolve(s):
    """Resolve once per effective policy. Empty auto detection is a pinned empty set."""
    validate(s)
    if s.authorized_subscriptions is None:
        if s.subscription_profile == "auto":
            from .subscription import detect_authorized_subscriptions
            s.authorized_subscriptions = detect_authorized_subscriptions(s)
        else:
            s.authorized_subscriptions = [p for p in KINDS if _profile_allows(s, p)]
    validate(s)
    return s


def is_family(entry) -> bool:
    """A model-list entry naming a family ("sol", "astra"), not an exact model id."""
    return isinstance(entry, str) and re.fullmatch(r"[a-z]+", entry) is not None


def in_family(model, family) -> bool:
    """gpt-6.2-sol, gpt-6-sol and a dated gpt-6-sol-2026-11 are in family "sol"; gpt-6-sol-mini (a different
    tier) and codex-auto-review are not. The family is the id's last segment, ignoring trailing date parts."""
    if not isinstance(model, str):
        return False
    if model.startswith("gemini-"):        # gemini-<version>-<family>-<effort>: the family is the middle part
        from .antigravity import parse_model
        parsed = parse_model(model)
        return bool(parsed) and parsed["family"] == family
    parts = model.split("-")
    while len(parts) > 1 and parts[-1].isdigit():
        parts.pop()
    return parts[-1] == family


def matches(entry, model) -> bool:
    return in_family(model, entry) if is_family(entry) else model == entry


def expand_models(entries, catalog) -> list:
    """Exact ids as given; each family as its catalog models in catalog order (newest first). No duplicates."""
    out = []
    for entry in entries:
        for m in ([m for m in catalog if in_family(m, entry)] if is_family(entry) else [entry]):
            if m not in out:
                out.append(m)
    return out


def high_usage_block(s, model) -> str | None:
    """Why ``model`` may not be dispatched under ``s`` (a high-usage model without the opt-in), or None."""
    if any(matches(h, model) for h in (s.high_usage_models or ())) and not s.allow_high_usage_models:
        return f"{model} is a high-usage model (it uses subscription limits fastest); {HIGH_USAGE_HINT}"
    return None


def openai_models(s) -> list:
    """The ordered Codex model entries (families or ids) for subscription roles (Architect, Good, Evil, Neutral's
    eligible pool); expand_models() resolves families against the catalog. Opted in, high-usage entries come
    first; otherwise any configured high-usage model stays in the list only to be reported as skipped."""
    base = list(s.neutral_openai_models)
    if s.allow_high_usage_models:
        return [m for m in (s.high_usage_models or ()) if m not in base] + base
    return base


def snapshot(s):
    resolve(s)
    data = asdict(s)
    return {k: deepcopy(data[k]) for k in FIELDS}


def restore(s, policy):
    if policy is not None and not isinstance(policy, dict):
        raise ValueError("malformed saved execution policy")
    for k in FIELDS:
        if k in (policy or {}):
            setattr(s, k, deepcopy(policy[k]))
    # Legacy snapshots predate auto pinning: fail closed to the original explicit
    # profile, resolving legacy auto once rather than inheriting current defaults.
    legacy_ceiling = bool(policy) and "authorized_subscriptions" not in policy
    if legacy_ceiling:
        s.authorized_subscriptions = None
    # Policies saved before high-usage gating keep their exact saved model order (Astra included, nothing
    # prepended), so unfinished jobs and pinned judges resume with the models they started with.
    if policy and "allow_high_usage_models" not in policy:
        s.allow_high_usage_models, s.high_usage_models = True, []
    validate(s)
    resolve(s)
    if legacy_ceiling or not policy:
        # Saved before Antigravity existed (a pinned-less snapshot, or a job/plan from before snapshots: new ones
        # always carry one), so it could only ever have authorized Codex and Claude.
        s.authorized_subscriptions = [k for k in s.authorized_subscriptions if k in LEGACY_KINDS]
    return s


def composition(s, kinds):
    validate(s)
    if s.restricted and not s.hybrid_council:
        raise ValueError("restricted Council cannot disable hybrid_council")
    eligible = [k for k, v in s.council_subscription.items() if allows(s, v["provider"])]
    if s.restricted and not s.council_subscription:
        raise ValueError("restricted Council needs an authorized subscription worker configuration")
    if list(kinds) == DEFAULT_COMPOSITION:
        anchors = [k for k in POTATO_ROLES if k in eligible]
        if s.restricted:
            if len(anchors) == 1:
                return anchors * 5
            return anchors + ["subscription"] * (5 - len(anchors))
        return anchors + ["free"] * (5 - len(anchors))
    if s.restricted:
        return [k if k in eligible else "subscription" for k in kinds]
    return [k if k == "free" or k in eligible else "free" for k in kinds]


def default_dev_workers(s):
    return list(s.dev_workers) == DEFAULT_DEV_WORKERS


def default_dev_review(s):
    """The default development review applies unless a composition was configured explicitly."""
    return s.hybrid_council and list(s.council_composition) == DEFAULT_COMPOSITION


def _dev_roles(available, what):
    roles = [r for r in DEV_ROLES if r in set(available)]
    if not roles:
        raise NoDevSubscription(f"the default development workflow needs a potato-tier subscription worker (Codex Luna, "
                                f"Claude Haiku or Antigravity Hydrogen) for {what}, and none is available; free models "
                                "are never substituted")
    return roles


def dev_implementer(available, rng=None):
    """One implementer for a story, drawn uniformly among the available potato-tier Shortys (Luna, Haiku, Hydrogen)."""
    return (rng or _rng).choice(_dev_roles(available, "implementation"))


def dev_review_composition(available, rng=None):
    """Three blind reviewers drawn independently of the implementer, in shuffled slot order: one of each when three
    potato-tier Shortys are available; with two, 2+1 of them with the majority drawn at random; else three of one."""
    rng = rng or _rng
    roles = _dev_roles(available, "the blind reviews")
    if len(roles) == 1:
        return roles * DEV_REVIEWERS
    if len(roles) >= DEV_REVIEWERS:
        kinds = list(roles[:DEV_REVIEWERS])
    else:
        a, b = roles
        kinds = list(rng.choice([[a, a, b], [a, b, b]]))
    rng.shuffle(kinds)
    return kinds


def draw_assignment(eligible, order, rng=None):
    """Assign one provider to each role in ``order`` from ``eligible`` ({role: [providers]}), maximizing provider
    diversity: uniformly among the feasible assignments whose earlier roles are as diverse as possible. With every
    provider eligible for every role this is the sequential draw "first role from all, next from the remaining,
    ...", and roles beyond the number of providers draw again from all. A role with no eligible provider gets None.
    Returns (assignment, notes)."""
    import itertools
    rng = rng or _rng
    pools = [sorted(set(eligible.get(r) or ())) or [None] for r in order]
    best, best_key = [], None
    for combo in itertools.product(*pools):
        key = tuple(len({p for p in combo[:k + 1] if p}) for k in range(len(combo)))
        if best_key is None or key > best_key:
            best, best_key = [combo], key
        elif key == best_key:
            best.append(combo)
    chosen = rng.choice(sorted(best, key=lambda c: tuple(x or "" for x in c)))
    assignment = dict(zip(order, chosen))
    notes = []
    providers = {p for ps in eligible.values() for p in ps or ()}
    used = [p for p in chosen if p]
    if len(set(used)) < len(used):
        notes.append(f"reduced provider diversity: {len(providers)} eligible provider(s) for {len(order)} roles")
    missing = [r for r, p in assignment.items() if p is None]
    if missing:
        notes.append("no eligible provider for " + ", ".join(missing))
    return assignment, notes


def architect_provider(s, plan_detail=None):
    """Provider id of the plan's Architect Nick, when known: the generated plan's recorded Architect, else an explicit
    host (a delivery host's children run with NICKS_HOST set to it). None for an interactive host with host=auto."""
    planning = (plan_detail or {}).get("architect") or {}
    ok = [a for a in planning.get("attempts") or () if a.get("ok") and a.get("provider")]
    if ok:
        return ok[-1]["provider"]
    return PROVIDER_OF.get(getattr(s, "host", "auto"))


def planning_assignment(db, s, plan, rng=None):
    """Evil Nick's provider for one plan's planning stages (design debate, adversarial tests): drawn once, uniformly
    among the providers that can serve Evil other than the Architect's, and kept in the plan (detail.planning_draw),
    so resumes and recovery reuse it. Independent of the Nickquisition's draw. Returns the stored record."""
    fresh = db.dev_plan(plan["id"]) or plan
    detail = dict(fresh.get("detail") or {})
    if detail.get("planning_draw"):
        return detail["planning_draw"]
    rng = rng or _rng
    architect = architect_provider(s, detail)
    eligible = sorted({p for p, _ in candidates(db, s, "evil")})
    pool = [p for p in eligible if p != architect] or eligible
    notes = [] if pool != eligible or architect not in eligible else [
        f"reduced provider diversity: only the Architect's provider ({architect}) can serve Evil Nick"]
    if architect is None:
        notes.append("the Architect's provider is unknown (interactive host); Evil drawn among all eligible providers")
    record = {"architect": architect, "evil": rng.choice(pool) if pool else None, "eligible": eligible,
              "notes": notes, "random_source": random_source(rng), "at": __import__("time").time()}
    with db.tx():
        current = dict((db.dev_plan(plan["id"]) or {}).get("detail") or {})
        if current.get("planning_draw"):
            return current["planning_draw"]
        current["planning_draw"] = record
        db.set_dev_plan(plan["id"], detail=current)
    return record


def apply_planning_assignment(db, s, plan, runner):
    if isinstance(runner, RoleRunner):
        record = planning_assignment(db, s, plan)
        runner.assigned = record.get("evil")
        if record.get("architect") and record.get("architect") != runner.assigned:
            runner.last_resort = record["architect"]
    return runner


def random_source(rng) -> str:
    return "secrets.SystemRandom (os.urandom)" if isinstance(rng, random.SystemRandom) else repr(type(rng).__name__)


def worker_order(s):
    """Defaults adapt to the profile; explicit bounded worker chains stay bounded."""
    validate(s)
    roles = list(s.dev_workers)
    if roles == DEFAULT_DEV_WORKERS:     # default development workflow: subscription workers only
        roles = [k for k in DEV_ROLES if k in s.council_subscription and allows(s, s.council_subscription[k]["provider"])]
    return [k for k in roles if (k == "free" and not s.restricted) or
            (k in s.council_subscription and allows(s, s.council_subscription[k]["provider"])
             and not high_usage_block(s, s.council_subscription[k]["model"]))]


def route_allowed(s, route):
    if route.kind in KINDS:
        return allows(s, route.kind)
    return not s.restricted


def provider_matches(provider, entry, model) -> bool:
    """Does a model-list entry (family or exact id) name ``model`` for this provider?"""
    if provider == "google":
        from .antigravity import in_family as gemini_family
        return gemini_family(model, entry)
    return matches(entry, model)


def candidates(db, s, role, statuses=None):
    from .neutral import provider_statuses
    statuses = statuses if statuses is not None else provider_statuses(db, s)
    specs = s.role_models.get(role)
    if specs is None:
        specs = [{"provider": KIND_OF[p], "model": m}
                 for p, st in statuses.items() if st.available for m in st.models]
        # Prefer Codex for the adversary for compatibility when no assignment orders the providers.
        if role == "evil":
            specs.sort(key=lambda x: x["provider"] != "codex")
        if role == "evil" and s.evil_model:
            specs.sort(key=lambda x: x["model"] != s.evil_model)
    out = []
    for spec in specs:
        prov = PROVIDER_OF.get(spec["provider"], spec["provider"])
        if prov not in statuses or not (allows(s, prov) and statuses[prov].available):
            continue
        # A family entry ("sol", "neon") stands for every available model of that family, in status order.
        for model in ([m for m in statuses[prov].models if provider_matches(prov, spec["model"], m)]
                      if is_family(spec["model"])
                      else [spec["model"]] if spec["model"] in statuses[prov].models else []):
            if not high_usage_block(s, model) and (prov, model) not in out:   # refusals: role_model_notes()
                out.append((prov, model))
    return out


def role_model_notes(s, role=None) -> list[str]:
    """Explicitly configured models (role_models, evil_model, Council/critic routes) that are not dispatched
    because they are high-usage models without the opt-in."""
    notes = []
    for r, specs in sorted((s.role_models or {}).items()):
        if role in (None, r):
            notes += [f"role_models[{r}]: {why}" for x in specs if (why := high_usage_block(s, x.get("model")))]
    if role in (None, "evil") and s.evil_model and (why := high_usage_block(s, s.evil_model)):
        notes.append(f"evil_model: {why}")
    if role is None:
        for name, routes in (("council_subscription", s.council_subscription or {}),
                             ("dev_plan_critic_specs", getattr(s, "dev_plan_critic_specs", {}) or {})):
            notes += [f"{name}[{k}]: {why}" for k, v in sorted(routes.items())
                      if (why := high_usage_block(s, v.get("model")))]
    return notes


def excluding(runner, providers):
    """A fresh, unpinned copy of a RoleRunner that never selects `providers`, or None if no authorized provider
    remains. Used only for a judge's first stage, before any conclusion exists."""
    if not isinstance(runner, RoleRunner):
        return None
    from copy import copy
    fresh = copy(runner)
    fresh.exclude_providers = frozenset(runner.exclude_providers) | frozenset(providers)
    fresh.pinned, fresh.model, fresh.provider = False, None, None
    if fresh.assigned in fresh.exclude_providers:
        # Refusal carve-out: the assigned provider refused, so this stage may move (recorded by the caller).
        fresh.assigned, fresh.strict_assignment = None, False
    if not [x for x in candidates(fresh.db, fresh.s, fresh.role) if x[0] not in fresh.exclude_providers]:
        return None
    return fresh


class RoleRunner:
    """Select eligible subscription models for a role, using the existing hardened runners.

    Failed attempts are preserved in sibling directories. Only quota/auth/availability failures and a provider
    safety-filter refusal permit fallback, and only while the runner is not pinned to a judge's investigating model;
    no judge conclusion is retried to obtain a preferred vote. A refusal produced no conclusion: the refusing
    provider is skipped for this call (never another of its models) and the next authorized provider is tried.
    """
    def __init__(self, db, settings, role, *, writable=False, text_only_fallback=False, retry_on_resume=False,
                 proposal_scope=None):
        self.db, self.s, self.role = db, settings, role
        self.writable = writable
        self.text_only_fallback = text_only_fallback
        self.retry_on_resume = retry_on_resume
        self.proposal_scope = proposal_scope
        self.pinned = False
        self.model = None
        self.provider = None
        self.exclude_providers = frozenset()   # providers that refused this role's current evidence
        # Provider drawn for this role (judicial/planning assignment), tried first. With ``strict_assignment`` the
        # role never moves to another provider on availability failures (quota, auth, unavailable): only that
        # provider's models are tried and the call fails otherwise (resumable with the same assignment).
        self.assigned = None
        self.strict_assignment = False
        # Provider tried only after every other one (planning Evil: the Architect's provider, so a fallback first
        # keeps the adversary independent of the Architect).
        self.last_resort = None

    def version(self):
        return "Council subscription role runner (" + self.role + ")"

    def reachable_providers(self):
        """Provider ids this runner may dispatch to (used to bound request sizes before any dispatch)."""
        if self.pinned and self.provider:
            return [self.provider]
        if self.assigned and self.strict_assignment:
            return [self.assigned]
        # Every provider this role could ever fall back to under the policy, available right now or not: a delivery
        # sized while a provider was briefly unavailable must still fit it when it recovers (tighter is safe).
        specs = self.s.role_models.get(self.role)
        possible = ({PROVIDER_OF[k] for k in authorized_kinds(self.s)} if specs is None else
                    {PROVIDER_OF.get(x["provider"], x["provider"]) for x in specs
                     if allows(self.s, PROVIDER_OF.get(x["provider"], x["provider"]))})
        current = {p for p, _ in candidates(self.db, self.s, self.role)}
        return sorted((current | possible) - set(self.exclude_providers))

    def _pinned_reserve(self) -> bool:
        """The pinned model is a family member Codex now hides but still accepts (see ProviderStatus.reserve)."""
        from .neutral import provider_statuses
        st = provider_statuses(self.db, self.s).get(self.provider)
        return bool(st and st.available and self.model in st.reserve and self.provider not in self.exclude_providers
                    and allows(self.s, self.provider) and not high_usage_block(self.s, self.model))

    def _specs(self):
        """(provider, model) candidates in the order this call tries them."""
        specs = [x for x in candidates(self.db, self.s, self.role) if x[0] not in self.exclude_providers]
        if self.pinned:
            # The pin is the identity that actually performed this member's earlier stage: it continues on that
            # model, even where a recorded refusal replacement moved it off its strict assignment.
            return [x for x in specs if x == (self.provider, self.model)] or (
                [(self.provider, self.model)] if self._pinned_reserve() else [])
        if self.assigned or self.last_resort:
            # stable: keeps each provider's model order
            specs.sort(key=lambda x: (x[0] != self.assigned, x[0] == self.last_resort))
            if self.assigned and self.strict_assignment:
                specs = [x for x in specs if x[0] == self.assigned]
        if self.model and not (self.last_resort and self.provider == self.last_resort):
            # Continue on the previous call's model, unless that was a last-resort fallback (planning Evil on the
            # Architect's provider): a fresh call starts again on the assigned / independent providers.
            specs.sort(key=lambda x: x != (self.provider, self.model))
        return specs

    def run(self, *args, **kwargs):
        # Every model call below is a leaf runner invocation; attribute it to this role and journal.
        from . import telemetry
        with telemetry.labels(db=self.db, role=self.role):
            return self._run(*args, **kwargs)

    TOOLLESS_PREFIX = ("You have no tools. Use the supplied repository context; submit any reproducible evidence "
                       "through the existing protocol.\n")

    def toolless_request(self, prompt, *, resume_thread=None, session_store=None, out_dir=None, evidence_only=False,
                         toolless_context="", standalone_prompt=None, transcript_name="conversation.txt"):
        """The exact request a tool-less engine (Claude, Antigravity) receives for a session call: this role's
        retained transcript followed by the call's prompt. None when the call keeps no session transcript."""
        from pathlib import Path
        if not (resume_thread or session_store):
            return None
        store = Path(session_store) if session_store else Path(out_dir)
        history = store / transcript_name
        owner = store / (transcript_name + ".thread")    # the session this transcript continues
        prior = (history.read_text() if resume_thread and history.exists()
                 and (not owner.exists() or owner.read_text() == resume_thread) else "")
        if prior == "" and resume_thread and standalone_prompt is not None:
            cprompt = standalone_prompt              # no transcript to continue: self-contained form
        else:
            cprompt = prompt + toolless_context
        if not evidence_only:
            cprompt = self.TOOLLESS_PREFIX + cprompt
        return prior + '\n' + cprompt

    @staticmethod
    def _keep_previous(path, content):
        """Write ``content`` to ``path``; a different earlier version is kept beside it (never overwritten)."""
        if path.exists() and (path.read_text(encoding="utf-8") != content or not content):
            n = 1
            while path.with_name(f"{path.stem}.prev-{n}{path.suffix}").exists():
                n += 1
            path.rename(path.with_name(f"{path.stem}.prev-{n}{path.suffix}"))
        path.write_text(content, encoding="utf-8")

    def _run(self, prompt, snapshot, out_dir, timeout, resume_thread=None, session_store=None, evidence_only=False,
             toolless_context="", standalone_prompt=None, transcript_name="conversation.txt", resume_invocation=False):
        """``toolless_context``: material a tool-using engine reads from its workspace but a tool-less engine needs
        inline (appended only for tool-less engines). ``standalone_prompt``: a complete self-contained prompt for a
        tool-less engine asked to resume a session whose transcript it does not hold (e.g. after an engine
        fallback), so it never receives an update that refers to context it never saw. ``transcript_name``: the
        tool-less transcript file in the session store, so independent sessions (e.g. debate re-attack epochs)
        never continue each other's transcript.

        ``resume_invocation``: ``out_dir`` holds an interrupted call of the same invocation. Its last attempted
        (provider, model) is tried first, each attempt keeps its directory, and a tool-less attempt sends exactly the
        request it recorded before dispatch (the transcript it saw, not one a later completion extended), so the
        relay's journaled context calls are reused instead of repeated."""
        import json
        import shutil
        import time
        from pathlib import Path
        from .evil import CodexRunner, EvilResult, EvilUnavailable
        from .neutral import ClaudeRunner, NeutralUnavailable, _record_failure
        from .rework import context, limit
        timeout = limit(context(self.s), timeout)
        deadline = time.monotonic() + timeout
        failures = []
        blocked_providers = set()
        specs = self._specs()
        res = EvilResult(ok=False, error_class="unavailable", error="no eligible subscription model for " + self.role
                         + "".join("; " + n for n in role_model_notes(self.s, self.role)))
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        self._keep_previous(out_dir / "prompt.txt", prompt)
        if (out_dir / "selection.json").exists():         # an interrupted earlier run's record is kept
            self._keep_previous(out_dir / "selection.json", "")
        # Each attempt directory's (provider, model), recorded before dispatch (the runners create the directories).
        journal = out_dir / "attempts.json"
        try:
            identities = json.loads(journal.read_text())
        except (OSError, ValueError):
            identities = {}
        recorded = {}                     # (provider, model) -> attempt directory of this invocation
        if resume_invocation:
            for name, ident in identities.items():
                recorded[(ident.get("provider"), ident.get("model"))] = out_dir / name
            if recorded:
                resumed = list(recorded)[-1]
                specs.sort(key=lambda x: x != resumed)
        for i, (provider, model) in enumerate(specs):
            # Recheck provider health after a quota/auth failure; do not hammer its other models.
            if provider in blocked_providers:
                continue
            if (provider, model) not in candidates(self.db, self.s, self.role) and not (
                    self.pinned and self._pinned_reserve()):
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            attempt = recorded.get((provider, model))
            if attempt is None:
                # The historical index-based name (v0.4.15 directories carry no identity record), unless another
                # identity already recorded it: then the next free directory, so attempts never share one.
                attempt = out_dir / ("attempt-" + str(i + 1))
                ident = identities.get(attempt.name)
                if ident is not None and (ident.get("provider"), ident.get("model")) != (provider, model):
                    n = 1
                    while (out_dir / ("attempt-" + str(n))).exists() or ("attempt-" + str(n)) in identities:
                        n += 1
                    attempt = out_dir / ("attempt-" + str(n))
            if attempt.name not in identities:
                identities[attempt.name] = {"provider": provider, "model": model}
                tmp = journal.with_name(journal.name + ".tmp")
                tmp.write_text(json.dumps(identities))
                tmp.replace(journal)
            kw = dict(sandbox=self.s.sandbox, sandbox_extra_ro=self.s.sandbox_extra_ro,
                      sandbox_extra_rw=self.s.sandbox_extra_rw)
            try:
                if provider == "openai":
                    res = CodexRunner(model=model, writable=self.writable, **kw).run(prompt, snapshot, attempt, remaining,
                                                           resume_thread=resume_thread, session_store=session_store,
                                                           **({'context_delivery': True} if self.role == 'architect' else {}))
                else:
                    if self.writable and not self.text_only_fallback and not self.proposal_scope:
                        # Claude's in-process file tools cannot be separated from its OAuth login; Antigravity
                        # runs only tool-less.
                        res = EvilResult(ok=False, error_class="isolation",
                                         error=f"write-capable {PROVIDER_NAMES[provider]} sessions lack a kernel "
                                               "credential boundary")
                        break
                    if resume_thread or session_store:
                        # Claude and Antigravity are tool-less: retain only this role's transcript in its private store.
                        store = Path(session_store) if session_store else out_dir
                        history = store / transcript_name
                        owner = store / (transcript_name + ".thread")
                        store.mkdir(parents=True, exist_ok=True)
                        from .request_context import relay, sizes, INLINE
                        saved = out_dir / (attempt.name + "-request.txt")
                        if resume_invocation and saved.exists():
                            request = saved.read_text(encoding="utf-8")      # exactly what was dispatched
                        else:
                            request = self.toolless_request(
                                prompt, resume_thread=resume_thread, session_store=session_store, out_dir=out_dir,
                                evidence_only=evidence_only, toolless_context=toolless_context,
                                standalone_prompt=standalone_prompt, transcript_name=transcript_name)
                            tmp = saved.with_name(saved.name + ".tmp")
                            tmp.write_text(request, encoding="utf-8")
                            tmp.replace(saved)
                        if provider == "google":
                            from .antigravity import AgyRunner
                            from .subscription import toolless_run
                            res = toolless_run(AgyRunner(**kw), provider, model, request, snapshot, attempt, remaining)
                        else:
                            runner = ClaudeRunner(**kw)
                            if self.role == 'architect' and max(sizes(request).values()) > INLINE:
                                res = relay(request, attempt, lambda p, d, t: runner.run(model, p, snapshot, d, t), remaining)
                            else:
                                res = runner.run(model, request, snapshot, attempt, remaining)
                        if res.ok:
                            history.write_text(request + "\n" + (attempt / "response.txt").read_text())
                            owner.write_text(res.thread_id or resume_thread or "")
                            # Actual CLI session identity is retained; history belongs only to this role.
                    else:
                        cprompt = (prompt + toolless_context if evidence_only
                                   else self.TOOLLESS_PREFIX + prompt + toolless_context)
                        # Claude and Antigravity are tool-less. Supply bounded repository context in the prompt,
                        # using only the engine's already sanitized snapshot.
                        from .patchworker import source_context, SCHEMA, apply_proposal
                        context = ("" if evidence_only else source_context(snapshot, budget=self.s.dev_critic_context_bytes,
                                                 per_file=self.s.dev_critic_file_bytes))
                        request = cprompt + context
                        if self.proposal_scope:
                            request += "\nReturn ONLY a JSON proposal matching " + SCHEMA + "\nAllowed scope: " + json.dumps(self.proposal_scope)
                        from .request_context import relay, sizes, INLINE
                        if provider == "google":
                            from .antigravity import AgyRunner
                            from .subscription import toolless_run
                            res = toolless_run(AgyRunner(**kw), provider, model, request, snapshot, attempt, remaining)
                        else:
                            runner = ClaudeRunner(**kw)
                            if self.role == 'architect' and max(sizes(request).values()) > INLINE:
                                res = relay(request, attempt, lambda p, d, t: runner.run(model, p, snapshot, d, t), remaining)
                            else:
                                res = runner.run(model, request, snapshot, attempt, remaining)
                        if res.ok and self.proposal_scope:
                            try:
                                apply_proposal(snapshot, (attempt / "response.txt").read_text(), self.proposal_scope)
                            except OSError as exc:
                                res.ok, res.error_class, res.error = False, "proposal_apply", str(exc)
                            except ValueError as exc:
                                res.ok, res.error_class, res.error = False, "proposal", str(exc)
            except (EvilUnavailable, NeutralUnavailable) as exc:
                res = EvilResult(ok=False, error_class="auth", error=str(exc), dispatch_state="pre-inference-rejected")
            for name in ("response.txt", "last-message.txt", "events.jsonl", "stderr.log", "rollout.jsonl"):
                if (attempt / name).exists():
                    shutil.copyfile(attempt / name, out_dir / name)
                elif name == "last-message.txt":
                    (out_dir / name).unlink(missing_ok=True)
            if res.ok and (not res.model or (self.pinned and res.model != model)):
                res.ok, res.error_class, res.error = False, "attribution", "actual model missing or differs from the pinned investigating judge"
            self.provider, self.model = provider, res.model or model
            failures.append(dict(provider=provider, requested_model=model, actual_model=res.model,
                                 ok=res.ok, error_class=res.error_class, error=res.error,
                                 dispatch_state=res.dispatch_state))
            if res.ok or res.error_class not in ("quota", "rate_limit", "auth", "unavailable", "refused"):
                break
            if res.error_class in ("quota", "rate_limit", "auth", "refused"):
                blocked_providers.add(provider)
            if not self.retry_on_resume:
                _record_failure(self.db, provider, model, res.error_class, res.error or "")
        (out_dir / "selection.json").write_text(json.dumps(failures, indent=2))
        if not (out_dir / "response.txt").exists():
            (out_dir / "response.txt").write_text("")
        if not res.ok:
            # Pre-inference only when NO attempt of the chain reached a model (none at all counts as none reached).
            res.dispatch_state = ("pre-inference-rejected"
                                  if all(f["dispatch_state"] == "pre-inference-rejected" for f in failures)
                                  else (res.dispatch_state if res.dispatch_state != "pre-inference-rejected"
                                        else "uncertain"))
        return res
