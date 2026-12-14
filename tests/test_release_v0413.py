"""Offline v0.4.13 regressions using the published v0.4.12 fixture and stdlib/Git."""
from copy import deepcopy
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from nicks import competing, dev, neutral, request_context, rework, testdesign
from nicks.config import Settings
from test_release_v0412 import fixture, REQUIREMENT


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = mock.patch.dict(os.environ, NICKS_HOME=str(self.root/'home'), NICKS_NO_UPDATE_CHECK='1')
        env.start(); self.addCleanup(env.stop)
        self.db, self.plan, self.job = fixture(self.root)
        self.settings = Settings()

    def freeze_test(self, source, status='accepted'):
        rel = 'nicks_adversarial/contract/test_case.py'; tid = 'test_case.C.test_case'
        frozen = testdesign.adv_dir(self.plan)/'frozen'; (frozen/'contract').mkdir(parents=True, exist_ok=True)
        (frozen/'contract/test_case.py').write_bytes(source.encode())
        man = dict(files={rel:dev._sha(source)}, tests={tid:dict(file=rel, category='contract', status=status,
                   basis='request', quote=REQUIREMENT)}, frozen_at=0, rationale='Fixture approval')
        raw = json.dumps(man)
        (frozen/'manifest.json').write_text(raw)
        self.plan['detail']['adversarial'] = dict(status='frozen',manifest_sha256=dev._sha(raw))
        return tid

    def integrated(self):
        with mock.patch.object(dev, 'ensure_state', return_value=(self.root/'repo/.git', self.root/'repo', self.plan['head'])), \
             mock.patch.object(dev, 'verify', return_value={'passed':True,'runs':[]}), \
             mock.patch.object(dev, 'integration_commands', return_value=[]), \
             mock.patch.object(dev, '_event'), mock.patch.object(dev, 'write_plan_md'), \
             mock.patch('nicks.sandbox.wrap', side_effect=lambda argv, **_: argv):
            return dev._verify_integration(self.db,self.settings,self.plan)

    def test_missing_accepted_import_blocks_integration(self):
        tid = self.freeze_test('import missing_fixture_module\nimport unittest\nclass C(unittest.TestCase):\n def test_case(self): pass\n')
        result = self.integrated()
        self.assertFalse(result['passed'])
        self.assertIn(tid, result['adversarial_contract_failed'])
        self.assertEqual(self.db.set_dev_plan.call_args.kwargs['status'],'integration-failed')

    def test_missing_accepted_setupclass_blocks_integration(self):
        tid = self.freeze_test('import unittest\nclass C(unittest.TestCase):\n @classmethod\n def setUpClass(cls): raise RuntimeError("fixture failure")\n def test_case(self): pass\n')
        result = self.integrated()
        self.assertFalse(result['passed'])
        self.assertIn(tid, result['adversarial_contract_failed'])

    def test_missing_uncertain_import_remains_nonblocking(self):
        self.freeze_test('import missing_fixture_module\nimport unittest\nclass C(unittest.TestCase):\n def test_case(self): pass\n', 'uncertain')
        self.assertTrue(self.integrated()['passed'])

    def test_reported_accepted_success_and_skip_remain_nonblocking(self):
        for statement in ('pass','self.skipTest("explicit skip")'):
            with self.subTest(statement=statement):
                self.freeze_test('import unittest\nclass C(unittest.TestCase):\n def test_case(self): '+statement+'\n')
                self.assertTrue(self.integrated()['passed'])

    def quote(self, text, planned=False):
        rel='nicks_adversarial/contract/test_case.py'; tid='test_case.C.test_case'
        source='import unittest\nclass C(unittest.TestCase):\n def test_case(self): self.fail()\n'
        result=dict(results={} if planned else {tid:'FAIL'},tails={},finished=True,
                    load_errors={rel:{'type':'ModuleNotFoundError','name':'newfeature'}} if planned else {})
        entries={'tests':[dict(id=tid,file=rel,basis='request',quote=text,category='contract')]}
        with mock.patch.object(testdesign,'run_tests',return_value=result):
            return testdesign.validate(self.plan,{rel:source},entries,self.settings)['tests'][tid]['status']

    def test_changed_quotes_are_not_verbatim(self):
        for text in (REQUIREMENT.lower(), REQUIREMENT.replace(' ', '  '), '\t'+REQUIREMENT, REQUIREMENT+' `'):
            for planned in (False,True):
                with self.subTest(text=text,planned=planned):
                    self.assertEqual(self.quote(text,planned),'uncertain')

    def test_exact_binding_quotes_and_substrings_are_accepted(self):
        for text in (REQUIREMENT, 'negative integer inputs'):
            for planned in (False,True):
                with self.subTest(text=text,planned=planned):
                    self.assertEqual(self.quote(text,planned),'accepted')

    def packet(self, stage='comparison-review', responses=()):
        root=self.root/'competing'; (root/'comparison').mkdir(parents=True,exist_ok=True)
        (root/'comparison/index.json').write_text('{}')
        record=dict(baseline=self.plan['head'],engine={'provider':'claude','model':'claude-haiku-5-5'},
                    requirements=competing._requirements(self.plan))
        task=self.db.dev_tasks.return_value[0]
        return competing._review_packet(root,stage,self.plan,task,record,responses)

    def invoke_claude(self, packet, prompt='Review the supplied PACKET.', material=()):
        """Exercise the real ClaudeRunner admission/command/serialization; only provider process is mocked."""
        calls=[]; cred=self.root/'credential.json';cred.write_text('{}')
        model='claude-haiku-5-5'
        def process(cmd, snapshot, env, actual, raw, err, *args):
            wire=json.dumps({'input':actual,'metadata':cmd},ensure_ascii=True)
            request_context.check(actual,cmd)
            calls.append(wire)
            raw.write_text(json.dumps({'type':'system','subtype':'init','model':model,'tools':[],'mcp_servers':[]})+'\n'+
                json.dumps({'type':'result','subtype':'success','result':'Decision: approve','modelUsage':{model:{}}})+'\n')
            err.write_text('')
            return 0,False,0,None
        with ExitStack() as stack:
            for name,value in [('bwrap_path','/usr/bin/bwrap'),('check_claude_subscription',None),
                               ('claude_credentials',cred),('write_back_credentials',[])]:
                stack.enter_context(mock.patch.object(neutral,name,return_value=value))
            stack.enter_context(mock.patch.object(neutral,'wrap',side_effect=lambda argv,**_:argv))
            stack.enter_context(mock.patch.object(neutral,'run_supervised',side_effect=process))
            stack.enter_context(mock.patch('nicks.billing.require'))
            stack.enter_context(mock.patch('nicks.billing.model_allowed',return_value=(True,'')))
            result=competing.ClaudeCompetitor(model,self.settings,[packet.parent,*material]).run(
                prompt,self.root/'repo',self.root/('call-'+packet.parent.name),60)
        return result,calls

    def test_claude_review_stages_receive_complete_mandatory_packet(self):
        self.plan['request'] += 'Preserve every original user obligation. '*1400
        accepted=self.plan['detail']['intake']; path=Path(accepted['spec_file'])
        spec=json.loads(path.read_bytes());spec['original_request']=self.plan['request']
        raw=(json.dumps(spec)+'\r\n').encode();path.write_bytes(raw);accepted['spec_id']=dev._sha(raw)
        self.plan['manifest']['tasks'][0]['context']='Required context. '*4000
        self.plan['manifest']['tasks'][0]['acceptance'].append('ACCEPTANCE_AT_END: preserve signed subtraction.')
        for stage in ('comparison-review','challenge-P','challenge-Q','reconciliation','repair-ratification'):
            with self.subTest(stage=stage):
                path=self.packet(stage,[('comparison-review','Previous finding\r\nRetain this exact response.')])
                self.assertGreater(path.stat().st_size,40000)
                self.assertGreater(path.read_bytes().decode().index(REQUIREMENT),40000)
                self.assertGreater(path.read_bytes().decode().index('ACCEPTANCE_AT_END'),40000)
                result,calls=self.invoke_claude(path)
                self.assertTrue(result.ok,result.error)
                self.assertEqual(len(calls),1)
                sent=json.loads(calls[0])['input']
                self.assertIn(path.read_bytes().decode(),sent)
                self.assertIn(REQUIREMENT,sent)
                self.assertIn('ACCEPTANCE_AT_END',sent)
                self.assertNotIn('packet.md TRUNCATED',sent)

    def test_oversized_mandatory_packet_fails_before_inference(self):
        path=self.packet();path.write_text('Mandatory requirement. '*40000)
        result,calls=self.invoke_claude(path)
        self.assertFalse(result.ok)
        self.assertEqual(calls,[])
        self.assertEqual(result.dispatch_state,'pre-inference-rejected')

    def test_serialized_size_limit_rejects_before_inference(self):
        path=self.packet();path.write_text('\U0001f600'*50000)
        self.assertLess(path.stat().st_size,competing.INLINE_BYTES)
        result,calls=self.invoke_claude(path)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_class,'request_error')
        self.assertEqual(result.dispatch_state,'pre-inference-rejected')
        self.assertEqual(calls,[])

    def test_crlf_packet_reuses_exact_bytes_and_detects_changes(self):
        responses=[('comparison-review','First original line.\r\nSecond original line.\r\n')]
        path=self.packet(responses=responses);original=path.read_bytes()
        self.assertIn(b'\r\n',original)
        self.assertEqual(self.packet(responses=responses).read_bytes(),original)
        for changed in (original.replace(b'First original',b'Forged original'), original.replace(b'\r\n',b'\n')):
            path.write_bytes(changed)
            with self.assertRaisesRegex(dev.DevError,'changed after freeze'):
                self.packet(responses=responses)

    def test_rendered_verification_tail_has_one_copy_and_keeps_frozen_data(self):
        tail='Exact Unicode evidence: ä\r\n'*140
        run=self.job['params']['development_verification']['integration']['runs'][0]
        run.update(full_log='First complete log line.\r\n'+tail,output_tail=tail)
        run['delivered_sha256']=dev._sha(run['full_log'])
        self.job['params']['verification_rendering']=1
        original=deepcopy(self.job)
        text=rework.packet(self.job,include_requirements=False)
        self.assertEqual(text.count(json.dumps(tail,ensure_ascii=False)[1:-1]),1)
        self.assertIn(json.dumps(run['full_log'],ensure_ascii=False),text)
        self.assertEqual(self.job,original)
        run['full_log']+='tampered'
        with self.assertRaisesRegex(dev.DevError,'integrity'):
            rework.packet(self.job,include_requirements=False)

    def test_distinct_and_legacy_tails_remain_verbatim(self):
        run=self.job['params']['development_verification']['integration']['runs'][0]
        run['output_tail']='A distinct original tail with different line endings.\n'
        self.job['params']['verification_rendering']=1
        text=rework.packet(self.job,include_requirements=False)
        self.assertIn(json.dumps(run['output_tail'],ensure_ascii=False),text)
        self.job['params'].pop('verification_rendering')
        run['output_tail']=run['full_log']
        text=rework.packet(self.job,include_requirements=False)
        self.assertEqual(text.count(json.dumps(run['full_log'],ensure_ascii=False)),2)

    def test_new_job_packet_compacts_logs_without_mutating_records(self):
        from nicks import packet, review
        from nicks.db import DB
        tail='Exact original evidence.\r\n'*160
        run=self.job['params']['development_verification']['integration']['runs'][0]
        run.update(full_log='Beginning.\r\n'+tail,output_tail=tail)
        run['delivered_sha256']=dev._sha(run['full_log'])
        original=deepcopy(self.job['params'])
        db=DB(self.root/'home/nicks.db');self.addCleanup(db.close)
        jid=review.create_job(db,self.job['snapshot'],'Fixture prompt',self.settings,self.job['params'])
        saved=db.get_job(jid)['params']
        self.assertEqual(saved['verification_rendering'],1)
        self.assertEqual(saved['development_verification'],original['development_verification'])
        text=packet.write_packet(db,jid,self.settings).read_text()
        escaped=json.dumps(tail,ensure_ascii=False)[1:-1]
        self.assertEqual(text.count(escaped),1)
        self.assertEqual(db.get_job(jid)['params'],saved)
        # A historical job lacks the rendering marker and keeps its original layout.
        saved.pop('verification_rendering')
        db.execute('UPDATE jobs SET params=? WHERE id=?',(json.dumps(saved),jid))
        text=packet.write_packet(db,jid,self.settings).read_text()
        self.assertEqual(text.count(escaped),2)

    def test_short_tail_references_never_increase_serialized_input(self):
        for size in (1,80,140,180,256):
            for content in ('x','ä','\r\n'):
                original={'integration':{'runs':[dict(full_log='prefix'+content*size,output_tail=content*size)]}}
                before=json.dumps(original,indent=2,ensure_ascii=False)
                after=json.dumps(dev.verification_view(original),indent=2,ensure_ascii=False)
                with self.subTest(size=size,content=content):
                    self.assertLessEqual(request_context.sizes(after)['serialized_bytes'],
                                         request_context.sizes(before)['serialized_bytes'])


if __name__=='__main__':
    unittest.main()
