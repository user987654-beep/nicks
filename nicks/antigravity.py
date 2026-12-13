"""Google Antigravity (`agy`): the third native subscription provider (kind ``antigravity``, provider ``google``).

Antigravity runs like the tool-less Claude runner (nicks/neutral.py ClaudeRunner): inside the bubblewrap jail (always;
it never runs with ``sandbox: false``), with a private, empty $HOME that holds only a copy of the subscription login
plus settings and hooks this module writes, and an empty working directory. The prompt carries everything the model
may use.

Tools are controlled by agy itself, fail-closed: every run selects a custom agent (``--agent``) defined in the private
home (``~/.gemini/config/agents/<name>.md``) whose ``tools`` list is the complete set of tools declared to the model.
The tool-less agent declares none (agy adds only its background-task bookkeeping tool, which has nothing to manage
without a shell); the delivery host's agent declares the shell and file tools only. A missing or unreadable agent
definition makes agy refuse to start (``unknown agent``), so no policy evaluation can fail open. Defense in depth:

* ``toolPermission: "strict"`` and deny rules (tool-less runs);
* a PreToolUse hook (``~/.gemini/config/hooks.json``) whose command is a constant ``printf`` of
  ``{"decision":"deny"}`` (tool-less runs; agy hooks fail open on errors, hence only a secondary layer);
* afterwards the runner rejects the run if the CLI did not run in strict mode, if its log shows the hook was not
  loaded or failed, or if any tool step was not denied (``isolation``: the output is discarded, never judged).

The private settings also keep the CLI on the subscription: no ``modelProvider`` (the Gemini API-key mode) and no
paid AI credits (``useG1Credits: false``); ``agy_env()`` passes no GEMINI_API_KEY, AGY_ADC_AUTH or XDG_* variables.

Prompt size: agy silently truncates a user message above about 192 KB (it inserts ``<truncated N bytes>`` and still
reports success; found live). Every execution therefore sends exactly ONE message, refused before inference when it
exceeds ``MESSAGE_BYTES``; callers keep larger material within the provider's execution limit
(``request_context.PROVIDER_LIMITS``) through the existing paged transports. After the run, agy's own transcript must
show the message verbatim, else the run is an ``evidence`` failure (never a judgement).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import telemetry
from .evil import EvilResult, EvilUnavailable, write_back_credentials
from .neutral import NeutralUnavailable
from .runner import run_supervised
from .sandbox import SandboxUnavailable, bwrap_path, wrap

MESSAGE_BYTES = 184_000       # one user message, preamble included; agy truncates above ~192,000 bytes (measured)
CATALOG_TTL = 600.0
# Private settings for every jailed run. strict = every file/shell/URL action needs approval, which headless mode
# cannot obtain, so it is denied; the hooks below cover the tools strict mode does not gate.
JAIL_SETTINGS = {
    "toolPermission": "strict",
    "agentMode": "",
    "useG1Credits": False,
    "disableSlashCommands": True,
    "allowNonWorkspaceAccess": False,
    "enableTerminalSandbox": True,
    "showTips": False,
    "showFeedbackSurvey": False,
    "permissions": {"deny": ["command(*)", "read_file(*)", "write_file(*)", "read_url(*)", "browser(*)", "mcp(*)"]},
}
TOOLLESS_AGENT, HOST_AGENT = "nicks-toolless", "nicks-host"
# Claude Code host parity (Bash, Read, Write, Edit, Glob, Grep). agy also adds manage_task (command bookkeeping).
HOST_TOOL_GRANTS = ("read_file", "write_file", "edit_file", "run_command")
HOOK_NAME = "nicks-tool-policy"
DENY_ALL = {"decision": "deny", "reason": "Council of Nicks tool-less session: every tool is disabled"}
# Delivery host: nobody can answer permission prompts, so tools run without them (like the Claude host's
# bypassPermissions); the agent's tools list and the bubblewrap jail are the boundaries. The host must reach the
# engine's paths outside its workspace, and its Council children need the network (agy's own terminal sandbox off).
HOST_SETTINGS = dict(JAIL_SETTINGS, toolPermission="always-proceed", allowNonWorkspaceAccess=True,
                     enableTerminalSandbox=False, permissions={"deny": ["read_url(*)", "browser(*)", "mcp(*)"]})
# Login methods proven to be a personal Google subscription login. Anything else (e.g. a Google Cloud project login,
# which bills the project) is refused until it is explicitly supported.
SUBSCRIPTION_AUTH_METHODS = ("consumer",)


class AntigravityUnavailable(NeutralUnavailable):
    pass


# --------------------------------------------------------------------------- discovery

def agy_bin() -> str:
    return os.environ.get("NICKS_AGY_BIN") or shutil.which("agy") or str(Path.home() / ".local/bin/agy")


def _validate_login(raw: bytes) -> str:
    try:
        data = json.loads(raw)
    except ValueError:
        raise AntigravityUnavailable("Antigravity login is not readable JSON")
    token = data.get("token") if isinstance(data, dict) else None
    if not (isinstance(token, dict) and isinstance(token.get("refresh_token"), str) and token["refresh_token"].strip()
            and isinstance(token.get("access_token", ""), str)):
        raise AntigravityUnavailable("Antigravity credentials are not an OAuth subscription login")
    if data.get("auth_method") not in SUBSCRIPTION_AUTH_METHODS:
        raise AntigravityUnavailable(f"Antigravity login method {data.get('auth_method')!r} is not a supported "
                                     f"subscription login (supported: {', '.join(SUBSCRIPTION_AUTH_METHODS)})")
    return data["auth_method"]


def agy_dir() -> Path:
    """Antigravity's state directory (login, settings). NICKS_AGY_DIR overrides it (tests, alternative installs);
    jailed runs always see their private copy at the standard location."""
    return Path(os.environ.get("NICKS_AGY_DIR") or Path.home() / ".gemini" / "antigravity-cli")


def agy_credentials() -> Path:
    return agy_dir() / "antigravity-oauth-token"


def check_agy_subscription() -> str:
    """Require Antigravity's subscription OAuth login; never an API key. Token values are never read out."""
    try:
        raw = agy_credentials().read_bytes()
    except OSError as exc:
        raise AntigravityUnavailable(f"Antigravity has no subscription login ({exc.__class__.__name__}); run `agy` "
                                     "and sign in with Google OAuth")
    method = _validate_login(raw)
    try:
        settings = json.loads((agy_dir() / "settings.json").read_text())
    except (OSError, json.JSONDecodeError):
        settings = {}
    if isinstance(settings, dict) and settings.get("modelProvider"):
        # Jailed runs never read this file (they get private settings), but the user's CLI is configured for
        # separately billed API-key inference: report it rather than silently routing around it.
        raise AntigravityUnavailable("Antigravity is configured for the Gemini API (modelProvider set); "
                                     "separately billed API-key inference is not authorized")
    return f"Google {method} subscription"


