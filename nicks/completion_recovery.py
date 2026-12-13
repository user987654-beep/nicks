"""Explicit, single-use recovery of malformed non-ballot completion envelopes.

This module classifies completion-phase protocol defects and names the stages
that may ever be eligible for completion recovery. It performs no inference.
The classifier is pure: reasons are fixed strings and never include model text
or a rejected identifier.
"""
import json
import os
import re
import threading
import time
from pathlib import Path

MAX_COMPLETION_RECOVERIES = 1
GRANT = 'completion-recovery.json'
NON_BALLOT_STAGE = re.compile(r'(investigation|attack|challenge|review|fallback-review|nq[0-9]+-fallback-review|nq[0-9]+-deliberation)')
IDENTIFIER = re.compile(r'[0-9a-f]{64}')
MISSING = object()
ENVELOPE_REASON = 'response is not exactly one valid completion or evidence request control object'


def stage_eligible(stage):
    return isinstance(stage, str) and NON_BALLOT_STAGE.fullmatch(stage) is not None


def _defect(category, reason):
    return {'category': category, 'reason': reason}


def _parse(text, key):
    from .evidence_delivery import envelope, DeliveryError
    try:
        return envelope(text, key)
    except (DeliveryError, RecursionError, ValueError, TypeError):
        return MISSING


def classify(text, manifest_hash, page_ids):
    if not isinstance(text, str):
        return _defect('malformed-envelope', ENVELOPE_REASON)
    obj = _parse(text, 'complete')
    if obj is not MISSING:
        if not isinstance(obj, dict):
            return _defect('malformed-envelope', ENVELOPE_REASON)
        identifier = obj.get('complete')
        response = obj.get('response')
        if not isinstance(identifier, str) or IDENTIFIER.fullmatch(identifier) is None:
            return _defect('malformed-identifier', 'completion manifest identifier is not a 64-character lowercase SHA-256 hex string')
        if identifier != manifest_hash:
            return _defect('mismatched-identifier', 'completion manifest identifier differs from the delivered manifest')
        if not isinstance(response, str) or response.strip() == '':
            return _defect('empty-response', 'completion response is missing or empty')
        return None
    obj = _parse(text, 'requests')
    if obj is MISSING or not isinstance(obj, dict):
        return _defect('malformed-envelope', ENVELOPE_REASON)
    pages = obj.get('requests')
    if not isinstance(pages, list) or not 1 <= len(pages) <= 8 or any(not isinstance(page, str) for page in pages):
        return _defect('malformed-requests', 'evidence page request is not a list of 1..8 page ID strings')
    if any(page not in page_ids for page in pages):
        return _defect('unknown-page', 'evidence page request names a page that is not in the manifest')
    return None


def _read_json(path, what):
    from .evidence_delivery import DeliveryError
    try:
        return json.loads(Path(path).read_bytes().decode('utf-8', 'strict'))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise DeliveryError(what + ' is unreadable or not JSON') from exc


