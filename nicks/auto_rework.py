"""One durable judicial correction, using the existing task/review/judgment engines.

The reservation belongs to the plan, not a process or review round. No new plan,
requirement, task ID, or attempt budget is manufactured by a correction.
"""
from copy import deepcopy
import json
from pathlib import Path
import time

from . import dev, nickquisition as nq, rework
from .evidence_delivery import save


def metadata(db, plan, task_id):
    return {'plan': plan['id'], 'task': task_id, 'request': plan['request'],
            'manifest': plan['manifest'],
            'specs': {t['task_id']: t['spec'] for t in db.dev_tasks(plan['id'])}}


def check_progress(plan):
    ledger = plan.get('detail', {}).get('automatic_rework', {})
    if ledger.get('blocked'):
        raise dev.DevError(ledger['blocked'])
    cycle = ledger.get('cycle') or {}
    if cycle and cycle.get('status') != 'approved':
        raise dev.DevError('judicial correction pending; resume `nicks nickquisition run '
                           + cycle['contract']['parent']['job'] + '`; ' + cycle.get('reason', ''))


def _save(db, plan_id, ledger):
    plan = db.dev_plan(plan_id)
    db.set_dev_plan(plan_id, detail=dict(plan['detail'], automatic_rework=ledger))


def _task(db, plan_id, task_id):
    return next(t for t in db.dev_tasks(plan_id) if t['task_id'] == task_id)


def _unchanged(db, plan, frozen):
    if metadata(db, plan, frozen['task']) != frozen:
        raise dev.DevError('reviewed requirements changed; automatic rework cannot broaden the frozen task')


def _block(db, plan_id, ledger, job_id, reason):
    ledger['blocked'] = reason + '; user intervention required'
    _save(db, plan_id, ledger)
    return {'status': 'intervention', 'reason': ledger['blocked'], 'job': job_id}


