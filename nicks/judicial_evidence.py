"""Immutable round-specific evidence indexes and verified continuation of legacy rounds."""
import json
import re
import time
from pathlib import Path

from . import evidence_delivery as delivery
from .evidence_bundle import create_bundle, manifest_hash, load_bundle
from .evidence_bundle import pack_required
from .evidence_bundle import create_delivery_bundle, INDEX_LABEL
from .snapshot import sha256_bytes
from .evidence_sources import source_entries, changed_sources


def bundle_row(db, job_id, round_):
    return db.one('SELECT * FROM nq_evidence_bundles WHERE job_id=? AND round=?', (job_id, round_))


def sections(text):
    pattern = r'^=== (.*?) ([0-9a-f]+) START ===\n(.*?)^=== \1 \2 END ===\n?'
    matches = list(re.finditer(pattern, text, re.M | re.S))
    has_history = (len(matches) == 10 and
                   matches[-1][1] == 'PRIOR JUDGMENT BEFORE CORRECTION, VERBATIM')
    if (len(matches) != 9 and not has_history) or len({m[1] for m in matches}) != len(matches):
        raise ValueError('cannot losslessly index this historical evidence format')
    return matches


def round_entries(db, job, rnd):
    """Index the frozen rendering plus exact archived originals, without reinterpreting findings."""
    text = Path(rnd['evidence_path']).read_bytes().decode('utf-8')
    if sha256_bytes(text.encode()) != rnd['evidence_sha256']:
        raise ValueError('frozen evidence hash mismatch')
    parts = sections(text)
    # A continuation indexes originals frozen at the first opening, never later
    # replacement investigations/reviews that happen to share this job ID.
    first = db.one('SELECT min(opened_at) cutoff FROM nq_rounds WHERE job_id=? AND evidence_sha256=?',
                   (job['id'], rnd['evidence_sha256']))
    cutoff = first['cutoff'] if first and first['cutoff'] is not None else rnd['opened_at']
    entries = [{'label': 'Frozen artifact, scope and coverage metadata', 'data': text[:parts[0].start()].encode()}]
    source_views = []
    for rel, raw in ([] if job.get('params', {}).get('rework') else changed_sources(job['snapshot'])):
        # A removed path is represented by the immutable diff. A present path must
        # be readable and is retained as its exact raw original.
        for item in source_entries(rel, raw):
            if item['label'].startswith(('UTF-8 source view:', 'Decoded source view:')):
                source_views.append(item['data'])
            else:
                entries.append(item)
    if source_views:
        entries.append({'label': 'Complete changed UTF-8 and decoded source views',
                        'data': b''.join(source_views), 'required': True})
    # Original diff bytes, not a newly generated diff or a normalized rendering.
    raw_diff = Path(job['snapshot']['diff_path']).read_bytes()
    if sha256_bytes(raw_diff) != job['snapshot']['diff_sha256']:
        raise ValueError('original reviewed diff hash mismatch')
    if raw_diff.decode().replace('\r\n','\n').rstrip() != parts[0][3].replace('\r\n','\n').rstrip():
        raise ValueError('frozen diff differs from reviewed artifact')
    entries.append({'label': 'Complete reviewed Git diff', 'data': raw_diff})
    # The second changed-source rendering differs only in framing. Prove that
    # equivalence before making its exact archived bytes requestable.
    from .nickquisition import rendered_sources
    redundant_sources = (not job.get('params', {}).get('rework') and
                         parts[1][3].rstrip() == rendered_sources(job['snapshot']).rstrip())
    entries.append({'label': parts[1][1], 'data': parts[1][3].encode(),
                    'required': not redundant_sources})
    entries.append({'label': parts[2][1], 'data': parts[2][3].encode()})
    # The rendered aggregate remains archived. Send individual raw reviews instead of
    # their second rendered copy; never strip or summarize the original response bytes.
    council = [a for a in db.attempts(job['id']) if a['status']=='ok' and (a['finished_at'] or 0) <= cutoff]
    for a in sorted(council, key=lambda a: a['slot']):
        raw = (Path(a['dir'])/'response.txt').read_bytes()
        if a['response_sha256'] and sha256_bytes(raw) != a['response_sha256']:
            raise ValueError('original Council review hash mismatch')
        if raw.decode().replace('\r\n','\n').rstrip() not in parts[3][3].replace('\r\n','\n'):
            raise ValueError('original Council review does not match frozen evidence')
        entries.append({'label': f"Original Council slot {a['slot']} {a['route']}", 'data':raw})
    if not council:
        entries.append({'label':parts[3][1], 'data':parts[3][3].encode()})
    for i in range(4,8):
        # Historical renderings are themselves frozen originals. Preserve exact raw
        # response bytes as an additional reference when the original run is available.
        entries.append({'label':parts[i][1], 'data':parts[i][3].encode()})
    for member, stage in [('good','investigation'),('evil','attack'),('evil','challenge'),('neutral','review')]:
        runs=[r for r in db.adversary_runs(job['id'],stage,member=member)
              if r['status']=='ok' and (r['finished_at'] or 0)<=cutoff]
        if (member, stage) == ('evil', 'challenge') and parts[6][3].strip() == __import__('nicks.judicial_protocol', fromlist=['x']).REFUSED_CHALLENGE:
            runs = []   # the current challenge was refused: an older decision's challenge never stands in for it
        if runs:
            r=runs[-1];raw=(Path(r['dir'])/'response.txt').read_bytes()
            if r['response_sha256'] and sha256_bytes(raw)!=r['response_sha256']:
                raise ValueError('original judicial response hash mismatch')
            entries.append({'label':f'Exact raw {member} {stage} response', 'data':raw})
            part = parts[{('good','investigation'):4, ('evil','attack'):5,
                          ('evil','challenge'):6, ('neutral','review'):7}[(member,stage)]]
            if raw.decode('utf-8').rstrip() == part[3].rstrip():
                for entry in entries:
                    if entry['label'] == part[1]:
                        entry['required'] = False  # same original, only boundary framing differs
            elif raw in part[3].encode('utf-8'):
                # Good's assessment can include its independently attributed
                # investigation verbatim. Keep the raw archive requestable while
                # delivering its exact bytes once in that complete assessment.
                entries[-1]['required'] = False
    entries.append({'label':parts[8][1]+' (legacy jobs retained only output tails)', 'data':parts[8][3].encode()})
    if len(parts) == 10:
        # Corrections retain prior findings as history. They must reach every
        # judge even when the common package exceeds the inline request limit.
        entries.append({'label':parts[9][1], 'data':parts[9][3].encode(), 'required':True})
    gates=json.loads(rnd['gates'] or '{}')
    from .nickquisition import gate_log_required
    for side in ('head_runs','base_runs'):
        for i, run in enumerate(gates.get(side, [])):
            if run.get('output_path'):
                raw=Path(run['output_path']).read_bytes()
                if delivery.digest(raw)!=run['output_sha256'] or len(raw)!=run['output_bytes']:
                    raise ValueError('original complete test output changed or missing')
                # Bounded rounds show head, tail and (bounded-2) every distinct warning/error-like line inline; the
                # complete log is mandatory when that extract cannot represent the omitted part.
                entries.append({'label':f'Complete verification output {side} {i+1}', 'data':raw,
                                'required': gate_log_required(run, gates.get('rendering'))})
    entries.append({'label':'Archived complete original evidence rendering (redundant view, requestable)',
                    'data':text.encode(), 'required':False})
    return entries