_catalog: dict = {}
_catalog_lock = threading.Lock()


def write_back_login(orig: bytes, jailed: Path) -> list[str]:
    """Write a login agy refreshed in a private home back to the real one: only a valid subscription login, serialized
    across concurrent runs, never clobbering a concurrent change. A real login that cannot be written (read-only, as
    inside another host's command sandbox) is kept unchanged; the refreshed copy was private to that call."""
    if not jailed.exists() or jailed.read_bytes() == orig:
        return []
    try:
        _validate_login(jailed.read_bytes())
    except AntigravityUnavailable as exc:
        return [f"Antigravity rewrote its login inside the jail into an unusable form ({exc}); the real login was kept"]
    try:
        with _credential_lock():
            return write_back_credentials(orig, jailed, agy_credentials(), "Antigravity")
    except OSError as exc:
        return [f"Antigravity refreshed its login privately, but the real login could not be updated "
                f"({exc.strerror or exc}); it was kept unchanged"]


@contextlib.contextmanager
def private_home():
    """Environment for agy commands that are not runs (`models`, `usage`): a private, writable copy of the login with
    the jailed settings, so a token refresh never needs the real login directory to be writable (it is read-only
    inside another host's command sandbox) and the user's own agy settings never apply. Raises OSError without a
    usable subscription login."""
    try:
        orig = agy_credentials().read_bytes()
        _validate_login(orig)
    except AntigravityUnavailable as exc:
        raise OSError(str(exc)) from exc
    home = Path(tempfile.mkdtemp(prefix="nicks-agy-"))
    try:
        jailed = prepare_home(home, orig)
        env = agy_env()
        env["HOME"] = str(home)
        yield env
        write_back_login(orig, jailed)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def agy_catalog() -> list[str] | None:
    """Model ids `agy models` offers this login, in its order; None if it cannot be read. Not an inference call."""
    key = (agy_bin(), str(agy_dir()))
    with _catalog_lock:
        at, models = _catalog.get(key, (0.0, None))
        if models is not None and time.time() - at < CATALOG_TTL:
            return list(models)
    try:
        with private_home() as env:
            p = subprocess.run([key[0], "models"], capture_output=True, text=True, timeout=60, env=env,
                               stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            return None
        models = [line.split("\t", 1)[0].strip() for line in p.stdout.splitlines() if "\t" in line]
        models = [m for m in models if re.fullmatch(r"[a-z0-9][a-z0-9.\-]*", m)]
    except (OSError, subprocess.TimeoutExpired):
        return None
    with _catalog_lock:
        _catalog[key] = (time.time(), models)
    return list(models)


def reset_catalog() -> None:
    with _catalog_lock:
        _catalog.clear()


# --------------------------------------------------------------------------- model families

_GEMINI = re.compile(r"gemini-(?P<ver>\d+(?:\.\d+)*)-(?P<family>[a-z]+)-(?P<effort>[a-z]+)")


def parse_model(model: str) -> dict | None:
    """gemini-4-hydrogen-low -> {ver: (4,), family: hydrogen, effort: low}; None for other ids (orchestrators,
    Claude models served through Antigravity)."""
    m = _GEMINI.fullmatch(model or "")
    if not m:
        return None
    return {"ver": tuple(int(x) for x in m["ver"].split(".")), "family": m["family"], "effort": m["effort"]}


def is_gemini(model: str) -> bool:
    return parse_model(model) is not None


def expand(entry: str, catalog: list[str], effort: str) -> list[str]:
    """Catalog ids for one model entry, newest version first. A family ("hydrogen") means that family's Gemini models
    at ``effort``; an id ("gemini-4-neon-high") means itself. Only Gemini ids ever qualify."""
    if re.fullmatch(r"[a-z]+", entry or ""):
        hits = [m for m in catalog if (p := parse_model(m)) and p["family"] == entry and p["effort"] == effort]
        return sorted(hits, key=lambda m: parse_model(m)["ver"], reverse=True)
    return [entry] if entry in catalog and is_gemini(entry) else []


def in_family(model: str, entry: str) -> bool:
    p = parse_model(model)
    return bool(p) and (p["family"] == entry if re.fullmatch(r"[a-z]+", entry or "") else model == entry)


# --------------------------------------------------------------------------- jail configuration

def _shell_quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


def hooks_config() -> dict:
    """Secondary layer for tool-less runs: a constant deny for every tool (a printf has nothing to evaluate)."""
    command = "printf '%s\\n' " + _shell_quote(json.dumps(DENY_ALL))
    return {HOOK_NAME: {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": command,
                                                                    "timeout": 10}]}]}}