def after_verdict(db, settings, job_id, log=dev._log):
    """Called by mutating judicial CLI commands; read-only verdict/show never dispatch.

    Return only public status and IDs. A failure to deliver or verify a verdict
    never reserves an allowance. An interrupted reserved cycle resumes in place.
    """
    job = db.get_job(job_id)
    frozen = job['params'].get('development')
    if not frozen:
        return None  # legacy/unbound jobs cannot safely identify a correction target
    plan = db.dev_plan(frozen['plan'])
    with dev.plan_lock(plan):
        plan = db.dev_plan(plan['id'])
        ledger = deepcopy(plan['detail'].get('automatic_rework') or
                          {'limit': settings.dev_auto_rework_limit, 'used': 0})
        _save(db, plan['id'], ledger)  # pin legacy allowance, including zero
        if ledger.get('blocked'):
            return {'status': 'intervention', 'reason': ledger['blocked'], 'job': job_id}
        cycle = ledger.get('cycle')
        if cycle and job_id in (cycle['contract']['parent']['job'], cycle['job']):
            if cycle['status'] in ('approved', 'intervention'):
                if cycle['status'] == 'approved':
                    _approved(db, plan['id'], cycle)
                elif cycle.get('verdict') in ('REJECTED', 'BLOCKED'):
                    _conclude(db, plan['id'], cycle)
                return _public(cycle)
        else:
            verdict = nq.verify(db, job_id)
            if verdict['verdict'] != 'REJECTED':
                return None
            verdict, blockers, report = rework.rejection(db, job_id)
            if ledger['used'] >= ledger['limit']:
                return _block(db, plan['id'], ledger, job_id, 'automatic rework allowance exhausted or disabled')
            try:
                _unchanged(db, plan, frozen)
            except dev.DevError as exc:
                return _block(db, plan['id'], ledger, job_id, str(exc))
            tasks = [t for t in db.dev_tasks(plan['id']) if t['status'] != 'superseded']
            tid = frozen['task'] or (tasks[0]['task_id'] if len(tasks) == 1 else None)
            if tid is None:
                return _block(db, plan['id'], ledger, job_id, 'whole-plan rejection has no single frozen task target')
            task = _task(db, plan['id'], tid)
            snap = job['snapshot']
            if task['status'] != 'verified' or plan.get('head') != snap['head_commit']:
                return _block(db, plan['id'], ledger, job_id, 'rejected task is stale or unverified')
            gd, _, head = dev.ensure_state(db, plan)
            if dev.g(gd, None, 'rev-parse', head+'^{tree}').strip() != snap['head_tree']:
                return _block(db, plan['id'], ledger, job_id, 'rejected candidate tree differs from the canonical task')
            from .review import new_job_id
            limits = {k: getattr(settings, k) for k in (
                'dev_max_attempts', 'dev_max_impl_failures', 'dev_max_repairs',
                'dev_max_timeouts', 'dev_max_integration_retries')}
            contract = {'id': rework.digest([plan['id'], job_id, verdict['artifact']])[:24],
                        'parent': {'job': job_id, 'head': head, 'tree': snap['head_tree'],
                                   'artifact': verdict['artifact'], 'round': verdict['round']},
                        'blockers': blockers, 'previous_verdict': report, 'frozen': frozen,
                        'original_task': task, 'original_attempts': db.dev_attempts(plan['id'], tid),
                        'obligations': list(frozen['specs'].values()), 'limits': limits,
                        'deadline': min(time.time()+3600, (plan['detail'].get('rework') or {}).get('deadline', float('inf'))),
                        'test_cmd': json.loads(nq.current_round(db, job_id)['gates'] or '{}').get('command')}
            cycle = {'contract': contract, 'sha256': rework.digest(contract), 'job': new_job_id(),
                     'status': 'reserved', 'task': tid}
            ledger.update(used=ledger['used']+1, cycle=cycle)
            # Reservation and runnable state change together, before inference.
            with db.tx():
                _save(db, plan['id'], ledger)
                db.set_dev_task(plan['id'], tid, 'pending', 'one reserved automatic judicial correction')
            dev._event(plan, 'automatic-rework-reserved', task=tid, parent=job_id, job=cycle['job'])
        try:
            _resume(db, settings, plan['id'], ledger, log)
        except (Exception, KeyboardInterrupt) as exc:
            if isinstance(exc, Exception) and cycle['status'] == 'approved':
                cycle['status'] = 'judging'
            cycle['reason'] = f'{type(exc).__name__}: {exc}'
            _save(db, plan['id'], ledger)
            if isinstance(exc, KeyboardInterrupt):
                raise
            log('automatic rework paused: ' + cycle['reason'])
        return _public(cycle)


def _public(cycle):
    return {k: cycle[k] for k in ('status', 'job', 'task', 'reason', 'verdict') if k in cycle}


def _stop(db, plan_id, ledger, reason):
    ledger['cycle'].update(status='intervention', reason=reason + '; user intervention required')
    _save(db, plan_id, ledger)


def _approved(db, plan_id, cycle):
    """Recover a crash between approval and final-plan conclusion without inference."""
    c = cycle['contract']
    job = db.get_job(cycle['job'])
    if rework.digest(c) != cycle['sha256'] or job['params'].get('rework') != c:
        raise dev.DevError('saved correction contract integrity failure')
    verdict = nq.verify(db, cycle['job'])
    if (verdict['verdict'] != 'APPROVED' or verdict['integrity'] != 'ok'
            or verdict['delivery_integrity'] != 'ok'
            or not nq.publication_ready(db, cycle['job'], verdict['round'])):
        raise dev.DevError('saved correction approval no longer verifies')
    _conclude(db, plan_id, cycle)