def attach(db, job, rnd, *, per_judge=False):
    existing=bundle_row(db,job['id'],rnd['round'])
    if existing: return existing
    path=Path(rnd['evidence_path']).parent/'bundle-v2'
    error=None; root_hash=''
    try:
        manifest=create_delivery_bundle(path,rnd['artifact'],pack_required(round_entries(db,job,rnd)))
        root_hash=manifest_hash(manifest)
    except (ValueError,OSError,KeyError) as exc:
        error='INCOMPLETE evidence packaging: '+str(exc)
    row=dict(job_id=job['id'],round=rnd['round'],artifact=rnd['artifact'],manifest_path=str(path/'manifest.json'),
             manifest_sha256=root_hash,source_sha256=rnd['evidence_sha256'],
             delivery_version=3 if per_judge else 2,error=error)
    db.execute('INSERT INTO nq_evidence_bundles ('+', '.join(row)+') VALUES ('+', '.join('?' for _ in row)+')',tuple(row.values()))
    return row


def validate_bundle(db, job, rnd):
    row=bundle_row(db,job['id'],rnd['round'])
    if not row: return None
    if row['error']: raise ValueError(row['error'])
    if row['artifact']!=rnd['artifact'] or row['source_sha256']!=rnd['evidence_sha256']:
        raise ValueError('round evidence binding changed')
    from .nickquisition import artifact_identity
    if artifact_identity(job)[0] != rnd['artifact']:
        raise ValueError('reviewed artifact changed during evidence delivery')
    return load_bundle(Path(row['manifest_path']).parent,row['manifest_sha256'],rnd['artifact'])


