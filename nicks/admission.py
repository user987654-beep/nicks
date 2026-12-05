"""Append-only corrections of proven pre-inference development failures."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS dev_attempt_corrections (
    attempt_id TEXT PRIMARY KEY REFERENCES dev_attempts(id),
    plan_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    classification TEXT NOT NULL,
    evidence TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS immutable_attempt_correction_update
BEFORE UPDATE ON dev_attempt_corrections BEGIN SELECT RAISE(ABORT, 'immutable attempt correction'); END;
CREATE TRIGGER IF NOT EXISTS immutable_attempt_correction_delete
BEFORE DELETE ON dev_attempt_corrections BEGIN SELECT RAISE(ABORT, 'immutable attempt correction'); END;
"""


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def rejection(directory):
    """Positive admission evidence, invalidated by ANY pending/confirmed dispatch."""
    directory = Path(directory)
    try:
        if not (directory / 'dispatch.jsonl').exists():
            children = sorted(directory.rglob('dispatch.jsonl'))
            if not children:
                return None
            proofs = [rejection(p.parent) for p in children]
            if any(p is None for p in proofs):
                return None
            return dict(kind='durable-local-admissions', children=proofs,
                        records=[r for p in proofs for r in p['records']])
        raw = (directory / 'dispatch.jsonl').read_bytes()
        records = [json.loads(line) for line in raw.splitlines()]
        prompt = (directory / 'prompt.txt').read_bytes()
        if not records or any(r.get('state') != 'pre-inference-rejected' for r in records):
            return None
        if any(r.get('dispatched') is not False or r.get('prompt_sha256') != sha(prompt)
               or r.get('error_class') != 'request_error' for r in records):
            return None
        if any(p.parent != directory for p in directory.rglob('dispatch.jsonl')):
            return None  # mixed direct and child execution is not an unused attempt
        return dict(kind='durable-local-admission', journal_sha256=sha(raw), prompt_sha256=sha(prompt),
                    records=records)
    except (OSError, ValueError, TypeError):
        return None


def charged(attempt):
    """Execution allowance is separate from the immutable historical attempt row."""
    return not (attempt.get('correction') or
                (attempt.get('status') == 'admission-failed'
                 and attempt.get('detail', {}).get('admission_exempt') is True))


def implementation_failure(attempt):
    return charged(attempt) and attempt.get('failure_kind') in ('implementation', 'scope')


def proof(db, attempt, directory):
    """Legacy evidence is a known LOCAL gate signature plus the original request.

    Absence of telemetry/output is only a contradiction check, never the proof.
    Remote request errors, missing archives and interrupted dispatches stay charged.
    """
    if attempt['engine'] != 'codex' or attempt['status'] not in ('no-change', 'admission-failed', 'interrupted'):
        raise ValueError('not an affected Codex admission/no-change attempt')
    if attempt.get('actual_model') or attempt.get('commit_sha') or attempt.get('patch_sha256'):
        raise ValueError('attempt has model or implementation evidence')
    rounds = attempt.get('detail', {}).get('rounds', [])
    if len(rounds) != 1 or rounds[0].get('round') != 0:
        raise ValueError('journal does not establish exactly one rejected initial request')
    rec = rounds[0]
    if rec.get('worker_ok') is not False or rec.get('error_class') != 'request_error' or rec.get('model'):
        raise ValueError('round does not establish local pre-inference rejection')
    if db.one('SELECT id FROM invocations WHERE link_id=? LIMIT 1', (attempt['id'],)):
        raise ValueError('journal records a dispatched invocation')
    directory = Path(directory)
    # Descendant rollouts/dispatches count too: wrappers may create child calls.
    for path in directory.rglob('*'):
        if path.is_file() and (path.name in ('events.jsonl', 'rollout.jsonl', 'last-message.txt', 'response.txt')
                               or path.suffix == '.patch') and path.stat().st_size:
            raise ValueError('execution/output evidence exists: ' + str(path))
        if path.name == 'dispatch.jsonl':
            states = [json.loads(x).get('state') for x in path.read_bytes().splitlines()]
            if not states or any(s != 'pre-inference-rejected' for s in states):
                raise ValueError('dispatch was confirmed or its outcome is uncertain')
    rd = directory / 'round-0'
    positive = rejection(rd)
    if positive is None:
        # 0.3.2 CodexRunner.run emitted this exact message only in its local
        # size gate, before auth, process construction and run_supervised.
        expected = 'native prompt admission: request exceeds 600000 byte/character limit'
        if rec.get('error') != expected or (rd / 'dispatch.jsonl').exists():
            raise ValueError('no positive local admission evidence; leave charged')
        raw = (rd / 'prompt.txt').read_bytes()
        text = raw.decode('utf-8')
        if max(len(raw), len(text)) <= 600_000:
            raise ValueError('archived request does not corroborate the legacy local size gate')
        if not (rd / 'response.txt').is_file() or (rd / 'response.txt').stat().st_size:
            raise ValueError('missing empty response written by the legacy admission gate')
        positive = dict(kind='0.3.2-codex-local-size-gate', error=expected,
                        prompt_sha256=sha(raw), bytes=len(raw), characters=len(text))
    original = {k: v for k, v in attempt.items() if k != 'correction'}
    return dict(positive, attempt_sha256=sha(json.dumps(original, sort_keys=True).encode()),
                original_attempt=original, evidence_directory=str(directory))


