"""One durable correction per task review or final plan review scope.

Task corrections use the existing task engine. Final corrections use the native
whole-plan child delivery, retaining the rejected parent and all its requirements.
"""
from copy import deepcopy
import json
from pathlib import Path
import time

from . import dev, nickquisition as nq, rework
from .evidence_delivery import save


def metadata(db, plan, task_id):
    from . import intake
    result = {'plan': plan['id'], 'task': task_id, 'request': plan['request'],
              'manifest': plan['manifest'],
              'specs': {t['task_id']: t['spec'] for t in db.dev_tasks(plan['id'])}}
    detail = plan.get('detail') or {}
    accepted = detail.get('intake')
    if accepted:
        try:
            text = intake.specification(dict(accepted, status='accepted'), plan['request'])
        except (ValueError, OSError) as exc:
            raise dev.DevError('approved specification cannot be verified: ' + str(exc)) from exc
        result['approved_specification'] = {
            'text': text,
            'sha256': accepted['spec_id']}
    else:
        inherited = (detail.get('rework') or {}).get('original_requirements', {}).get('approved_specification')
        if inherited is not None:
            if (not isinstance(inherited, dict) or not isinstance(inherited.get('text'), str)
                    or intake.digest(inherited['text'].encode('utf-8')) != inherited.get('sha256')):
                raise dev.DevError('inherited approved specification identity mismatch')
            result['approved_specification'] = deepcopy(inherited)
    return result


def scope_key(task_id):
    return 'final' if task_id is None else 'task:' + task_id


def accounting(plan, default_limit=1):
    """Read/migrate the original plan-wide ledger without replenishing its cycle."""
    old = deepcopy(plan.get('detail', {}).get('automatic_rework') or
                   {'limit': default_limit, 'used': 0})
    if old.get('version') == 2:
        return old
    result = {'version': 2, 'limit': old['limit'], 'scopes': {}, 'legacy': old}
    if old.get('cycle'):
        key = scope_key(old['cycle']['contract']['frozen']['task'])
        result['scopes'][key] = dict(old, scope=key)
    elif old.get('used') or old.get('blocked'):
        # A legacy refusal without a cycle did not record its review scope. Keep
        # real consumed allowances/refusals conservative. The former multi-task
        # exclusion consumed nothing and is precisely the eligibility bug fixed here.
        if not (old.get('used', 0) == 0 and
                (old.get('blocked') or '').startswith('whole-plan rejection has no single frozen task target')):
            result['legacy_blocked'] = old.get('blocked') or 'legacy automatic rework allowance exhausted'
    return result


def pending_cycle(plan):
    return next((entry['cycle'] for entry in accounting(plan)['scopes'].values()
                 if entry.get('cycle', {}).get('status') not in (None, 'approved')), None)


def check_progress(plan):
    ledger = accounting(plan)
    if ledger.get('legacy_blocked'):
        raise dev.DevError(ledger['legacy_blocked'])
    for entry in ledger['scopes'].values():
        if entry.get('blocked'):
            raise dev.DevError(entry['blocked'])
    cycle = pending_cycle(plan)
    if cycle:
        raise dev.DevError('judicial correction pending; resume `nicks nickquisition run '
                           + cycle['contract']['parent']['job'] + '`; ' + cycle.get('reason', ''))


def _save(db, plan_id, ledger):
    plan = db.dev_plan(plan_id)
    root = accounting(plan, ledger['limit'])
    root['scopes'][ledger['scope']] = deepcopy(ledger)
    db.set_dev_plan(plan_id, detail=dict(plan['detail'], automatic_rework=root))


def _task(db, plan_id, task_id):
    return next(t for t in db.dev_tasks(plan_id) if t['task_id'] == task_id)