def _durable_write(path, raw):
    from .evidence_delivery import DeliveryError
    if isinstance(raw, str):
        raw = raw.encode('utf-8')
    path = Path(path)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        with open(tmp, 'wb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        _discard(tmp)
        raise DeliveryError('completion failure record could not be written; no authorization recorded') from exc


def failure_record(problem, manifest_hash, step):
    """The exact completion-failure.json content for a rejected final step (audit record)."""
    from .evidence_delivery import canonical, digest
    return {'version': 1, 'category': problem['category'], 'reason': problem['reason'],
            'manifest': manifest_hash, 'sequence': step['sequence'],
            'execution_dir': step['execution_dir'], 'pending_sha256': digest(canonical(step)),
            'response_sha256': step['response_sha256']}


def binding(store, directory, step, scope, identity):
    from .evidence_delivery import canonical, digest
    store, directory = Path(store), Path(directory)
    return {'version': 1, 'scope': scope, 'manifest': step['manifest'],
            'model': identity['model'], 'provider': identity['provider'],
            'failed_step': str(directory.relative_to(store)),
            'failed_execution_dir': step['execution_dir'], 'sequence': step['sequence'],
            'pending_sha256': digest(canonical(step)), 'prompt_sha256': step['prompt_sha256'],
            'response_sha256': step['response_sha256'],
            'recovery_execution_dir': step['execution_dir'] + 1}


def validate_failed(store, directory, expected_scope, *, bundle_dir=None):
    """Re-validate a blocked non-ballot final step without inference."""
    from . import delivery_integrity
    from . import evidence_bundle
    from . import evidence_delivery
    from .evidence_delivery import DeliveryError
    store, directory = Path(store), Path(directory)
    if directory.parent != store / 'steps' or re.fullmatch(r'[0-9]{6}', directory.name) is None:
        raise DeliveryError('failed step must be a numbered execution directory of this delivery store')
    if not isinstance(expected_scope, dict) or expected_scope.get('job_id') == 'standalone':
        raise DeliveryError('completion recovery requires a job-scoped delivery')
    identity = _read_json(store / 'identity.json', 'delivery identity')
    if not isinstance(identity, dict) or identity.get('scope') != expected_scope:
        raise DeliveryError('delivery identity scope does not match the expected scope')
    if not stage_eligible(expected_scope.get('stage')):
        raise DeliveryError('actual ballot or non-recoverable stage completions are not eligible')
    if (store / 'complete.json').exists():
        raise DeliveryError('completed delivery cannot receive completion recovery')
    if not directory.is_dir():
        raise DeliveryError('failed step directory is missing')
    if (directory / 'receipt.json').exists():
        raise DeliveryError('accepted step cannot receive completion recovery')
    numbered = [p.name for p in (store / 'steps').iterdir() if p.is_dir() and re.fullmatch(r'[0-9]{6}', p.name)]
    if directory.name != max(numbered):
        raise DeliveryError('only the latest failed execution is eligible')
    request = _read_json(directory / 'request.json', 'request record')
    if not isinstance(request, dict) or request.get('kind') != 'final':
        raise DeliveryError('only a non-ballot final completion step is eligible')
    step = _read_json(directory / 'pending-step.json', 'pending step')
    if (not isinstance(step, dict) or step.get('kind') != 'final' or step.get('scope') != expected_scope
            or step.get('model') != identity.get('model') or step.get('provider') != identity.get('provider')
            or step.get('manifest') != identity.get('manifest')):
        raise DeliveryError('failed step does not match the delivery identity')
    try:
        prompt = (directory / 'prompt.txt').read_bytes()
        response = (directory / 'response.txt').read_bytes()
    except OSError as exc:
        raise DeliveryError('failed step bytes are unreadable') from exc
    if (evidence_delivery.digest(prompt) != step.get('prompt_sha256')
            or evidence_delivery.digest(response) != step.get('response_sha256')):
        raise DeliveryError('failed step bytes differ from the pending record')
    invocation = _read_json(directory / 'invocation.json', 'invocation record')
    if (not isinstance(invocation, dict) or invocation.get('ok') is not True
            or invocation.get('model') != identity.get('model')):
        raise DeliveryError('failed step lacks a successful model-matching invocation')
    accepted = []
    for path in sorted((store / 'steps').glob('*')):
        if path.is_dir() and (path / 'receipt.json').exists():
            record = _read_json(path / 'receipt.json', 'accepted receipt')
            if not isinstance(record, dict):
                raise DeliveryError('accepted receipt is malformed')
            accepted.append((path, record))
    if request.get('sequence') != len(accepted) + 1 or step.get('sequence') != len(accepted) + 1:
        raise DeliveryError('failed step is not the next accepted sequence')
    if bundle_dir is None:
        candidate = store.parent / 'bundle'
        if not (candidate / 'manifest.json').exists():
            raise DeliveryError('delivery bundle not found')
        bundle_dir = candidate
    bundle_dir = Path(bundle_dir)
    try:
        manifest = evidence_bundle.load_bundle(bundle_dir, identity['manifest'], expected_scope['artifact'])
        view = None
        if (store / 'request-evidence' / 'manifest.json').exists():
            view = evidence_delivery.task_evidence(bundle_dir, manifest, store, identity['purpose'])
        active = view[1] if view else manifest
        expected_steps = [{'kind': s['kind'], 'page': s['page']} for _, s in accepted] + [{'kind': 'final', 'page': None}]
        records = [{'directory': d, 'record': s} for d, s in accepted] + [{'directory': directory, 'record': step}]
        delivery_integrity.validate_steps(bundle_dir, identity['manifest'], expected_scope, identity['model'],
                                          identity['provider'], expected_steps, records, view=view)
        text = response.decode('utf-8', 'strict')
        page_ids = {p['id'] for p in active['pages']}
    except DeliveryError:
        raise
    except (delivery_integrity.IntegrityError, OSError, KeyError, TypeError, ValueError) as exc:
        raise DeliveryError('failed completion integrity check: ' + str(exc)) from exc
    problem = classify(text, identity['manifest'], page_ids)
    if problem is None:
        raise DeliveryError('the failed step has a valid completion; nothing to recover')
    marker = directory / 'completion-failure.json'
    if marker.exists():
        record = _read_json(marker, 'completion failure record')
        if record != failure_record(problem, identity['manifest'], step):
            raise DeliveryError('completion failure record does not match the failed step')
    return step, identity, problem


def recovery_prompt(original, category, manifest_hash):
    return original + ('\n\nTRANSPORT CORRECTION: Your previous completion-phase response to the request above was rejected by the orchestrator (' + category + ') and was not accepted. It is not evidence and is not repeated here. Answer the same request again, independently. Copy the evidence manifest identifier exactly, all 64 characters: ' + manifest_hash + '. Return ONLY one JSON object: ' + json.dumps({'complete': manifest_hash, 'response': 'your full response to the task'}) + ' or, if you need original pages first, {"requests":["page ID",...]}.\n')


def check_recovery_budget(prompt):
    from . import request_context
    from .evidence_delivery import DeliveryError
    try:
        request_context.check(prompt, pending_metadata=request_context.RUNNER_RESERVE)
    except ValueError as exc:
        raise DeliveryError('completion recovery request would exceed the bounded request limit; not eligible') from exc


def load_grant(store):
    from .evidence_delivery import DeliveryError
    path = Path(store) / GRANT
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DeliveryError('completion recovery grant is unreadable') from exc
    try:
        record = json.loads(raw.decode('utf-8', 'strict'))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise DeliveryError('completion recovery grant is not valid JSON') from exc
    if not isinstance(record, dict) or record.get('version') != 1:
        raise DeliveryError('completion recovery grant is malformed')
    return record


def grant_problem(grant):
    """Return the fixed fail-closed diagnostic for an unusable grant."""
    if not isinstance(grant, dict) or grant.get('version') != 1:
        return 'completion recovery grant is unreadable or malformed; no inference; the allowance cannot be renewed'
    for key in ('sequence', 'recovery_execution_dir'):
        value = grant.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            return 'completion recovery grant is unreadable or malformed; no inference; the allowance cannot be renewed'
    if not isinstance(grant.get('failed_step'), str) or re.fullmatch(r'steps/[0-9]{6}', grant['failed_step']) is None:
        return 'completion recovery grant is unreadable or malformed; no inference; the allowance cannot be renewed'
    for key in ('manifest', 'model', 'provider', 'pending_sha256', 'prompt_sha256', 'response_sha256', 'reason'):
        if not isinstance(grant.get(key), str) or not grant[key]:
            return 'completion recovery grant is unreadable or malformed; no inference; the allowance cannot be renewed'
    if not isinstance(grant.get('scope'), dict):
        return 'completion recovery grant is unreadable or malformed; no inference; the allowance cannot be renewed'
    value = grant.get('failed_execution_dir')
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        return 'completion recovery grant is unreadable or malformed; no inference; the allowance cannot be renewed'
    authorized_at = grant.get('authorized_at')
    if not isinstance(authorized_at, (int, float)) or isinstance(authorized_at, bool):
        return 'completion recovery grant is unreadable or malformed; no inference; the allowance cannot be renewed'
    return None


def state(store, grant):
    store = Path(store)
    target = store / 'steps' / f"{grant['recovery_execution_dir']:06d}"
    if (store / 'complete.json').exists():
        return 'completed'
    if not target.exists():
        return 'authorized'
    if (target / 'receipt.json').exists():
        return 'accepted'
    if (target / 'pending-step.json').exists():
        return 'responded'
    return 'uncertain'


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_barrier(store):
    store = Path(store)
    with open(store / GRANT, 'rb') as handle:
        os.fsync(handle.fileno())
    fsync_dir(store)


def _discard(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def _not_durable():
    from .evidence_delivery import DeliveryError
    return DeliveryError('completion recovery grant was written but is not yet durable; repeat the same recover-completion command (no inference has happened)')


def _existing(store, expected, reason):
    from .evidence_delivery import DeliveryError
    record = load_grant(store)
    if record is None:
        raise DeliveryError('completion recovery grant changed during authorization; repeat the same recover-completion command')
    if {key: value for key, value in record.items() if key not in ('reason', 'authorized_at')} != expected:
        raise DeliveryError('completion recovery allowance for this delivery is already spent or bound to another failed step')
    if record.get('reason') != reason:
        raise DeliveryError('existing completion recovery authorization differs; it cannot be overwritten')
    try:
        publish_barrier(store)
    except OSError as exc:
        raise _not_durable() from exc
    return {'path': str(Path(store) / GRANT), 'reused': True, 'state': state(store, record)}


def authorize(store, directory, expected_scope, reason, *, bundle_dir=None, dry_run=False):
    """Create the single completion recovery grant for a validated blocked step; no inference.

    dry_run performs every check (full revalidation, budget, allowance) and writes nothing.
    """
    from .evidence_delivery import DeliveryError, canonical
    if not isinstance(reason, str) or not reason.strip():
        raise DeliveryError('completion recovery requires a non-empty authorization reason')
    reason = reason.strip()
    store, directory = Path(store), Path(directory)
    step, identity, problem = validate_failed(store, directory, expected_scope, bundle_dir=bundle_dir)
    try:
        original = (directory / 'prompt.txt').read_bytes().decode('utf-8', 'strict')
    except (OSError, UnicodeError) as exc:
        raise DeliveryError('failed step prompt is unreadable or not UTF-8') from exc
    from .evidence_delivery import stored_limit
    from .request_context import execution_limit
    with execution_limit(stored_limit(store)):     # the same limit the delivery's resume will apply
        check_recovery_budget(recovery_prompt(original, problem['category'], identity['manifest']))
    expected = binding(store, directory, step, expected_scope, identity)
    grant = store / GRANT
    if dry_run:
        if grant.exists():
            record = load_grant(store)
            if record is None or grant_problem(record) or any(record.get(k) != v for k, v in expected.items()):
                raise DeliveryError('the existing completion recovery grant does not match the failed execution')
            return {'eligible': True, 'authorized': True}
        if (store / 'steps' / f"{expected['recovery_execution_dir']:06d}").exists():
            raise DeliveryError('recovery execution directory already exists; uncertain state')
        return {'eligible': True}
    if grant.exists():
        return _existing(store, expected, reason)
    if (store / 'steps' / f"{expected['recovery_execution_dir']:06d}").exists():
        raise DeliveryError('recovery execution directory already exists; uncertain state')
    marker = directory / 'completion-failure.json'
    if not marker.exists():
        # validate_failed re-derived the failure from the preserved response; restore the
        # record exactly, durably, before any grant can exist (dispatch requires it).
        _durable_write(marker, canonical(failure_record(problem, identity['manifest'], step)))
    raw = canonical(dict(expected, reason=reason, authorized_at=time.time()))
    if isinstance(raw, str):
        raw = raw.encode('utf-8')
    tmp = store / f'.{GRANT}.{os.getpid()}.{threading.get_ident()}.tmp'
    try:
        with open(tmp, 'wb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, grant)
    except FileExistsError:
        _discard(tmp)
        return _existing(store, expected, reason)
    except OSError as exc:
        _discard(tmp)
        raise DeliveryError('completion recovery grant could not be written; no authorization recorded') from exc
    try:
        os.unlink(tmp)
        publish_barrier(store)
    except OSError as exc:
        raise _not_durable() from exc
    return {'path': str(grant), 'reused': False, 'state': 'authorized'}


def authorize_job(db, job, failed_step, reason, *, dry_run=False):
    """Authorize recovery only when nickquisition run will resume this stage."""
    from . import nickquisition as nq, judicial_protocol
    from .review import job_dir, job_lock
    from .evidence_delivery import DeliveryError

    if not failed_step or not reason:
        raise DeliveryError('recover-completion requires --failed-step and --reason')
    with job_lock(job['id']):
        root = job_dir(job['id']).resolve()
        directory = (root / failed_step).resolve()
        if not directory.is_relative_to(root):
            raise DeliveryError('failed step must belong to this job')
        store = directory.parent.parent
        try:
            identity = _read_json(store / 'identity.json', 'delivery identity')
            scope = identity['scope']
        except (KeyError, TypeError) as exc:
            raise DeliveryError('failed step belongs to another job or member') from exc
        if scope.get('job_id') != job['id'] or scope.get('member') not in nq.MEMBERS:
            raise DeliveryError('failed step belongs to another job or member')
        if not stage_eligible(scope.get('stage')):
            raise DeliveryError('actual ballot completions cannot use completion recovery; the ballot remains missing')

        if scope.get('round') is None:
            if nq.current_round(db, job['id']) is not None:
                raise DeliveryError('a judicial round already exists; this pre-round stage is no longer resumed by nickquisition run')
            if db.latest_ok_run(job['id'], scope['stage'], member=scope['member']) is not None:
                raise DeliveryError('this stage already completed')
        else:
            problem = revisit_problem(db, job['id'], scope)
            if problem:
                raise DeliveryError(problem)

        candidate = store.parent / 'bundle'
        bundle_dir = candidate if (candidate / 'manifest.json').exists() else None
        if bundle_dir is None and scope.get('round') is not None:
            from .judicial_evidence import bundle_row
            row = bundle_row(db, job['id'], scope['round'])
            if not row:
                raise DeliveryError('delivery bundle not found for the current judicial round')
            bundle_dir = Path(row['manifest_path']).parent
        result = authorize(store, directory, scope, reason, bundle_dir=bundle_dir, dry_run=dry_run)
        return dict(result, job_id=job['id'], failed_step=failed_step,
                    next='nicks nickquisition run ' + job['id'])


def revisit_problem(db, job_id, scope):
    """Return why a delivery stage will no longer be revisited, without inference."""
    from . import nickquisition as nq, judicial_protocol
    if scope['round'] is None:
        return ('a judicial round already exists; this pre-round stage is no longer resumed'
                if nq.current_round(db, job_id) is not None else None)
    rnd = nq.current_round(db, job_id)
    if not rnd or rnd['round'] != scope['round'] or rnd['artifact'] != scope['artifact']:
        return 'recovery requires the current immutable judicial round'
    if scope['member'] in nq.ballots(db, job_id, rnd['round']):
        return 'locked submissions cannot receive completion recovery'
    if re.fullmatch(r'nq[0-9]+-deliberation', scope['stage']) and judicial_protocol.packet_row(db, job_id, rnd['round']) is not None:
        return 'deliberations are frozen once the final peer packet exists'
    return None


def diagnose(db, job_id):
    """List incomplete blocked deliveries of a job with their state and only supported action; no inference."""
    from .review import job_dir
    from .evidence_delivery import DeliveryError
    items = []
    for blocked in sorted(job_dir(job_id).rglob('blocked.json')):
        store = blocked.parent
        if (store / 'complete.json').exists():
            continue
        try:
            record = _read_json(blocked, 'blocked record')
            scope = _read_json(store / 'identity.json', 'delivery identity')['scope']
        except (DeliveryError, KeyError, TypeError):
            continue
        if not isinstance(record, dict) or not isinstance(scope, dict):
            continue
        stage, member = scope.get('stage'), scope.get('member')
        if not isinstance(stage, str) or not isinstance(member, str):
            continue
        if db.latest_ok_run(job_id, stage, member=member) is not None:
            continue
        current, detail, action = record.get('state'), record.get('detail'), record.get('action')
        failed_step = record.get('failed_step')
        if not isinstance(current, str) or not isinstance(detail, str):
            continue
        if not isinstance(action, str) or not action:
            action = None
        grant, granted = None, False
        if (store / GRANT).exists():
            try:
                grant = load_grant(store)
                problem = grant_problem(grant)
                if problem:
                    current, detail, action = ('ineligible',
                        problem, None)
                else:
                    granted = True
            except Exception:
                current, detail, action = ('ineligible',
                    'completion recovery grant is unreadable or malformed; no inference; the allowance cannot be renewed', None)
        recorded_at = record.get('recorded_at')
        authorized_at = grant.get('authorized_at') if granted else None
        if (granted and isinstance(recorded_at, (int, float)) and isinstance(authorized_at, (int, float))
                and recorded_at < authorized_at):
            try:
                recovery_state = state(store, grant)
            except Exception:
                recovery_state = 'uncertain'
            if recovery_state == 'authorized':
                current = 'authorized'
                detail = 'completion recovery is authorized; the next run dispatches the single recovery invocation'
                action = 'nicks nickquisition run ' + job_id
            elif recovery_state == 'responded':
                current = 'authorized'
                detail = 'the completion recovery result is saved; the next run validates it without new inference'
                action = 'nicks nickquisition run ' + job_id
            elif recovery_state == 'accepted':
                current = 'authorized'
                detail = 'the completion recovery result was accepted; the next run continues this delivery without repeating it'
                action = 'nicks nickquisition run ' + job_id
            elif recovery_state == 'uncertain':
                current = 'uncertain'
                detail = 'completion recovery execution was interrupted after dispatch; its result is uncertain; no duplicate inference; the recovery allowance is spent'
                action = None
        if action:
            try:
                problem = revisit_problem(db, job_id, scope)
                if problem:
                    current, detail, action = 'ineligible', problem, None
            except Exception:
                action = None
                detail += '; eligibility could not be re-checked'
        if action and ('recover-completion' in action or granted):
            # Re-run every authorization check (revalidation, budget, allowance, and an existing
            # grant's binding) without writing anything, so an advertised command can succeed.
            try:
                authorize_job(db, {'id': job_id}, failed_step, 'diagnostic eligibility check', dry_run=True)
            except DeliveryError as exc:
                prefix = ('the authorized completion recovery cannot proceed: ' if granted
                          else 'completion recovery is no longer possible: ')
                current, detail, action = 'ineligible', prefix + str(exc), None
            except Exception:
                action = None
                detail += '; eligibility could not be re-checked'
        items.append({'member': member, 'stage': stage, 'state': current,
                      'failed_step': failed_step if isinstance(failed_step, str) else None,
                      'detail': detail, 'action': action})
    return sorted(items, key=lambda item: (item['member'], item['stage'], item['failed_step'] or ''))


def describe(item):
    tail = f". Next: {item['action']}" if item['action'] else '. Resume cannot make progress for this delivery.'
    return f"BLOCKED DELIVERY: {item['member']} {item['stage']} — {item['state']}: {item['detail']}" + tail