def recover(db, plan_id, *, task_id=None, apply=False, evidence_root=None, settings=None):
    """Dry-run by default; atomic correction + eligibility, with no inference.

    An optional copied plan evidence directory supports backup/disposable journals.
    No attempt, original event, retry ledger, deadline or rework allowance is reset.
    """
    from . import dev
    plan = db.dev_plan(plan_id)
    if not plan:
        raise ValueError('unknown development plan')
    root = Path(evidence_root or plan['dir'])
    result = []
    with dev.plan_lock(dict(plan, dir=str(root))), db.tx():
        original_tasks = {t['task_id']: t for t in db.dev_tasks(plan['id'])}
        for a in db.dev_attempts(plan['id'], task_id):
            if a.get('correction'):
                result.append(dict(attempt=a['id'], status='already-corrected'))
                continue
            if a['engine'] == 'integration':
                continue
            try:
                relative = Path(a['dir']).relative_to(Path(plan['dir']))
                evidence = proof(db, a, root / relative)
                evidence['original_task'] = original_tasks[a['task_id']]
                evidence['original_automatic_rework'] = plan.get('detail', {}).get('automatic_rework')
            except (OSError, ValueError, TypeError) as exc:
                result.append(dict(attempt=a['id'], status='charged', reason=str(exc)))
                continue
            result.append(dict(attempt=a['id'], status='corrected' if apply else 'recoverable', proof=evidence))
            if apply:
                db.execute('INSERT INTO dev_attempt_corrections VALUES (?,?,?,?,?)',
                           (a['id'], plan['id'], time.time(), 'pre-inference-admission-failure', json.dumps(evidence)))
        if apply:
            from .config import Settings
            limits = settings or Settings()
            # Only reopen a task blocked by the specific implementation-failure
            # threshold. Genuine failures remain charged and may still block it.
            for task in db.dev_tasks(plan['id']):
                if task_id and task['task_id'] != task_id:
                    continue
                attempts = db.dev_attempts(plan['id'], task['task_id'])
                if not any(a.get('correction') for a in attempts):
                    continue
                reason = task.get('reason') or ''
                if (task['status'] in ('needs-decomposition', 'failed')
                        and 'implementation failures' in reason):
                    # The execution loop rechecks the saved/current limits. Only
                    # remove the stale eligibility block, never grant new budgets.
                    if sum(implementation_failure(a) for a in attempts) < limits.dev_max_impl_failures:
                        db.set_dev_task(plan['id'], task['task_id'], 'pending',
                                        'proven pre-inference failures reclassified; original attempts retained')
            # Resume the SAME reserved correction only when its sole stop was
            # a refunded implementation charge. Never replenish cycles, model
            # retries, timeout budgets or an expired deadline.
            from copy import deepcopy
            detail = deepcopy(plan.get('detail', {}))
            changed = False
            for entry in detail.get('automatic_rework', {}).get('scopes', {}).values():
                cycle = entry.get('cycle', {})
                contract = cycle.get('contract', {})
                tid = cycle.get('task')
                task = next((t for t in db.dev_tasks(plan['id']) if t['task_id'] == tid), None)
                if (not task or task['status'] != 'pending' or (task_id and task_id != tid)
                        or cycle.get('status') != 'intervention' or cycle.get('verdict')
                        or contract.get('deadline', 0) <= time.time()):
                    continue
                reason = cycle.get('reason', '')
                if not (reason.startswith('correction worker attempt allowance exhausted;') or
                        (reason.startswith('correction stopped: ') and 'implementation failures' in reason)):
                    continue
                attempts = db.dev_attempts(plan['id'], tid)
                old = {a['id'] for a in contract.get('original_attempts', [])}
                new = [a for a in attempts if a['id'] not in old and a['engine'] != 'integration']
                bounds = contract.get('limits', {})
                if (not any(a.get('correction') for a in new)
                        or sum(charged(a) for a in new) >= bounds.get('dev_max_attempts', 0)
                        or sum(a['failure_kind'] == 'timeout' for a in attempts) >= bounds.get('dev_max_timeouts', 0)):
                    continue
                cycle.update(status='admission-blocked', reason='proven admission charges corrected; resume this reserved cycle')
                changed = True
            if changed:
                db.set_dev_plan(plan['id'], detail=detail)
    return dict(plan=plan['id'], applied=apply, attempts=result)