def agent_definition(host: bool = False) -> str:
    """The custom agent every run selects; its ``tools`` list is the complete set of tools the model is offered."""
    name, tools = (HOST_AGENT, list(HOST_TOOL_GRANTS)) if host else (TOOLLESS_AGENT, [])
    description = ("Council of Nicks delivery host: shell and file tools only" if host else
                   "Council of Nicks tool-less session: no tools")
    body = ("You operate the Council of Nicks engine through its command line in this jailed workspace."
            if host else "You have no tools. Answer in text only, from the material in the request.")
    return (f"---\nname: {name}\ndescription: {description}\nmainAgent: true\nsubagent: false\n"
            f"tools: [{', '.join(tools)}]\n---\n{body}\n")


def prepare_home(home: Path, login: bytes, *, host: bool = False) -> Path:
    """Write the private home: login copy, settings, hooks, an empty MCP configuration. Returns the jailed login."""
    cfg = home / ".gemini" / "antigravity-cli"
    conf = home / ".gemini" / "config"
    cfg.mkdir(parents=True, exist_ok=True, mode=0o700)
    conf.mkdir(parents=True, exist_ok=True, mode=0o700)
    jailed = cfg / agy_credentials().name
    jailed.write_bytes(login)
    os.chmod(jailed, 0o600)
    (cfg / "settings.json").write_text(json.dumps(HOST_SETTINGS if host else JAIL_SETTINGS, indent=2) + "\n")
    if not host:
        (conf / "hooks.json").write_text(json.dumps(hooks_config(), indent=2) + "\n")
    (conf / "mcp_config.json").write_text('{"mcpServers": {}}\n')
    (conf / "agents").mkdir(exist_ok=True, mode=0o700)
    (conf / "agents" / f"{HOST_AGENT if host else TOOLLESS_AGENT}.md").write_text(agent_definition(host))
    return jailed