def _conclude(db, plan_id, cycle):
    if cycle['contract']['frozen']['task'] is None:
        verdict = nq.verify(db, cycle['job'])
        if (verdict['verdict'] != cycle['verdict'] or verdict['integrity'] != 'ok'
                or verdict['delivery_integrity'] != 'ok'
                or not nq.publication_ready(db, cycle['job'], verdict['round'])):
            raise dev.DevError('saved final correction verdict no longer verifies')
        plan = db.dev_plan(plan_id)
        if plan['head'] != cycle['head']:
            raise dev.DevError('final correction approval is stale for this plan')
        if plan['status'] != dev.VERDICT_STATUS[cycle['verdict']] or plan['review_job'] != cycle['job']:
            db.set_dev_plan(plan_id, review_job=cycle['job'])
            dev.conclude(db, plan_id)


def _resume(db, settings, plan_id, ledger, log):
    cycle, plan = ledger['cycle'], db.dev_plan(plan_id)
    c = cycle['contract']
    if rework.digest(c) != cycle['sha256']:
        raise dev.DevError('automatic correction contract integrity failure')
    _unchanged(db, plan, c['frozen'])
    v, blockers, report = rework.rejection(db, c['parent']['job'], c['parent']['round'])
    if (v['artifact'] != c['parent']['artifact'] or blockers != c['blockers'] or report != c['previous_verdict']):
        raise dev.DevError('original rejection evidence changed')
    if time.time() >= c['deadline']:
        return _stop(db, plan_id, ledger, 'automatic correction deadline exhausted')
    from .policy import restore
    s = restore(deepcopy(settings), plan['detail'].get('execution_policy'))
    for key, value in c['limits'].items():
        setattr(s, key, min(getattr(s, key), value))
    dev.recover(db, plan_id, log)
    task = _task(db, plan_id, cycle['task'])
    if task['status'] == 'pending':
        if plan['head'] != c['parent']['head']:
            raise dev.DevError('canonical head changed before correction')
        attempts = db.dev_attempts(plan_id, cycle['task'])
        old = {a['id'] for a in c['original_attempts']}
        used = sum(a['id'] not in old and a['engine'] != 'integration' for a in attempts)
        s.dev_max_attempts = max(0, s.dev_max_attempts-used)
        if not s.dev_max_attempts:
            return _stop(db, plan_id, ledger, 'correction worker attempt allowance exhausted')
        if sum(a['failure_kind'] == 'timeout' for a in attempts) >= s.dev_max_timeouts:
            return _stop(db, plan_id, ledger, 'original worker timeout budget exhausted')
        if not dev.bwrap_path() or not s.sandbox:
            raise dev.DevError('automatic correction requires the development sandbox')
        why = dev.critic_pending(plan) or dev.debate_pending_(plan) or dev.adversarial_pending(plan)
        if why:
            raise dev.DevError(why)
        pool = dev.WorkerPool(db, s, log)
        pool.require()
        if s.dev_preflight and not dev.preflight_gate(db, s, plan, task, plan['head'], log):
            return _stop(db, plan_id, ledger, 'frozen verification failed preflight')
        work = deepcopy(task)
        work['spec']['context'] = (work['spec'].get('context', '') + '\n' + rework.brief(c)
                                  + '\nFrozen task requirements and reviewed candidate:\n'
                                  + json.dumps(c['frozen'], ensure_ascii=False)
                                  + '\nCorrect only these findings within the original scope. Preserve all requirements.')
        cycle['status'] = 'implementing'
        _save(db, plan_id, ledger)
        dev._execute(db, s, plan, work, pool, log, c['deadline'], c['parent']['head'])
        task = _task(db, plan_id, cycle['task'])
    if task['status'] == 'implemented':
        dev.integrate_task(db, s, plan, task, log)
        task = _task(db, plan_id, cycle['task'])
    if task['status'] != 'verified':
        if task['status'] not in ('pending', 'running'):
            return _stop(db, plan_id, ledger, 'correction stopped: ' + str(task['reason']))
        cycle.update(status='implementing', reason=task['reason'] or 'resume the reserved correction')
        _save(db, plan_id, ledger)
        return
    plan = db.dev_plan(plan_id)
    gd, wt, head = dev.ensure_state(db, plan)
    if head == c['parent']['head'] or dev.g(gd, None, 'rev-parse', head+'^{tree}').strip() == c['parent']['tree']:
        return _stop(db, plan_id, ledger, 'correction did not produce a distinct candidate')
    if cycle.get('head') and cycle['head'] != head:
        raise dev.DevError('correction candidate changed after review')
    cycle['head'] = head
    _save(db, plan_id, ledger)
    folder = Path(plan['dir']) / 'automatic-rework' / c['id']
    if 'verification' not in cycle:
        commands = dev._dedupe([cmd for t in db.dev_tasks(plan_id) if t['status'] == 'verified'
                               for cmd in t['spec']['verify']] + plan['detail'].get('green', {}).get('commands', [])
                              + ([c['test_cmd']] if c['test_cmd'] else []))
        # A final plan review retains the full final integration/holdout gate.
        if c['frozen']['task'] is None:
            result = dev._verify_integration(db, s, plan, extra_commands=[c['test_cmd']] if c['test_cmd'] else [])
            verification = dev.review_verification(db, db.dev_plan(plan_id), head)
        else:
            result = dev.verify(gd, folder / ('verify-' + str(time.time_ns())), commands,
                                rework.limit(c, s.dev_verify_timeout), keep_going=True)
            runs = [{**r, 'integrity': 'verified', 'full_log': Path(r['log']).read_text(),
                     'delivered_sha256': r['log_sha256']} for r in result['runs']]
            verification = {'reviewed_head': head, 'integration': {
                'head': head, 'tree': dev.g(gd, None, 'rev-parse', head+'^{tree}').strip(),
                'passed': result['passed'], 'runs': runs}}
        if not result['passed']:
            return _stop(db, plan_id, ledger, 'corrected candidate failed required verification')
        cycle['verification'] = verification
        _save(db, plan_id, ledger)
    cycle['status'] = 'reviewing'
    _save(db, plan_id, ledger)
    _review(db, s, plan, cycle, wt, log)
    job = db.get_job(cycle['job'])
    if len(db.slots(job['id'])) != 3 or any(t['status'] != 'done' for t in db.slots(job['id'])):
        cycle['reason'] = 'three independent blind reviews incomplete; resume this correction'
        _save(db, plan_id, ledger)
        return
    _reconcile(db, s, job, c, folder)
    nq.require_council(db, job['id'])
    cycle['status'] = 'judging'
    _save(db, plan_id, ledger)
    _judge(db, s, job, c, log)
    v = nq.verify(db, job['id'])
    if (v['integrity'] != 'ok' or v['delivery_integrity'] != 'ok'
            or not nq.publication_ready(db, job['id'], v['round'])):
        cycle['reason'] = 'correction judgment incomplete; resume existing judicial recovery'
    elif v['verdict'] == 'APPROVED':
        cycle.update(status='approved', verdict='APPROVED',
                     reason='verified correction approved; normal development may continue')
    elif v['verdict'] in ('REJECTED', 'BLOCKED'):
        cycle['verdict'] = v['verdict']
        _stop(db, plan_id, ledger, 'correction verdict ' + v['verdict'] + '; no second automatic correction')
        _conclude(db, plan_id, cycle)
        return
    else:
        cycle['reason'] = 'correction judgment incomplete; resume existing judicial recovery'
    _save(db, plan_id, ledger)
    if cycle['status'] == 'approved':
        _approved(db, plan_id, cycle)