def scale_round(db, job_id, source_round=None):
    """Explicit continuation: keep original result/files and artifact, reuse all investigations."""
    from . import nickquisition as nq
    from .review import job_dir,job_lock
    with job_lock(job_id):
        cur=nq._round(db,job_id,None)
        if bundle_row(db,job_id,cur['round']): return cur
        src=nq._round(db,job_id,source_round)
        if nq.ballots(db,job_id,src['round']):
            raise nq.NickquisitionError('cannot migrate a partly/already voted legacy round; immutable ballots remain preserved')
        verified=nq.verify(db,job_id,src['round'])
        if verified['integrity']!='ok' or verified['verdict']!='INCOMPLETE':
            raise nq.NickquisitionError('only an intact INCOMPLETE legacy round without ballots can be scaled')
        job=db.get_job(job_id); round_=cur['round']+1
        folder=job_dir(job_id)/'nickquisition'/f'round-{round_}'
        folder.mkdir(parents=True,exist_ok=True)
        path=folder/'evidence.md'
        data=Path(src['evidence_path']).read_bytes()
        if path.exists() and path.read_bytes()!=data: raise ValueError('continuation evidence already differs')
        path.write_bytes(data)
        row={k:src[k] for k in ['job_id','artifact','artifact_detail','evidence_sha256','gates']}
        row.update(round=round_,evidence_path=str(path),opened_at=time.time())
        db.execute('INSERT INTO nq_rounds ('+', '.join(row)+') VALUES ('+', '.join('?' for _ in row)+')',tuple(row.values()))
        attach(db,job,row)
        return nq._round(db,job_id,round_)


def deliberation_purpose(rnd, member, own_review=None, *, job=None):
    from . import nickquisition as nq
    purpose=member+f" nq{rnd['round']}-deliberation\n"+nq.ROLE[member]+'\nThis is the single deliberation round. Evaluate the shared original evidence independently.'
    if job and job.get('params', {}).get('judicial_protocol'):
        from .judicial_protocol import deliberation_prompt
        purpose = member+f" nq{rnd['round']}-deliberation\n"+deliberation_prompt(job, member, '')
    if own_review:
        purpose+='\nYour own replacement blind review: '+(Path(own_review['dir'])/'response.txt').read_bytes().decode('utf-8')
    return purpose


