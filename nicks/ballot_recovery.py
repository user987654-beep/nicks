"""Explicit, separately budgeted recovery of a terminal malformed Delta round.

No ballot is repaired, copied or reinterpreted. A new native round obtains all
three independent deliberations and ballots; original rounds remain immutable.
"""
from copy import copy
import hashlib
import json
import re
import time
from pathlib import Path


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def row(db, job_id, target):
    if not db.one("SELECT name FROM sqlite_master WHERE type='table' AND name='nq_ballot_recoveries'"):
        return None
    return db.one('SELECT * FROM nq_ballot_recoveries WHERE job_id=? AND round=?', (job_id, target))


def parent_identity(db, job, source):
    from . import nickquisition as nq
    verdict = nq.verify(db, job['id'], source)
    if (verdict['verdict'] != 'INCOMPLETE' or verdict['integrity'] != 'ok'
            or verdict.get('delivery_integrity') != 'ok' or verdict.get('missing')):
        raise ValueError('ballot recovery requires an intact terminal INCOMPLETE round')
    if not nq.publication_ready(db, job['id'], source):
        raise ValueError('ballot recovery requires a released result')
    ballots = nq.ballots(db, job['id'], source)
    if set(ballots) != set(nq.MEMBERS) or not any(not b['valid'] for b in ballots.values()):
        raise ValueError('all original submissions must be terminal, with an invalid ballot')
    for b in ballots.values():
        if b['valid'] and b['vote'] == 'REJECT':
            raise ValueError('a substantive rejection requires the existing rework process')
        if not b['valid'] and not str(b.get('reason') or '').startswith('invalid Delta scope evidence:'):
            raise ValueError('only malformed Delta scope submissions support ballot recovery')
    rnd = nq._round(db, job['id'], source)
    if json.loads(rnd['gates']).get('blocking'):
        raise ValueError('a confirmed test regression requires the existing rework process')
    return {'artifact': rnd['artifact'], 'evidence_sha256': rnd['evidence_sha256'],
            'submissions': {m: b['record_sha256'] for m, b in ballots.items()},
            'test_cmd': json.loads(rnd['gates']).get('command')}


def load(db, job, rnd):
    saved = row(db, job['id'], rnd['round'])
    if saved is None:
        return None
    value = json.loads(saved['record'])
    if (digest(value) != saved['record_sha256'] or value['job_id'] != job['id']
            or value['round'] != rnd['round'] or value['source_round'] + 1 != rnd['round']
            or value['parent'] != parent_identity(db, job, value['source_round'])
            or value['parent']['artifact'] != rnd['artifact']
            or rnd['opened_at'] < value['authorized_at']
            or json.loads(rnd['gates']).get('command') != value['parent']['test_cmd']):
        raise ValueError('ballot recovery authorization or original round changed')
    if not db.one("SELECT name FROM sqlite_master WHERE type='table' AND name='nq_ballot_recovery_targets'"):
        raise ValueError('ballot recovery target evidence is not bound')
    target = db.one('SELECT * FROM nq_ballot_recovery_targets WHERE job_id=? AND round=?',
                    (job['id'], rnd['round']))
    if (target is None or target['record_sha256'] != digest(target_identity(rnd))
            or hashlib.sha256(Path(rnd['evidence_path']).read_bytes()).hexdigest() != rnd['evidence_sha256']):
        raise ValueError('ballot recovery target evidence changed or is not bound')
    return value


def target_identity(rnd):
    return {k: rnd[k] for k in ('job_id', 'round', 'artifact', 'evidence_path',
                                'evidence_sha256', 'gates', 'opened_at')}


def bind_target(db, job, rnd):
    from . import nickquisition as nq
    saved = Path(rnd['evidence_path']).read_bytes()
    if hashlib.sha256(saved).hexdigest() != rnd['evidence_sha256']:
        raise ValueError('target differs from native evidence construction')
    # Native sections use a fresh collision-free nonce. Re-render with the saved
    # nonce, validating it against every original text; never rewrite old bytes.
    candidates = dict.fromkeys(re.findall(rb'^=== DIFF ([0-9a-f]{16}) START ===$', saved, re.M))
    for nonce in candidates:
        try:
            original = nq.build_evidence(db, job, rnd['artifact'], json.loads(rnd['gates']), rnd['round'],
                                         boundary=nonce.decode('ascii')).encode('utf-8')
        except ValueError:
            continue  # An untrusted section can contain a lookalike boundary.
        if original == saved:
            break
    else:
        raise ValueError('target differs from native evidence construction')
    db.execute('CREATE TABLE IF NOT EXISTS nq_ballot_recovery_targets '
               '(job_id TEXT NOT NULL, round INTEGER NOT NULL, record_sha256 TEXT NOT NULL, '
               'PRIMARY KEY(job_id,round))')
    for action in ('UPDATE', 'DELETE'):
        db.execute(f"CREATE TRIGGER IF NOT EXISTS nq_ballot_recovery_targets_no_{action.lower()} "
                   f"BEFORE {action} ON nq_ballot_recovery_targets BEGIN "
                   "SELECT RAISE(ABORT,'ballot recovery targets are immutable'); END")
    db.execute('INSERT OR IGNORE INTO nq_ballot_recovery_targets VALUES (?,?,?)',
               (job['id'], rnd['round'], digest(target_identity(rnd))))