def _review(db, settings, plan, cycle, wt, log):
    from .cli import _dev_council
    from .review import ReviewExecutor, build_prompt, create_job, job_dir
    from .snapshot import capture, make_writable
    import shutil
    job_id, c = cycle['job'], cycle['contract']
    if db.get_job(job_id) and all(s['status'] == 'done' for s in db.slots(job_id)):
        return  # require_council below verifies their bytes; no capacity needed for completed slots
    kinds, routes, runner = _dev_council(settings)
    settings.nicks = settings.min_nicks = 3
    if not db.get_job(job_id):
        jd = job_dir(job_id)
        if jd.exists():  # interrupted snapshot capture, before any inference or job registration
            make_writable(jd)
            shutil.rmtree(jd)
        snap = capture(str(wt), jd, base=c['parent']['head'], head=cycle['head'], merge_base=False,
                       max_diff_bytes=settings.max_diff_bytes)
        brief = rework.brief(c) + '\nFrozen requirements:\n' + json.dumps(c['frozen'], ensure_ascii=False)
        prompt = build_prompt(snap, Path(snap['diff_path']).read_text(), brief,
                              inline_limit=settings.council_inline_bytes,
                              context_bytes=settings.review_context_bytes, context_file_bytes=settings.review_context_file_bytes)
        from .evidence_delivery import budget
        budget(prompt)
        create_job(db, snap, prompt, settings, {'brief': brief, 'slot_kinds': kinds, 'strict_composition': True,
                   'hybrid': True, 'rework': c, 'development': c['frozen'],
                   'development_verification': cycle['verification']}, job_id=job_id)
    ReviewExecutor(db, settings, routes, runner, log=log).run(job_id)