def _unchanged(db, plan, frozen):
    current = metadata(db, plan, frozen['task'])
    # Older jobs did not freeze intake. Keep their existing sealed contracts
    # resumable, while still validating any accepted document that exists now.
    if 'approved_specification' not in frozen:
        current.pop('approved_specification', None)
    if current != frozen:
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
        root = accounting(plan, settings.dev_auto_rework_limit)
        if root.get('legacy_blocked'):
            return {'status': 'intervention', 'reason': root['legacy_blocked'], 'job': job_id}
        key = scope_key(frozen['task'])
        ledger = deepcopy(root['scopes'].get(key) or {'scope': key, 'limit': root['limit'], 'used': 0})
        _save(db, plan['id'], ledger)  # pin legacy allowance, including zero
        if ledger.get('blocked'):
            return {'status': 'intervention', 'reason': ledger['blocked'], 'job': job_id}
        cycle = ledger.get('cycle')
        if cycle and job_id in (cycle['contract']['parent']['job'], cycle['job']):
            if cycle['status'] in ('approved', 'intervention'):
                if cycle.get('kind') == 'plan':
                    _resume_plan(db, settings, plan['id'], ledger, log)
                    return _public(cycle)
                if cycle['status'] == 'approved':
                    _approved(db, plan['id'], cycle)
                elif cycle.get('verdict') in ('REJECTED', 'BLOCKED'):
                    _conclude(db, plan['id'], cycle)
                return _public(cycle)
        else:
            verdict = nq.verify(db, job_id)
            if verdict['verdict'] != 'REJECTED':
                return None
            pending = pending_cycle(plan)
            if pending:
                return _public(pending)  # finish the already reserved correction before another scope
            verdict, blockers, report = rework.rejection(db, job_id)
            if ledger['used'] >= ledger['limit']:
                return _block(db, plan['id'], ledger, job_id, 'automatic rework allowance exhausted or disabled')
            try:
                _unchanged(db, plan, frozen)
                # Upgrade only a NEW reservation. Existing contracts and review
                # receipts remain byte-identical across resume.
                frozen = metadata(db, plan, frozen['task'])
            except dev.DevError as exc:
                return _block(db, plan['id'], ledger, job_id, str(exc))
            tasks = [t for t in db.dev_tasks(plan['id']) if t['status'] != 'superseded']
            tid = frozen['task']
            task = _task(db, plan['id'], tid) if tid is not None else None
            snap = job['snapshot']
            if (not tasks or any(t['status'] != 'verified' for t in ([task] if task else tasks))
                    or plan.get('head') != snap['head_commit']):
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
            cycle = {'contract': contract, 'sha256': rework.digest(contract), 'job': new_job_id() if task else None,
                     'status': 'reserved', 'task': tid}
            if task is None:
                # The native whole-plan workflow owns decomposition and integration
                # of the successor. Never disguise this rejection as one task.
                cycle['kind'] = 'plan'
            ledger.update(used=ledger['used']+1, cycle=cycle)
            # Reservation and runnable state change together, before inference.
            with db.tx():
                _save(db, plan['id'], ledger)
                if task is not None:
                    db.set_dev_task(plan['id'], tid, 'pending', 'one reserved automatic judicial correction')
            dev._event(plan, 'automatic-rework-reserved', task=tid, parent=job_id, job=cycle['job'])
        try:
            if cycle.get('kind') == 'plan':
                _resume_plan(db, settings, plan['id'], ledger, log)
            else:
                _resume(db, settings, plan['id'], ledger, log)
        except (Exception, KeyboardInterrupt) as exc:
            if isinstance(exc, rework.RecoveryBlocked):
                _stop(db, plan['id'], ledger, str(exc))
                return _public(cycle)
            if isinstance(exc, Exception) and cycle['status'] == 'approved':
                cycle['status'] = 'judging'
            cycle['reason'] = f'{type(exc).__name__}: {exc}'
            _save(db, plan['id'], ledger)
            if isinstance(exc, KeyboardInterrupt):
                raise
            log('automatic rework paused: ' + cycle['reason'])
        return _public(cycle)


def _public(cycle):
    keys = ('status', 'job', 'task', 'reason', 'verdict')
    if cycle.get('kind') == 'plan':
        keys += ('plan', 'engine_state', 'head')
    return {k: cycle[k] for k in keys if k in cycle}


def _resume_plan(db, settings, plan_id, ledger, log):
    """Follow the native successor through full integration and final Delta review."""
    cycle, plan = ledger['cycle'], db.dev_plan(plan_id)
    c = cycle['contract']
    if rework.digest(c) != cycle['sha256']:
        raise dev.DevError('automatic correction contract integrity failure')
    _unchanged(db, plan, c['frozen'])
    v, blockers, report = rework.rejection(db, c['parent']['job'], c['parent']['round'])
    if (v['artifact'] != c['parent']['artifact'] or blockers != c['blockers'] or report != c['previous_verdict']):
        raise dev.DevError('original rejection evidence changed')
    if plan['review_job'] != c['parent']['job'] or plan['head'] != c['parent']['head']:
        raise dev.DevError('final rework parent no longer matches the reviewed plan')
    if plan['status'] != 'rejected':
        dev.conclude(db, plan_id)  # the native whole-plan entry point requires a concluded parent
    from .policy import restore
    s = restore(deepcopy(settings), plan['detail'].get('execution_policy'))
    for key, value in c['limits'].items():
        setattr(s, key, min(getattr(s, key), value))
    if cycle['status'] == 'intervention' and not cycle.get('verdict'):
        return
    if cycle.get('child_contract'):
        ref = cycle['child_contract']
        child_contract = json.loads(Path(ref['path']).read_text())
        if rework.digest(child_contract) != ref['sha256']:
            raise dev.DevError('saved whole-plan rework contract changed')
        if cycle.get('engine_state') and (Path(cycle['engine_state']) / 'nicks.db').is_file():
            result = rework.child_result(cycle['engine_state'], child_contract)
            if result['complete_workflow']:
                return _adopt_plan_result(db, plan_id, ledger, result)
            if result.get('ready_to_conclude'):
                # No inference remains. Finalize native bookkeeping even if the
                # original inference deadline elapsed while the caller was down.
                result = rework.resume_delivery(cycle['engine_state'], ref, 60)
                if result['complete_workflow']:
                    return _adopt_plan_result(db, plan_id, ledger, result)
        if cycle['status'] == 'intervention':
            return  # an exhausted cycle never reserves another delivery
    if time.time() >= c['deadline']:
        return _stop(db, plan_id, ledger, 'automatic correction deadline exhausted')
    child_contract, ref = rework.prepare(db, s, plan_id, c['parent']['job'], 3600, automatic=c['id'])
    from .architect import delivery_location
    _, _, host = delivery_location(child_contract['repository'], rework.delivery_request(child_contract))
    cycle.update(child_contract=ref, engine_state=str(host / 'engine'), status='delivering')
    _save(db, plan_id, ledger)
    result = rework.deliver(db, s, plan_id, c['parent']['job'], 3600, automatic=c['id'])
    if result.get('engine_state'):
        cycle['engine_state'] = result['engine_state']
        _save(db, plan_id, ledger)  # durable successor before adopting its verified outcome
        result.update(rework.child_result(result['engine_state'], child_contract))
    if not result.get('complete_workflow'):
        if result.get('intervention'):
            return _stop(db, plan_id, ledger, result['reason'])
        if time.time() >= c['deadline']:
            return _stop(db, plan_id, ledger, 'automatic correction deadline exhausted')
        cycle['reason'] = result.get('reason') or 'whole-plan correction incomplete; resume the same native child'
        _save(db, plan_id, ledger)
        return
    _adopt_plan_result(db, plan_id, ledger, result)


