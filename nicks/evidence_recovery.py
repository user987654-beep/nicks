"""Explicit, single-use recovery grants for exact rejected evidence page outputs.

No inference or receipt acceptance happens here. Automatic allowances stay spent.
The normal delivery path revalidates the full evidence chain before consuming a grant.
"""
import json
import re
import time
from pathlib import Path

from .evidence_delivery import DeliveryError, canonical, digest, save


def _binding(store, directory, step, scope):
    return {'version': 1, 'scope': scope, 'manifest': step['manifest'],
            'failed_step': str(directory.relative_to(store)), 'page': step['page'],
            'sequence': step['sequence'], 'pending_sha256': digest(canonical(step)),
            'response_sha256': step['response_sha256']}


def granted_retry(store, directory, step, scope):
    """Find an unspent exact grant; never create or renew authorization."""
    grant = store / 'page-retry-grants' / (directory.name + '.json')
    used = grant.with_suffix('.used.json')
    if not grant.exists() or used.exists():
        raise DeliveryError('automatic acknowledgment retry allowance exhausted; original responses preserved')
    record = json.loads(grant.read_text())
    expected = _binding(store, directory, step, scope)
    if not isinstance(record, dict) or any(record.get(k) != v for k, v in expected.items()):
        raise DeliveryError('page retry grant does not match the failed execution')
    return used


def authorize(store, directory, expected_scope, reason):
    """Called under the job lock for a specific user-authorized failed step."""
    store, directory = Path(store), Path(directory)
    if (directory.parent != store / 'steps' or not re.fullmatch(r'[0-9]{6}', directory.name)
            or not reason.strip()):
        raise DeliveryError('specify an exact failed page step and authorization reason')
    identity = json.loads((store / 'identity.json').read_text())
    step = json.loads((directory / 'pending-step.json').read_text())
    if identity.get('scope') != expected_scope or step.get('scope') != expected_scope or step.get('kind') != 'page':
        raise DeliveryError('retry scope mismatch or not a page response')
    if step['manifest'] != identity['manifest'] or step['model'] != identity['model'] or step['provider'] != identity['provider']:
        raise DeliveryError('failed page identity mismatch')
    for name, field in [('prompt.txt', 'prompt_sha256'), ('response.txt', 'response_sha256')]:
        if digest((directory / name).read_bytes()) != step[field]:
            raise DeliveryError('failed page bytes changed')
    invocation = json.loads((directory / 'invocation.json').read_text())
    if not isinstance(invocation, dict) or invocation.get('ok') is not True or invocation.get('model') != identity['model']:
        raise DeliveryError('failed page lacks a successful model-matching invocation')
    grant = store / 'page-retry-grants' / (directory.name + '.json')
    expected = _binding(store, directory, step, expected_scope)
    if grant.exists():
        record = json.loads(grant.read_text())
        if any(record.get(k) != v for k, v in expected.items()) or record.get('reason') != reason:
            raise DeliveryError('existing authorization differs; it cannot be overwritten')
        return dict(path=str(grant), reused=True, used=grant.with_suffix('.used.json').exists())
    if (store / 'complete.json').exists() or (directory / 'receipt.json').exists():
        raise DeliveryError('accepted or completed evidence cannot receive a retry grant')
    if directory != max((store / 'steps').glob('[0-9]' * 6)):
        raise DeliveryError('only the latest failed execution can receive a new retry grant')
    failure = json.loads((directory / 'protocol-failure.json').read_text())
    if any(failure.get(k) != step[k] for k in ('page', 'manifest', 'response_sha256')):
        raise DeliveryError('failed page protocol record mismatch')
    automatic = json.loads((store / 'ack-retry.json').read_text())
    if automatic.get('scope') != expected_scope or automatic.get('used') != 1:
        raise DeliveryError('use the existing automatic acknowledgment allowance first')
    save(grant, dict(expected, reason=reason, authorized_at=time.time()))
    return dict(path=str(grant), reused=False, used=False)


def authorize_job_page(db, job, failed_step, reason):
    from . import nickquisition as nq
    from .review import job_dir, job_lock
    if not failed_step or not reason:
        raise DeliveryError('retry-page requires --failed-step and --reason')
    with job_lock(job['id']):
        root = job_dir(job['id']).resolve()
        directory = (root / failed_step).resolve()
        if not directory.is_relative_to(root):
            raise DeliveryError('failed step must belong to this job')
        store = directory.parent.parent
        scope = json.loads((store / 'identity.json').read_text())['scope']
        if scope['job_id'] != job['id'] or scope['member'] not in nq.MEMBERS:
            raise DeliveryError('failed step belongs to another job or member')
        rnd = nq.current_round(db, job['id'])
        if not rnd or scope['round'] != rnd['round'] or scope['artifact'] != rnd['artifact']:
            raise DeliveryError('retry requires the current immutable judicial round')
        if scope['member'] in nq.ballots(db, job['id'], rnd['round']):
            raise DeliveryError('locked submissions cannot receive retry grants')
        if scope['stage'] not in (f"nq{rnd['round']}-vote", f"nq{rnd['round']}-deliberation"):
            raise DeliveryError('retry-page supports current judicial delivery stages only')
        return authorize(store, directory, scope, reason)