def inline_deliberation_prompt(db, job, rnd, member, own_review=None):
    """The complete mandatory originals, with their lossless framing and index.

    v3 adds per-judge inline delivery; existing v1/v2 receipt contracts stay fixed.
    No source is summarized, and optional originals remain explicitly indexed.
    """
    row = bundle_row(db, job['id'], rnd['round'])
    manifest = validate_bundle(db, job, rnd)
    root = Path(row['manifest_path']).parent
    # Include every indexed original, including optional archives. The first
    # document is their synthetic mandatory stream, not another original.
    # Contained originals refer to exact bytes in a larger delivered original;
    # no replacement or normalization is ever applied to evidence bodies.
    entries, index = [], []
    aggregate_label = 'Complete changed UTF-8 and decoded source views'
    originals = [d for d in manifest['documents'][1:] if d['label'] != INDEX_LABEL]
    views = []
    for doc in originals:
        if doc['label'].startswith('Reviewed source: '):
            raw = (root/'sources'/doc['sha256']).read_bytes()
            views.extend(e['data'] for e in source_entries(doc['label'][len('Reviewed source: '):], raw)
                         if e['label'].startswith(('UTF-8 source view:', 'Decoded source view:')))
    # Process the generated aggregate last. Its alternate headers are distinct
    # bytes, but its source payloads are already in the archived evidence.
    documents = sorted(originals, key=lambda d: (d['label'] == aggregate_label, -d['size_bytes'], d['id']))
    for doc in documents:
        raw = (root/'sources'/doc['sha256']).read_bytes()
        chunks = [raw]
        if doc['label'] == aggregate_label and raw == b''.join(views):
            chunks = []
            for view in views:
                header, separator, body = view.partition(b'\n')
                payload = body.rstrip(b'\r\n')
                # This is lossless segmentation, not editing: even all trailing
                # source bytes remain in the final segment and its reconstruction.
                chunks.extend((header+separator, payload, body[len(payload):]))
        segments = []
        for chunk in chunks:
            if not chunk:
                continue
            carrier = next((e for e in entries if chunk in e['data']), None)
            if carrier is None:
                carrier = {'label': doc['label'], 'data': chunk}
                entries.append(carrier)
            segments.append(dict(carrier_sha256=sha256_bytes(carrier['data']),
                                 offset=carrier['data'].find(chunk), bytes=len(chunk)))
        index.append(dict(document=doc['id'], label=doc['label'], sha256=doc['sha256'],
                          original_bytes=len(raw), segments=segments))
    entries.insert(0, {'label': 'Original archive index; offsets address original bytes before any base64 encoding',
                       'data': json.dumps(index, ensure_ascii=False, sort_keys=True).encode()})
    material = pack_required(entries)[0]['data'].decode('utf-8')
    return (deliberation_purpose(rnd, member, own_review, job=job) +
            '\n\n=== COMPLETE FROZEN EVIDENCE '+row['manifest_sha256']+' START ===\n'+material+
            '\n=== COMPLETE FROZEN EVIDENCE END ===')


def inline_deliberation(db, job, rnd, member, runner, provider, model, own_review=None):
    row = bundle_row(db, job['id'], rnd['round'])
    if not row or row['delivery_version'] != 3 or not job.get('params', {}).get('judicial_protocol'):
        return None
    scope = delivery.digest((provider+':'+str(model)).encode())[:16]
    store = Path(rnd['evidence_path']).parent/'delivery'/member/scope
    if (store/'steps').exists() or (store/'identity.json').exists():
        return None  # accepted or uncertain paged work always resumes its original mode
    prompt = inline_deliberation_prompt(db, job, rnd, member, own_review)
    from .request_context import execution_limit
    with execution_limit(delivery.frozen_limit(store, delivery.reachable_providers(runner, provider))):
        return prompt if delivery.fits_execution_budget(prompt) else None