def _adopt_plan_result(db, plan_id, ledger, result):
    """Select an already integrated/reviewed native successor; retain the rejected parent."""
    cycle = ledger['cycle']
    for key in ('plan', 'job', 'engine_state', 'head'):
        if cycle.get(key) is not None and cycle[key] != result[key]:
            raise dev.DevError('whole-plan correction identity changed after adoption')
        cycle[key] = result[key]
    cycle['verdict'] = result['verdict']['verdict']
    if cycle['verdict'] == 'APPROVED':
        cycle.update(status='approved', reason='native corrected plan integrated, verified and approved')
        _save(db, plan_id, ledger)
    else:
        _stop(db, plan_id, ledger, 'correction verdict '+cycle['verdict']+'; no second automatic correction')


def approved_successor(plan):
    """Delivery results must report the actual corrected plan, not its rejected parent."""
    cycle = accounting(plan)['scopes'].get('final', {}).get('cycle', {})
    if cycle.get('kind') != 'plan' or cycle.get('status') != 'approved':
        return None
    ref = cycle['child_contract']
    contract = json.loads(Path(ref['path']).read_text())
    if rework.digest(contract) != ref['sha256']:
        raise dev.DevError('saved whole-plan rework contract changed')
    result = rework.child_result(cycle['engine_state'], contract)
    if not result['complete_workflow'] or result['verdict']['verdict'] != 'APPROVED':
        raise dev.DevError('saved whole-plan approval no longer verifies')
    if any(cycle[key] != result[key] for key in ('plan', 'job', 'head', 'engine_state')):
        raise dev.DevError('saved whole-plan correction identity changed')
    return result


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
        from .admission import charged
        used = sum(a['id'] not in old and a['engine'] != 'integration' and charged(a) for a in attempts)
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
        outcome = dev._execute(db, s, plan, work, pool, log, c['deadline'], c['parent']['head'])
        if outcome.get('outcome') == 'admission-failed':
            cycle.update(status='admission-blocked',
                         reason='pre-inference admission failed; resume the same reservation; no worker allowance consumed')
            _save(db, plan_id, ledger)
            return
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


def _review(db, settings, plan, cycle, wt, log, *, frozen=None):
    from .cli import _dev_council, _admit_review_prompt
    from .review import ReviewExecutor, build_prompt, create_job, job_dir
    from .snapshot import capture, make_writable
    import shutil
    job_id, c = cycle['job'], cycle['contract']
    frozen = frozen if frozen is not None else c['frozen']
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
        brief = rework.brief(c) + '\nFrozen requirements:\n' + json.dumps(frozen, ensure_ascii=False)
        prompt = build_prompt(snap, Path(snap['diff_path']).read_text(), brief,
                              inline_limit=settings.council_inline_bytes,
                              context_bytes=settings.review_context_bytes, context_file_bytes=settings.review_context_file_bytes,
                              context_exclude=settings.review_context_exclude)
        prompt = _admit_review_prompt(snap, prompt, brief, settings, routes, slot_kinds=kinds, strict=True)
        create_job(db, snap, prompt, settings, {'brief': brief, 'slot_kinds': kinds, 'strict_composition': True,
                   'hybrid': True, 'rework': c, 'development': frozen,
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
                  + rework.packet(job) + '\nFrozen requirements:\n' + json.dumps(c.get('frozen') or job['params']['development'])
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