def _reconcile(db, settings, job, c, folder):
    from . import consensus, evil
    from .policy import RoleRunner
    if db.latest_decision(job['id'], 'good', 'provisional'):
        return
    out = folder / 'reconciliation'
    record = out / 'result.json'
    if record.exists():
        rec = json.loads(record.read_text())
    else:
        if (out / 'started.json').exists():
            raise dev.DevError('reconciliation interrupted; original response retained for manual recovery')
        prompt = ('Reconcile every independent review against the frozen requirements and source. Preserve '
                  'attribution and dissent, explain closure or continued failure for EVERY inherited blocker ID. '
                  'Return an explicit Decision: approve, request-changes, or needs-investigation with reasons. '
                  'No further automatic implementation is allowed; unresolved findings go to the independent '
                  'Delta Nickquisition. Do not invent consensus or cast a judicial ballot.\n'
                  + rework.packet(job) + '\nFrozen requirements:\n' + json.dumps(c['frozen'])
                  + '\n\n' + '\n\n'.join(f'Nick {label}, verbatim:\n{text}'
                                          for label, _, text in evil.council_responses(db, job['id'])))
        from .evidence_delivery import budget
        budget(prompt)
        save(out / 'started.json', {'at': time.time(), 'prompt_sha256': dev._sha(prompt)})
        result = RoleRunner(db, settings, 'architect').run(prompt, Path(job['snapshot']['snapshot_dir']), out,
                                                         rework.limit(c, settings.dev_critic_timeout))
        path = out / 'last-message.txt'
        if not path.exists():
            path = out / 'response.txt'
        rec = {'ok': result.ok, 'error': result.error, 'response': str(path),
               'sha256': dev._sha(path.read_bytes()) if path.exists() else None}
        save(record, rec)
    if not rec['ok']:
        raise dev.DevError('reconciliation unavailable: ' + str(rec['error']))
    raw = Path(rec['response']).read_bytes()
    if dev._sha(raw) != rec['sha256']:
        raise dev.DevError('reconciliation response integrity failure')
    text = raw.decode()
    decision = consensus.record_response(out / 'decisions', text)['decision']
    evil.record_decision(db, job['id'], 'provisional', decision, text)


def _judge(db, settings, job, c, log):
    from .cli import _neutral_runners
    from .policy import RoleRunner
    runners = {'good': RoleRunner(db, settings, 'good'), 'evil': RoleRunner(db, settings, 'evil'),
               **_neutral_runners(settings)}
    return nq.run_independent(db, job['id'], settings, runners, test_cmd=c['test_cmd'], log=log)