def deliberation(db,job,rnd,member,runner,provider,model,out,timeout,own_review=None, *, purpose=None):
    from .evil import EvilResult
    row=bundle_row(db,job['id'],rnd['round'])
    try:
        validate_bundle(db,job,rnd)
        if row['delivery_version'] not in (2, 3):
            raise ValueError('historical delivery bundles are read-only')
        if purpose is None:
            purpose=deliberation_purpose(rnd,member,own_review,job=job)
        if member=='neutral' and provider=='openai':
            from .evil import CodexRunner
            runner=CodexRunner(sandbox=runner.sandbox,model=model,binary=runner.binary,
                               sandbox_extra_ro=runner.extra_ro,sandbox_extra_rw=runner.extra_rw)
        scope=delivery.digest((provider+':'+str(model)).encode())[:16]
        store=Path(rnd['evidence_path']).parent/'delivery'/member/scope
        deadline=time.monotonic()+timeout
        from .request_context import execution_limit
        with execution_limit(delivery.frozen_limit(store, delivery.reachable_providers(runner, provider))):
          return delivery.run(Path(row['manifest_path']).parent,row['manifest_sha256'],rnd['artifact'],store,purpose,
                            lambda p,d: delivery.invoke_existing(runner,provider,model,p,Path(job['snapshot']['snapshot_dir']),d,max(1,deadline-time.monotonic()),bounded=True),
                            identity=lambda:getattr(runner,'provider',provider),
                            restore_identity=lambda identity:delivery.pin_runner(runner,identity),output=out,deadline=deadline,
                            scope=delivery.production_scope(job['id'],rnd['artifact'],rnd['round'],member,f"nq{rnd['round']}-deliberation",delivery.digest(purpose.encode('utf-8'))))
    except (OSError,ValueError,KeyError,TypeError) as exc:
        out.mkdir(parents=True,exist_ok=True);(out/'response.txt').write_text('')
        return EvilResult(ok=False,error_class='evidence',error='INCOMPLETE evidence delivery: '+str(exc))


def ballot_delivery(db,job,rnd,member,delib, *, final=None):
    if final is None:
        final = bool(job.get('params', {}).get('judicial_protocol'))
    if final:
        return final_delivery(db, job, rnd, member, delib)
    row=bundle_row(db,job['id'],rnd['round'])
    if job.get('params', {}).get('judicial_protocol'):
        from . import judicial_protocol as protocol, nickquisition as nq
        if (delib['job_id'] != job['id'] or delib['member'] != member or
                delib['stage'] != f"nq{rnd['round']}-deliberation" or delib['status'] != 'ok'):
            raise ValueError('deliberation is not attributed to this member/round')
        own = replacement_review(db, job, rnd, member, delib)
        if row and row['delivery_version'] == 3 and not (Path(delib['dir'])/'delivery-ref.json').exists():
            expected = inline_deliberation_prompt(db, job, rnd, member, own)
            actual = (Path(delib['dir'])/'prompt.txt').read_bytes()
            if actual != expected.encode() or sha256_bytes(actual) != delib['prompt_sha256']:
                raise ValueError('inline deliberation differs from complete frozen evidence')
            return {'delivery_sha256': sha256_bytes(actual), 'manifest_sha256': row['manifest_sha256']}
        elif row:
            expected = deliberation_purpose(rnd, member, own, job=job)
        else:
            evidence = Path(rnd['evidence_path']).read_bytes().decode('utf-8')
            actual = (Path(delib['dir'])/'prompt.txt').read_bytes().decode('utf-8')
            if own:
                review = protocol.response(own)['text']
                # Framing is random at invocation time. Validate that exact saved
                # framing, including its paired marker, rather than drawing again.
                note = nq.FALLBACK_NOTE.format(model=delib['model'], original=nq._blind_reviewer_model(db,job['id']),
                                              review=review, b='\x00BOUNDARY\x00')
                template = protocol.deliberation_prompt(job, member, evidence + note)
                parts = template.split('\x00BOUNDARY\x00')
                match = re.fullmatch(re.escape(parts[0]) + r'([a-f0-9]{16})' + re.escape(parts[1])
                                     + r'\1' + re.escape(parts[2]), actual)
                if not match or match[1] in review:
                    raise ValueError('replacement deliberation request differs from frozen instructions/evidence')
                evidence += note.replace('\x00BOUNDARY\x00', match[1])
            expected = protocol.deliberation_prompt(job, member, evidence)
            if actual != expected:
                raise ValueError('deliberation request differs from frozen instructions/evidence')
        if delib['prompt_sha256'] != sha256_bytes(expected.encode()):
            raise ValueError('deliberation purpose differs from frozen instructions/evidence')
    if not row:return {}
    validate_bundle(db,job,rnd)
    directory=Path(delib['dir']);ref=directory/'delivery-ref.json'
    data=json.loads(ref.read_text())
    if Path(data['bundle']).resolve()!=Path(row['manifest_path']).parent.resolve():
        raise ValueError('judge received a different evidence bundle')
    cp=Path(data['receipt']).resolve(); allowed=(Path(rnd['evidence_path']).parent/'delivery'/member).resolve()
    if not cp.is_relative_to(allowed):raise ValueError('judge receipt outside its private delivery directory')
    version=row['delivery_version']
    if version not in (1, 2, 3): raise ValueError('unknown delivery version')
    scope=None
    if version >= 2:
        stage=f"nq{rnd['round']}-deliberation"
        matches=[run for run in db.adversary_runs(job['id'],stage,member=member)
                 if run['status']=='ok' and run['model']==delib['model']
                 and Path(run['dir']).resolve()==directory.resolve()]
        if len(matches)!=1 or not re.fullmatch(r'[0-9a-f]{64}', matches[0].get('prompt_sha256') or ''):
            raise ValueError('missing attributed deliberation purpose')
        scope=delivery.production_scope(job['id'],rnd['artifact'],rnd['round'],member,stage,matches[0]['prompt_sha256'])
    hash_=delivery.verify_receipt(ref,row['manifest_sha256'],rnd['artifact'],member,
                                  (directory/'response.txt').read_bytes().decode('utf-8') if version >= 2 else (directory/'response.txt').read_text(),delib['model'],
                                  scope=scope if version >= 2 else None, legacy=version == 1)
    return {'delivery_sha256':hash_,'manifest_sha256':row['manifest_sha256']}