def log_problems(home: Path) -> list[str]:
    """What agy's own log in the private home says about the tool policy: the hook must have been loaded, and no hook
    may have failed (agy hooks fail open)."""
    texts = []
    for p in sorted((home / ".gemini" / "antigravity-cli" / "log").glob("*.log")):
        try:
            texts.append(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    text = "\n".join(texts)
    problems = []
    if not re.search(r"loaded [1-9]\d* named hooks", text):
        problems.append("Antigravity's log does not show the tool policy hook being loaded")
    failed = [line.strip()[:200] for line in text.splitlines() if re.search(r"hook .* failed", line)]
    if failed:
        problems.append("the tool policy hook failed (agy then allows the tool): " + failed[0])
    return problems


def tool_problems(tools: list[dict], host: bool = False) -> tuple[list[str], int]:
    """(tools that ran outside the policy, number denied). Tool-less runs: every tool step must end denied (ERROR).
    Host runs: only the agent's shell/file tools (and agy's bookkeeping) may run."""
    last = {}
    for i, t in enumerate(tools):                   # one entry per step: its last reported state
        last[t.get("step_index", f"#{i}")] = t
    final = list(last.values())
    denied = [t for t in final if t.get("state") == "ERROR"]
    if host:
        bad = [t.get("tool_name") for t in final if t.get("state") != "ERROR" and t.get("tool_name") not in HOST_STEPS]
    else:                                           # a step still ACTIVE was not denied either
        bad = [t.get("tool_name") for t in final if t.get("state") != "ERROR"]
    return [str(b) for b in bad], len(denied)


# Transcript step types that are not tool activity. agy records a tool's output as a GENERIC step.
CONVERSATION_STEPS = ("USER_INPUT", "PLANNER_RESPONSE", "SYSTEM_MESSAGE")


def unmatched_tool_steps(steps: list[dict] | None, tools: list[dict], host: bool = False) -> list[str]:
    """Tool activity in agy's transcript that the stream does not account for. agy numbers the stream's step_update
    events and the transcript's steps alike (verified live), so every non-conversation transcript step must match a
    stream tool step with the same step_index: denied (ERROR) in a tool-less run, an allowlisted tool for a host."""
    last = {}
    for t in tools:
        if t.get("step_index") is not None:
            last[t["step_index"]] = t
    out = []
    for st in steps or ():
        if st.get("type") in CONVERSATION_STEPS:
            continue
        t = last.get(st.get("step_index"))
        if t is None:
            out.append(f"transcript step {st.get('step_index')} ({st.get('type')}) has no tool record in the stream")
        elif host and t.get("state") != "ERROR" and t.get("tool_name") not in HOST_STEPS:
            out.append(f"transcript step {st.get('step_index')}: tool {t.get('tool_name')} is outside the allowlist")
        elif not host and t.get("state") != "ERROR":
            out.append(f"transcript step {st.get('step_index')}: tool {t.get('tool_name')} was not denied")
    return out


# Tool step names the host agent's grants produce (read_file/write_file/edit_file/run_command and bookkeeping).
HOST_STEPS = ("run_command", "command_status", "send_command_input", "manage_task", "read_file", "view_file",
              "list_dir", "grep_search", "find_by_name", "write_file", "write_to_file", "edit_file",
              "replace_file_content", "multi_replace_file_content", "sed_file", "wait", "wait_5_seconds")


# --------------------------------------------------------------------------- output parsing

def parse_stream(path: Path) -> dict:
    out = {"init": {}, "results": [], "tools": [], "unparsed": []}
    if not path.exists():
        return out
    for line in path.read_bytes().decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            out["unparsed"].append(line)
            continue
        kind = ev.get("event") if isinstance(ev, dict) else None
        if kind == "init":
            out["init"] = dict(ev.get("init") or {})
            out["init"].setdefault("conversation_id", ev.get("conversation_id"))
        elif kind == "step_update":
            st = ev.get("step_update") or {}
            if st.get("step_type") == "tool":
                out["tools"].append(st)
        elif kind == "result":
            out["results"].append(ev.get("result") or {})
    return out


def transcript_steps(home: Path, conversation: str | None) -> list[dict] | None:
    """agy's own record of the conversation (what the model was actually given and which model answered)."""
    if not conversation or not re.fullmatch(r"[0-9a-f\-]{8,64}", conversation):
        return None
    path = (home / ".gemini" / "antigravity-cli" / "brain" / conversation / ".system_generated" / "logs"
            / "transcript_full.jsonl")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    steps = []
    for line in lines:
        try:
            steps.append(json.loads(line))
        except json.JSONDecodeError:
            return None
    return steps


def delivery_problem(message: str, steps: list[dict] | None) -> str | None:
    """None when agy's transcript shows that the model received ``message`` verbatim as its only user input."""
    if steps is None:
        return "Antigravity's transcript is missing or unreadable, so complete delivery cannot be proven"
    inputs = [s.get("content") for s in steps if s.get("type") == "USER_INPUT"]
    if len(inputs) != 1:
        return f"Antigravity recorded {len(inputs)} user messages for 1 sent"
    got = inputs[0]
    framed = USER_REQUEST_OPEN + message + USER_REQUEST_CLOSE
    if not isinstance(got, str) or not got.startswith(framed):
        truncated = isinstance(got, str) and "<truncated " in got and "<truncated " not in message
        return "the request did not reach the model verbatim" + (" (Antigravity truncated it)" if truncated else "")
    if not AGY_ANNOTATIONS.fullmatch(got[len(framed):]):
        return "Antigravity's record of the request contains text that was not sent"
    return None


# agy frames the user's message exactly like this and may append only its own annotation blocks (local time, the
# model selection notice); anything else in the recorded input was not sent by the Council.
USER_REQUEST_OPEN, USER_REQUEST_CLOSE = "<USER_REQUEST>\n", "\n</USER_REQUEST>"
AGY_ANNOTATIONS = re.compile(r"(?:\n<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>\n(?:(?!</?(?:ADDITIONAL_METADATA|"
                             r"USER_SETTINGS_CHANGE|USER_REQUEST)>).)*\n</\1>)*\n?", re.S)


def delivery_record(message: str, steps: list[dict] | None) -> dict:
    """Compact, durable evidence of what the model received and which model answered (hashes and sizes only: no
    prompt copy, no model thinking)."""
    import hashlib
    return {"version": 1, "transcript": steps is not None,
            "message": {"sha256": hashlib.sha256(message.encode("utf-8")).hexdigest(),
                        "bytes": len(message.encode("utf-8")),
                        "received_verbatim": steps is not None and delivery_problem(message, steps) is None},
            "steps": [{k: s.get(k) for k in ("step_index", "type", "status", "model", "input_tokens",
                                             "cache_read_tokens", "output_tokens", "error") if s.get(k) is not None}
                      for s in steps or () if s.get("type") != "USER_INPUT"]}


def transcript_models(steps: list[dict] | None) -> list[str]:
    seen = []
    for s in steps or ():
        m = s.get("model")
        if s.get("type") == "PLANNER_RESPONSE" and isinstance(m, str) and m and m not in seen:
            seen.append(m)
    return seen


REFUSAL_MARKERS = ("safety filter", "content safety", "blocked by gemini", "blocked by content", "content policy",
                   "policy violation", "prohibited content", "recitation")


def classify_error(text: str) -> str:
    t = (text or "").lower()
    if any(w in t for w in REFUSAL_MARKERS):
        return "refused"    # the provider's safety filter refused the request: a failed attempt, never a judgement
    if "not recognized as a known model" in t or ("model" in t and any(w in t for w in (
            "not found", "not available", "not supported", "no access", "unavailable"))):
        return "unavailable"
    if any(w in t for w in ("quota", "rate limit", "resource_exhausted", "resource exhausted", "429", "limit reached",
                            "usage limit", "exhausted", "too many requests")):
        return "quota"
    if any(w in t for w in ("authentication required", "unauthenticated", "unauthorized", "401", "403", "sign in",
                            "log in", "login", "credential", "oauth")):
        return "auth"
    return "runtime"


def usage_of(results: list[dict]) -> dict:
    """agy's stream-json ``result.usage`` is CUMULATIVE for the session (input = non-cached input, cache reads separate,
    output includes thinking), so the last result is the run's usage."""
    out = {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0}
    u = (results[-1].get("usage") if results else None) or {}
    for k in out:
        try:
            out[k] = int(u.get(k) or 0)
        except (TypeError, ValueError):
            pass
    return out


# --------------------------------------------------------------------------- runner

TOOLLESS_PREAMBLE = """[Council of Nicks session instructions]
This session has NO tools: every tool call (shell, files, web search, URLs, subagents, images, anything else) is
denied. Never call or pretend to call a tool and never write tool-call markup. Everything you can use is in this
request: the diff, the full text of the changed files and related unchanged files selected for you. If something you
would need is not there, say what you could not verify and continue with what you have. Follow the output
instructions in the request exactly.
[End of session instructions]

"""


def message_for(prompt: str) -> str:
    return TOOLLESS_PREAMBLE + prompt


class AgyRunner:
    """`agy -p` in stream-json mode, tool-less (deny-all hook + strict permissions, verified), inside the bubblewrap
    jail with a private home. Same interface as ClaudeRunner: run(model, prompt, snapshot, out_dir, timeout)."""

    def __init__(self, sandbox: bool = True, binary: str | None = None, sandbox_extra_ro=(), sandbox_extra_rw=()):
        if not sandbox:
            raise SandboxUnavailable("Antigravity runs only inside the bubblewrap jail (sandbox is disabled)")
        if not bwrap_path():
            raise SandboxUnavailable("Antigravity's sandbox requires bubblewrap (bwrap)")
        self.sandbox = True
        self.binary = os.path.realpath(binary or agy_bin())
        self.extra_ro, self.extra_rw = list(sandbox_extra_ro), list(sandbox_extra_rw)
        self._procs: set = set()
        self._lock = threading.Lock()

    def version(self) -> str:
        try:
            v = subprocess.run([self.binary, "--version"], capture_output=True, text=True, timeout=30, env=agy_env(),
                               stdin=subprocess.DEVNULL)
            return "agy " + (v.stdout.strip().splitlines() or ["(version unknown)"])[-1]
        except (OSError, subprocess.TimeoutExpired):
            return "agy (version unknown)"

    def command(self, model: str) -> list[str]:
        return [self.binary, "--agent", TOOLLESS_AGENT, "--input-format", "stream-json", "--output-format",
                "stream-json", "--model", model, "-p", ""]

    @telemetry.instrument("antigravity", lambda s, a: "google", lambda s, a: a["model"], "out_dir")
    def run(self, model: str, prompt: str, snapshot: Path, out_dir: Path, timeout: float) -> EvilResult:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "prompt.txt").write_text(prompt, encoding="utf-8")

        def refuse(error_class, error, **kw):
            (out_dir / "response.txt").write_text("", encoding="utf-8")
            return EvilResult(ok=False, error_class=error_class, error=error, dispatch_state="pre-inference-rejected", **kw)
        from .request_context import admit, provider_limit
        with provider_limit("google"):
            error = admit(prompt, out_dir, self.command(model))
        if error:
            return EvilResult(ok=False, error_class="request_error", error=error, dispatch_state="pre-inference-rejected")
        message = message_for(prompt)
        if len(message.encode("utf-8")) > MESSAGE_BYTES:
            return refuse("request_error", f"request is {len(message.encode('utf-8'))} bytes; Antigravity accepts at "
                          f"most {MESSAGE_BYTES} per message without truncation; deliver it in pages")
        if not is_gemini(model):
            return refuse("unavailable", f"{model} is not a Gemini model; only Gemini models run through Antigravity")
        try:
            check_agy_subscription()                  # before inference: a missing login is a clean rejection
        except (EvilUnavailable, NeutralUnavailable, SandboxUnavailable) as exc:
            return refuse("auth", str(exc)[:600])
        catalog = agy_catalog()
        if catalog is None:
            return refuse("unavailable", "Antigravity's model list cannot be read for this login; not dispatched")
        if model not in catalog:
            return refuse("unavailable", f"{model} is not in Antigravity's model list for this login")
        from .billing import BillingBlocked, require
        try:
            require("google", model)                  # BEFORE inference; fail-closed
        except BillingBlocked as exc:
            return refuse("billing_gate", str(exc)[:600], model=None,
                          notes=["refused by the pre-inference billing gate; Antigravity was not started"])
        try:
            real_cred = agy_credentials()
            orig = real_cred.read_bytes()
            _validate_login(orig)                     # the exact bytes the jailed CLI will use
        except (OSError, ValueError, NeutralUnavailable) as exc:     # signed out since the check: not dispatched
            return refuse("auth", f"Antigravity login unreadable before launch ({exc.__class__.__name__})")
        raw, err = out_dir / "events.jsonl", out_dir / "stderr.log"
        workdir, home = out_dir / "workdir", out_dir / "sandbox-home"
        workdir.mkdir(exist_ok=True)                  # empty: the prompt carries everything
        env = agy_env()
        env["PWD"] = str(workdir)
        notes, secrets = [], _secret_strings(orig)
        try:
            jailed_cred = prepare_home(home, orig)
            cmd = wrap(self.command(model), snapshot=workdir, home=home, binary=self.binary,
                       extra_ro=self.extra_ro, extra_rw=self.extra_rw)
            rc, timed_out, _, _ = run_supervised(cmd, workdir, env,
                                                 json.dumps({"event": "user", "message": {"content": message}},
                                                            ensure_ascii=False) + "\n",
                                                 raw, err, timeout, None, self._procs, self._lock)
            parsed = parse_stream(raw)
            init, results = parsed["init"], parsed["results"]
            conversation = init.get("conversation_id") or next((r.get("conversation_id") for r in results), None)
            steps = transcript_steps(home, conversation)
            hook_problems = log_problems(home)
            (out_dir / "agy-delivery.json").write_text(json.dumps(delivery_record(message, steps), indent=1) + "\n")
            if jailed_cred.exists():
                secrets += _secret_strings(jailed_cred.read_bytes())
            notes += write_back_login(orig, jailed_cred)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
            shutil.rmtree(home, ignore_errors=True)
            _scrub([raw, err, out_dir / "agy-delivery.json"], secrets)
        final = results[-1] if results else {}
        text = (final.get("response") or "") if final.get("status") == "SUCCESS" else ""
        text = _scrub_text(text, secrets)
        usage = usage_of(results)
        models = transcript_models(steps)
        r = EvilResult(ok=False, exit_code=rc, thread_id=conversation, notes=notes,
                       tokens_in=usage["input_tokens"] + usage["cache_read_tokens"], tokens_out=usage["output_tokens"],
                       model=",".join(models) or init.get("model") or None, dispatch_state="confirmed")
        leaked, denied = tool_problems(parsed["tools"])
        problem = None if timed_out or not results else delivery_problem(message, steps)
        succeeded = rc == 0 and len(results) == 1 and final.get("status") == "SUCCESS"
        unexplained = unmatched_tool_steps(steps, parsed["tools"])
        if leaked:
            # The CLI-enforced agent declares no tools; a tool step that was not denied means the policy did not
            # hold for this session. Nothing it produced is used.
            r.error_class = "isolation"
            r.error = f"a tool was not denied in a tool-less run ({', '.join(leaked)}); run rejected"
        elif (init or succeeded) and not init:
            r.error_class = "isolation"
            r.error = "Antigravity emitted no init event, so its strict permission mode is unproven; run rejected"
        elif init and init.get("permission_mode") != "strict":
            r.error_class = "isolation"
            r.error = f"Antigravity ran with permission mode {init.get('permission_mode')!r}, not strict; run rejected"
        elif init and hook_problems:
            r.error_class, r.error = "isolation", "; ".join(hook_problems) + "; run rejected"
        elif unexplained:
            r.error_class = "isolation"
            r.error = "Antigravity's transcript records unexplained tool activity (" + "; ".join(unexplained[:3]) \
                + "); run rejected"
        elif timed_out:
            r.error_class, r.error = "timeout", f"no completion within {timeout:.0f}s; Antigravity killed"
        elif not succeeded:
            msg = " ".join(str(x.get("error") or x.get("status") or "") for x in results) + " " + \
                (err.read_bytes()[-600:].decode("utf-8", errors="replace") if err.exists() else "")
            r.error_class = classify_error(msg)
            r.error = f"agy exited {rc} ({len(results)} result(s)): {msg.strip()[:400]}"
            if r.error_class == "unavailable" and not init and not conversation and not steps:
                # agy rejected the model before starting any session (e.g. a stale cached model list): no model
                # received the prompt, so the call is retryable rather than uncertain.
                r.dispatch_state = "pre-inference-rejected"
        elif steps is None:
            r.error_class = "evidence"
            r.error = "INCOMPLETE prompt delivery: Antigravity's transcript is missing or unreadable"
        elif not models:
            r.error_class, r.error = "attribution", "Antigravity's transcript reports no model for the answer"
        elif models != [model]:
            r.error_class, r.error = "attribution", f"requested {model} but Antigravity reports {r.model}"
        elif problem:
            r.error_class, r.error = "evidence", "INCOMPLETE prompt delivery: " + problem
        elif not text.strip():
            r.error_class, r.error = "empty", "Antigravity produced no text"
        else:
            r.ok = True
            if denied:
                r.notes.append(f"the model attempted {denied} tool call(s); all were denied (tool-less run)")
        # Only an accepted run has a response; a rejected run's text stays in events.jsonl as evidence, never used.
        (out_dir / "response.txt").write_text(text if r.ok else "", encoding="utf-8")
        return r


ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM", "TZ", "HTTP_PROXY", "HTTPS_PROXY",
            "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR")