def authorize(db, job, source, reason, seconds):
    from . import nickquisition as nq
    if (type(source) is not int or source < 1 or not isinstance(reason, str) or not reason.strip()
            or type(seconds) is not int or not 60 <= seconds <= 7200):
        raise ValueError('retry-ballots requires an explicit source round, user reason and 60..7200 seconds')
    if not job.get('params', {}).get('judicial_protocol') or not job['params'].get('rework'):
        raise ValueError('ballot recovery requires the orchestrated Delta protocol')
    # Reserve under the same lock used by every native round opener.
    with nq.job_lock(job['id']):
        nq.require_council(db, job['id'])
        parent = parent_identity(db, job, source)
        current = nq.current_round(db, job['id'])
        target = source + 1
        saved = row(db, job['id'], target)
        if current is None or current['round'] not in (source, target):
            raise ValueError('source is not the latest recoverable round')
        if current['round'] == target and saved is None:
            raise ValueError('a later round already exists without this authorization')
        if saved is None:
            now = time.time()
            value = {'version': 1, 'job_id': job['id'], 'source_round': source, 'round': target,
                     'parent': parent, 'reason': reason.strip(), 'seconds': seconds,
                     'authorized_at': now, 'deadline': now + seconds}
            db.execute('CREATE TABLE IF NOT EXISTS nq_ballot_recoveries '
                       '(job_id TEXT NOT NULL, round INTEGER NOT NULL, record TEXT NOT NULL, '
                       'record_sha256 TEXT NOT NULL, PRIMARY KEY(job_id,round))')
            for action in ('UPDATE', 'DELETE'):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS nq_ballot_recoveries_no_{action.lower()} "
                           f"BEFORE {action} ON nq_ballot_recoveries BEGIN "
                           "SELECT RAISE(ABORT,'ballot recovery authorizations are immutable'); END")
            db.execute('INSERT OR IGNORE INTO nq_ballot_recoveries VALUES (?,?,?,?)',
                       (job['id'], target, encoded(value), digest(value)))
            saved = row(db, job['id'], target)
    value = json.loads(saved['record'])
    if (digest(value) != saved['record_sha256'] or value['parent'] != parent
            or value['reason'] != reason.strip() or value['seconds'] != seconds):
        raise ValueError('existing ballot recovery authorization differs; it cannot be renewed')
    if current['round'] == source:
        if time.time() >= value['deadline']:
            raise ValueError('ballot recovery deadline exhausted; authorization retained')
        current = nq.open_round(db, job['id'], new_round=True, test_cmd=parent['test_cmd'],
                                expected_parent_round=source)
    bind_target(db, job, current)
    load(db, job, current)
    return {'job_id': job['id'], 'round': target, 'source_round': source,
            'deadline': value['deadline'], 'authorization_sha256': saved['record_sha256'],
            'next': 'nickquisition run ' + job['id']}


def runtime(db, job, rnd, runner, seconds):
    """Apply only this round's separately authorized clock, retaining all policy."""
    from .rework import limit
    value = load(db, job, rnd)
    if value is None:
        return job, runner, limit(job.get('params', {}).get('rework'), seconds)
    seconds = limit(value, seconds)
    # Do not change params: they participate in the immutable artifact identity.
    job = dict(job, _ballot_recovery_deadline=value['deadline'])
    if hasattr(runner, 's'):
        runner = copy(runner)
        runner.s = copy(runner.s)
        # RoleRunner receives the bounded remaining time above. Its old plan
        # clock must not replace this explicitly authorized judicial-only clock.
        runner.s.rework_context = None
    return job, runner, seconds


def final_purpose(db, job, rnd, member, packet_hash, own_review=None):
    from .judicial_protocol import final_purpose as original
    purpose = original(job, rnd, member, packet_hash, own_review)
    value = load(db, job, rnd)
    if value is None:
        return purpose
    ids = sorted(b['id'] for b in job['params']['rework']['blockers'])
    return (purpose + '\nEXPLICIT BALLOT FORMAT RECOVERY: authorization ' + digest(value) + '. '
            'Form your own fresh judgment; either APPROVE or REJECT remains permitted. '
            'Return assessments as a JSON OBJECT mapping each exact finding ID to a nonempty string, '
            'never an array of records. Required keys: ' + json.dumps(ids) + '. '
            'Object shape (replace every placeholder with your own substantive explanation): '
            + json.dumps({key: '<your assessment>' for key in ids}) + '. '
            'Use the exact field names blockers and followups (both arrays); '
            'nonblocking_followups is not a substitute. Retain every substantive reason and disagreement. '
            'The existing artifact, scope, blocker-evidence and voting rules remain binding.')