def final_response(db, job, rnd, member, runner, provider, model, timeout, purpose):
    """One final response; the existing delivery engine owns bounded substeps/retries."""
    from . import judicial_protocol as protocol, nickquisition as nq
    from .evil import _new_run, _finish_run
    row, value = protocol.packet(db, job, rnd)
    from .rework import limit
    if '_ballot_recovery_deadline' in job:
        timeout = limit({'deadline': job['_ballot_recovery_deadline']}, timeout)
    prompt = purpose+'\n\n=== FINAL SHARED PEER PACKET '+row['sha256']+' START ===\n'+value['shared']+'\n=== FINAL SHARED PEER PACKET END ==='
    # Each judge may receive the identical shared packet inline if it fits all
    # providers that judge can reach. Existing paged work keeps its original mode.
    from .request_context import execution_limit
    scope=delivery.digest((provider+':'+str(model)).encode())[:16]
    store=Path(rnd['evidence_path']).parent/'final-delivery'/member/scope
    limit = delivery.frozen_limit(store, delivery.reachable_providers(runner, provider))
    bundle = bundle_row(db, job['id'], rnd['round'])
    with execution_limit(limit):        # inline only if every provider this judge may reach accepts it whole
        bounded = (bool(bundle and bundle['delivery_version'] < 3) or
                   (store/'steps').exists() or (store/'identity.json').exists() or
                   not delivery.fits_execution_budget(prompt))
    if not bounded:
        return nq._execute(db, job, member, f"nq{rnd['round']}-vote", prompt, runner, provider, model, timeout)
    run = _new_run(db, job['id'], f"nq{rnd['round']}-vote", runner.version()+' (bounded subscription)',
                   model, purpose, None, member=member)
    if member == 'neutral' and provider == 'openai':
        from .evil import CodexRunner
        runner=CodexRunner(sandbox=runner.sandbox,model=model,binary=runner.binary,
                           sandbox_extra_ro=runner.extra_ro,sandbox_extra_rw=runner.extra_rw)
    deadline=time.monotonic()+timeout
    with execution_limit(limit):
      result=delivery.run(Path(row['path']).parent/'peer-bundle',row['manifest_sha256'],rnd['artifact'],store,purpose,
        lambda p,d: delivery.invoke_existing(runner,provider,model,p,Path(job['snapshot']['snapshot_dir']),d,
                                             max(1,deadline-time.monotonic()),bounded=True),
        identity=lambda:getattr(runner,'provider',provider),restore_identity=lambda x:delivery.pin_runner(runner,x),
        output=Path(run['dir']),deadline=deadline,
        scope=delivery.production_scope(job['id'],rnd['artifact'],rnd['round'],member,f"nq{rnd['round']}-vote",delivery.digest(purpose.encode())))
    return _finish_run(db,run,result)


