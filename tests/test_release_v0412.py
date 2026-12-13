"""Published offline v0.4.12 regressions; stdlib, Git and exported runtime only."""
from copy import deepcopy
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from nicks import auto_rework, competing, debate, dev, evil, intake, judicial_protocol as protocol
from nicks import nickquisition as nq, plancritic, rework, testdesign
from nicks.config import Settings
from nicks.snapshot import capture, sha256_bytes

REQUIREMENT = 'Keep addition unchanged, including negative integer inputs.'
ASSUMPTION = 'Perhaps network access will be available.'
SUGGESTION = 'Optional suggestion: add multiplication too.'


def fixture(root, size=1):
    repo = root / 'repo'; repo.mkdir()
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), '-c', 'user.name=Test',
            '-c', 'user.email=test@example.invalid', '-c', 'commit.gpgsign=false', *args],
            stderr=subprocess.DEVNULL, text=True).strip()
    git('init', '-q'); (repo / 'app.py').write_text('def f(x):\n    return x\n')
    git('add', '.'); git('commit', '-qm', 'base'); base = git('rev-parse', 'HEAD')
    (repo / 'app.py').write_text('def f(x):\n    return x + 1\n')
    git('add', '.'); git('commit', '-qm', 'candidate'); head = git('rev-parse', 'HEAD')
    request = 'Original requirement marker. ' + 'Implement signed subtraction and preserve its documented API. ' * size
    spec = {key: [] for key in intake.FIELDS}
    spec.update(original_request=request, behavior=['Subtract signed integers.'], exclusions=[REQUIREMENT],
                assumptions=[ASSUMPTION], suggestions=[SUGGESTION])
    raw = (json.dumps(spec, ensure_ascii=False, indent=2) + '\r\n').encode()
    path = root / 'feature-spec.json'; path.write_bytes(raw)
    task = dict(id='T1', story='S1', goal='Implement signed subtraction.', context_files=['app.py'],
                scope=['app.py', 'newfeature.py'], acceptance=['subtract(-2, 3) == -5'], verify=['python3 -m unittest'],
                out_of_scope=['Multiplication'], depends_on=[], context='Preserve the public interface.')
    manifest = dict(feature='Signed arithmetic', stories=[dict(id='S1', title='Subtract',
                    narrative='As a user I subtract numbers.', acceptance=['Keep arbitrary precision.'])], tasks=[task])
    plan = dict(id='parent', repo=str(repo), request=request, manifest=manifest,
                manifest_sha256=dev._sha(json.dumps(manifest)), base_sha=base, head=head,
                dir=str(root), detail={'intake': dict(id='accepted', status='accepted', path=str(path),
                    spec_file=str(path), spec_id=intake.digest(raw), approval='explicit')})
    db = mock.Mock()
    db.dev_tasks.return_value = [dict(task_id='T1', spec=task, status='pending', result={})]
    db.dev_plan.return_value = plan
    frozen = auto_rework.metadata(db, plan, None)
    contract = dict(version=1, context_rendering=1, id='correction', original_request=request,
                    original_requirements=frozen, parent=dict(head=base, tree=git('rev-parse', base+'^{tree}'), job='rejected'),
                    blockers=[dict(id='R1', statement='Signed subtraction returns an absolute value.')],
                    previous_verdict='REJECT: fix R1; retain all existing behavior.',
                    obligations=[task], integration_verify=['python3 -m unittest'], scope=rework.SCOPE)
    snap = capture(str(repo), root / 'snapshot', base=base, head=head, merge_base=False, max_diff_bytes=1000000)
    from nicks.requirements_context import NOTE, Renderer, frozen_view
    renderer = Renderer()
    brief = NOTE + rework.brief(contract, renderer=renderer) + '\nFrozen requirements:\n' + renderer.json(frozen_view(frozen, contract), 'frozen requirements')
    log = 'Verified exact source bytes.\r\n'
    job = dict(id='fixture-job', status='done', snapshot=snap, summary={}, params=dict(brief=brief, rework=contract,
        development=frozen, development_verification={'reviewed_head':head, 'integration':{
            'head':head, 'tree':snap['head_tree'], 'passed':True, 'runs':[{
                'integrity':'verified','full_log':log,'delivered_sha256':dev._sha(log)}]}}))
    return db, plan, job


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patch = mock.patch.dict(os.environ, NICKS_HOME=str(self.root/'home'), NICKS_NO_UPDATE_CHECK='1')
        patch.start(); self.addCleanup(patch.stop)
        self.db, self.plan, self.job = fixture(self.root)
        self.settings = Settings()

    def bind(self):
        db, job = self.db, self.job
        db.one.return_value = None; db.adversary_runs.return_value = []; db.attempts.return_value = []
        db.tx.side_effect = nullcontext
        db.get_job.side_effect = lambda _: job
        def execute(sql, params):
            if sql.startswith('UPDATE jobs SET params='): job['params'] = json.loads(params[0])
        db.execute.side_effect = execute
        protocol.bind(db, job, self.settings)
        return protocol.load(job)

    def test_delta_blind_context_is_not_duplicated(self):
        cfg = self.bind()
        for stage in ('good_investigation', 'evil_attack', 'neutral_review'):
            with self.subTest(stage=stage):
                self.assertEqual(cfg[stage].count(self.plan['request']), 1)
                self.assertIn(REQUIREMENT, cfg[stage])

    def test_final_delta_purpose_does_not_repeat_shared_context(self):
        cfg = self.bind()
        purpose = protocol.final_purpose(self.job, {'round':1, 'artifact':'a'*64, 'gates':'{}'}, 'good', 'b'*64)
        self.assertNotIn(self.plan['request'], purpose)
        self.assertIn('assessments', purpose)

    def test_development_review_delta_context_is_not_duplicated(self):
        from nicks import cli
        original = self.plan['request']
        contract = self.job['params']['rework']
        self.plan['detail'] = {'rework': contract}
        self.plan['request'] = rework.delivery_request(contract)
        integ = dict(worktree=self.plan['repo'], base=self.plan['base_sha'],
                     head=self.plan['head'], tasks=['T1'])
        with mock.patch.object(dev, 'integrate', return_value=integ), \
             mock.patch.object(dev, 'review_verification', return_value=self.job['params']['development_verification']), \
             mock.patch.object(cli, 'load_settings', return_value=self.settings), \
             mock.patch.object(cli, 'cmd_review', return_value=0) as review:
            cli._dev_review(self.db, dev, self.plan, None, False)
        args = review.call_args.args[0]
        self.job['params'].update(brief=args.brief, **review.call_args.kwargs['metadata'])
        cfg = self.bind()
        for stage in ('good_investigation', 'evil_attack', 'neutral_review', 'delta_context'):
            self.assertEqual(cfg[stage].count(original), 1)
            self.assertIn(REQUIREMENT, cfg[stage])
            self.assertIn('Keep arbitrary precision.', cfg[stage])
            self.assertIn('permitted scope: app.py, newfeature.py', cfg[stage])

    def test_new_binding_accepts_legacy_contract_without_development_metadata(self):
        self.job['params'].pop('development')
        self.job['params']['rework'].pop('original_requirements')
        self.job['params']['brief'] = 'Distinct legacy obligation: preserve integer overflow behavior.'
        cfg = self.bind()
        self.assertIn('Distinct legacy obligation', cfg['delta_context'])
        self.assertIn('R1', cfg['delta_context'])

    def test_existing_protocol_binding_is_not_rewritten(self):
        cfg = self.bind()
        cfg.pop('delta_rendering')
        cfg['delta_context'] = rework.packet(self.job)
        cfg['delta_ballot_prefix'] = rework.ballot_instructions(self.job, {'gates':''})
        binding = dict(instructions=cfg, sha256=protocol.digest(cfg))
        self.job['params']['judicial_protocol'] = binding
        saved = deepcopy(binding)
        self.db.one.side_effect = lambda sql, *args: ({'body':json.dumps(cfg),'sha256':protocol.digest(cfg)}
                                                    if 'FROM nq_protocols' in sql else {'present':1})
        with mock.patch.object(rework, 'judicial_context', side_effect=AssertionError('rebound')):
            protocol.bind(self.db, self.job, self.settings)
        self.assertEqual(self.job['params']['judicial_protocol'], saved)
        purpose = protocol.final_purpose(self.job, {'round':1,'artifact':'a'*64,'gates':'{}'}, 'good', 'b'*64)
        self.assertIn(cfg['delta_ballot_prefix'], purpose)

    def test_delta_challenge_deliberation_and_final_share_one_context(self):
        self.bind()
        originals = {}
        for member, stage in [('good','investigation'),('evil','attack'),('neutral','review'),('evil','challenge')]:
            folder=self.root/(member+'-'+stage); folder.mkdir()
            raw=(member+' '+stage+' original response.\r\n').encode()
            (folder/'response.txt').write_bytes(raw)
            originals[member,stage] = dict(id=member+'-'+stage, dir=str(folder), member=member,stage=stage,
                status='ok', model='offline-'+member, prompt_sha256='a'*64, response_sha256=sha256_bytes(raw))
        self.db.latest_ok_run.side_effect = lambda _, stage, member='evil': originals.get((member,stage))
        path=self.root/'reconciliation.txt';path.write_text('R1: verify closure independently.')
        decision=dict(path=str(path), decision='approve', sha256=sha256_bytes(path.read_bytes()))
        self.db.latest_decision.return_value=decision
        with mock.patch.object(nq, 'neutral_runs', return_value=[originals['neutral','review']]), \
             mock.patch.object(nq, 'current_challenge', return_value=originals['evil','challenge']):
            evidence=nq.build_evidence(self.db,self.job,'c'*64,{},1)
        challenge=evil.build_challenge_prompt(self.db,self.job,decision)
        for member in nq.MEMBERS:
            deliberation=protocol.deliberation_prompt(self.job,member,evidence)
            final=protocol.final_purpose(self.job,{'round':1,'artifact':'c'*64,'gates':'{}'},member,'d'*64)+evidence
            for prompt in (challenge,deliberation,final):
                self.assertEqual(prompt.count(self.plan['request']),1)
                self.assertIn(REQUIREMENT,prompt)
        # Source and all original response files retain their exact bytes.
        self.assertIn('def f(x):',evidence)
        for (member,stage),run in originals.items():
            self.assertEqual((Path(run['dir'])/'response.txt').read_bytes(),(member+' '+stage+' original response.\r\n').encode())

    def test_plan_critic_receives_clarification_only_requirement(self):
        prompt, _ = plancritic.build_prompt(self.plan, self.settings, tools=True)
        self.assertIn(REQUIREMENT, prompt)
        self.assertEqual(prompt.count(self.plan['request']), 1)

    def test_planning_debate_receives_clarification_only_requirement(self):
        discussion = debate.Debate.__new__(debate.Debate)
        discussion.plan, discussion.root, discussion.s = self.plan, self.root, self.settings
        (self.root/'plan.json').write_text(json.dumps(self.plan['manifest']))
        state = dict(chips_start=40, max_claims=4, reattacks=0, versions=[{'file':'plan.json','sha256':'a'*64}])
        with mock.patch.object(discussion, '_sources', return_value=('', '')), mock.patch.object(debate, 'state_text', return_value='state'):
            prompt, _ = discussion._evil_fresh(state, [], True, None)
        self.assertIn(REQUIREMENT, prompt)

    def test_designer_and_mechanical_correction_receive_approved_requirements(self):
        prompts = []
        def run(prompt, tree, out, timeout):
            prompts.append(prompt); out.mkdir(parents=True, exist_ok=True)
            target = tree/'nicks_adversarial/contract/test_case.py'; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('broken syntax !')
            return evil.EvilResult(ok=True, model='offline')
        testdesign.design(self.db, self.settings, self.plan, runner=SimpleNamespace(run=run))
        self.assertEqual(len(prompts), 2)
        self.assertTrue(all(REQUIREMENT in prompt for prompt in prompts))

    def validate_quote(self, quote, planned=False):
        rel='nicks_adversarial/contract/test_case.py'; tid='test_case.C.test_case'
        source='import unittest\nclass C(unittest.TestCase):\n def test_case(self): self.fail()\n'
        result=dict(results={} if planned else {tid:'fail'}, tails={}, finished=True,
                    load_errors={rel:{'type':'ModuleNotFoundError','name':'newfeature'}} if planned else {})
        entries={'tests':[dict(id=tid,file=rel,basis='request',quote=quote,category='contract')]}
        with mock.patch.object(testdesign, 'run_tests', return_value=result):
            return testdesign.validate(self.plan, {rel:source}, entries, self.settings)['tests'][tid]['status']

    def test_approved_contract_quotes_are_binding_for_normal_and_planned_imports(self):
        for planned in (False, True):
            with self.subTest(planned=planned): self.assertEqual(self.validate_quote(REQUIREMENT, planned), 'accepted')

    def test_assumptions_suggestions_and_unsupported_quotes_are_not_binding(self):
        for quote in (ASSUMPTION, SUGGESTION, 'Invent an unsupported requirement.'):
            for planned in (False, True):
                with self.subTest(quote=quote, planned=planned):
                    self.assertEqual(self.validate_quote(quote, planned), 'uncertain')

    def test_competing_review_packets_receive_approved_requirements(self):
        root=self.root/'competing'; (root/'comparison').mkdir(parents=True)
        (root/'comparison/index.json').write_text('{}')
        record=dict(baseline=self.plan['head'], requirements={'request':self.plan['request'],
                    'approved_specification':auto_rework.metadata(self.db,self.plan,None)['approved_specification']})
        task=self.db.dev_tasks(self.plan['id'])[0]
        for stage in ('comparison-review','challenge-P','challenge-Q','reconciliation','repair-ratification'):
            text=competing._review_packet(root,stage,self.plan,task,record).read_text()
            self.assertIn(REQUIREMENT,text)

    def test_competing_refuses_changed_specification_before_dispatch(self):
        Path(self.plan['detail']['intake']['spec_file']).write_text('tampered')
        with mock.patch.object(competing,'select_engine',return_value={'provider':'codex','model':competing.MODEL}), \
             mock.patch.object(competing,'_proposal',side_effect=AssertionError('dispatched')) as proposal, \
             mock.patch.object(dev,'ensure_state',return_value=(self.root,self.root,self.plan['head'])), \
             mock.patch.object(dev,'ready_tasks',return_value=self.db.dev_tasks.return_value):
            with self.assertRaises((dev.PlanError,dev.DevError)):
                competing.run(self.db,self.settings,self.plan['id'],'T1',60)
        proposal.assert_not_called()

    def test_both_proposals_and_repair_inherit_the_exact_approved_record(self):
        root = self.root/'proposals'; root.mkdir()
        task = self.db.dev_tasks(self.plan['id'])[0]
        accepted = auto_rework.metadata(self.db, self.plan, None)['approved_specification']
        record = dict(baseline=self.plan['head'], spec_sha256='spec', manifest_sha256=self.plan['manifest_sha256'],
                      deadline=10**12, requirements={'request':self.plan['request'], 'approved_specification':accepted})
        class Inspected(Exception): pass
        def inspect(db, settings, pid, tid, **kwargs):
            child = db.dev_plan(pid)
            self.assertEqual(child['detail']['approved_specification'], accepted)
            prompt = dev.build_task_prompt(child, db.dev_tasks(pid)[0]['spec'])
            self.assertIn(REQUIREMENT, prompt)
            self.assertEqual(prompt.count(self.plan['request']), 1)
            raise Inspected()
        for name in ('proposal-1', 'proposal-2', 'repair'):
            with self.subTest(stage=name), mock.patch.object(dev, 'run_task', side_effect=inspect), \
                 mock.patch.object(dev, 'WorkerPool'), self.assertRaises(Inspected):
                competing._proposal(self.plan, task, competing._settings(self.settings), root, record, name,
                                    self.plan['repo'], self.plan['head'], 'Repair only the reported defect.' if name=='repair' else '')

    def test_pending_intake_cannot_be_promoted_to_binding_requirements(self):
        self.plan['detail']['intake']['status']='confirmation'
        with self.assertRaises((dev.PlanError, dev.DevError)):
            plancritic.build_prompt(self.plan, self.settings, tools=True)
        with self.assertRaises((dev.PlanError, dev.DevError)):
            self.validate_quote(REQUIREMENT)

    def test_frozen_competing_requirements_cannot_change_on_resume(self):
        root=self.root/'competing'; (root/'comparison').mkdir(parents=True)
        (root/'comparison/index.json').write_text('{}')
        record=dict(baseline=self.plan['head'], requirements={'request':self.plan['request'],
                    'approved_specification':auto_rework.metadata(self.db,self.plan,None)['approved_specification']})
        raw=Path(self.plan['detail']['intake']['spec_file']).read_bytes()
        changed=raw.replace(REQUIREMENT.encode(), b'A different approved obligation.')
        Path(self.plan['detail']['intake']['spec_file']).write_bytes(changed)
        self.plan['detail']['intake']['spec_id']=intake.digest(changed)
        with self.assertRaisesRegex(dev.DevError, 'frozen competing requirements changed'):
            competing._review_packet(root,'comparison-review',self.plan,self.db.dev_tasks.return_value[0],record)


if __name__ == '__main__':
    unittest.main()