# Never passed, whatever NICKS_WORKER_ENV says: these select API-key, ADC or Cloud-project billing, or point the CLI
# at another configuration.
ENV_NEVER = ("GEMINI_", "GOOGLE_", "AGY_", "XDG_", "CLOUDSDK_", "VERTEX")


def agy_env() -> dict:
    """A narrow environment: the allowlist above plus explicit NICKS_WORKER_ENV names/prefixes (operator test hooks),
    never XDG_* (they could point the CLI at the user's real configuration) or anything that selects API-key or ADC
    billing (GEMINI_API_KEY, GOOGLE_*, AGY_ADC_AUTH, ...)."""
    extra = tuple(x.strip() for x in os.environ.get("NICKS_WORKER_ENV", "").split(",") if x.strip())
    keep = lambda k: (k in ENV_KEEP or k.startswith("LC_") or k in extra
                      or k.startswith(tuple(x for x in extra if x.endswith("_"))))
    return {**{k: v for k, v in os.environ.items() if keep(k) and not k.upper().startswith(ENV_NEVER)},
            '_NICKS_UPDATE_CHECKED': '1'}


@__import__("contextlib").contextmanager
def _credential_lock():
    """Serialize write-back of a refreshed login across concurrent runs (they share one temporary file name)."""
    import fcntl
    path = agy_credentials().with_name(".nicks-writeback.lock")
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _secret_strings(raw: bytes) -> list[str]:
    from .architect import _secret_strings as strings
    return strings(raw)


def _scrub_text(text: str, secrets) -> str:
    for sec in secrets:
        if len(sec) >= 24:
            text = text.replace(sec, "[REDACTED]")
    return text


def _scrub(paths, secrets) -> None:
    secrets = [s for s in secrets if len(s) >= 24]
    if not secrets:
        return
    for p in paths:
        try:
            data = p.read_text(encoding="utf-8", errors="surrogateescape")
        except OSError:
            continue
        new = data
        for s in secrets:
            new = new.replace(s, "[REDACTED]")
        if new != data:
            p.write_text(new, encoding="utf-8", errors="surrogateescape")