def replacement_review(db, job, rnd, member, run):
    """Resolve the replacement's own original, completed before this invocation."""
    own = None
    if member == 'neutral':
        from .nickquisition import _blind_reviewer_model
        if run['model'] != _blind_reviewer_model(db, job['id']):
            candidates = [r for r in db.adversary_runs(job['id'], f"nq{rnd['round']}-fallback-review", member=member)
                          if r['status']=='ok' and r['model']==run['model'] and (r['finished_at'] or 0)<=run['started_at']]
            if not candidates:
                raise ValueError('judge lacks its own prior replacement blind review')
            own = candidates[-1]
    return own


def final_delivery(db, job, rnd, member, run):
    from . import judicial_protocol as protocol
    row, value = protocol.packet(db, job, rnd)
    if (run['member'] != member or run['job_id'] != job['id'] or
            run['stage'] != f"nq{rnd['round']}-vote" or run['status'] != 'ok'):
        raise ValueError('final response is not attributed to this member/round')
    text = protocol.response(run)['text']
    own = replacement_review(db, job, rnd, member, run)
    from .ballot_recovery import final_purpose
    purpose = final_purpose(db, job, rnd, member, row['sha256'], own)
    directory = Path(run['dir'])
    ref = directory/'delivery-ref.json'
    if not ref.exists():
        # Match the captured original request to the common frozen packet and
        # its stored prompt hash. No inference from a prose claim of delivery.
        prompt = (directory/'prompt.txt').read_bytes()
        marker = ('=== FINAL SHARED PEER PACKET '+row['sha256']+' START ===\n'+value['shared']+
                  '\n=== FINAL SHARED PEER PACKET END ===').encode()
        expected = (purpose+'\n\n').encode()+marker
        if prompt != expected or sha256_bytes(prompt) != run['prompt_sha256']:
            raise ValueError('final response did not receive the frozen shared peer packet')
        bundle = bundle_row(db, job['id'], rnd['round'])
        if bundle and bundle['delivery_version'] == 3:
            return {'delivery_sha256': sha256_bytes(prompt), 'manifest_sha256': row['manifest_sha256']}
        return {}
    if run['prompt_sha256'] != sha256_bytes(purpose.encode()):
        raise ValueError('final purpose differs from frozen instructions')
    data = json.loads(ref.read_text())
    if Path(data['bundle']).resolve() != (Path(row['path']).parent/'peer-bundle').resolve():
        raise ValueError('final judge received a different peer bundle')
    allowed=(Path(rnd['evidence_path']).parent/'final-delivery'/member).resolve()
    if not Path(data['receipt']).resolve().is_relative_to(allowed):
        raise ValueError('final receipt outside member delivery directory')
    scope=delivery.production_scope(job['id'],rnd['artifact'],rnd['round'],member,run['stage'],run['prompt_sha256'])
    receipt=delivery.verify_receipt(ref,row['manifest_sha256'],rnd['artifact'],member,text,run['model'],scope=scope)
    return {'delivery_sha256':receipt,'manifest_sha256':row['manifest_sha256']}
