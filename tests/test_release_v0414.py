"""Offline correction regressions; only stdlib/Git and retained public fixtures."""
from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
import shlex
import tempfile
import time
import unittest
from unittest import mock

from nicks import auto_rework as auto, dev, nickquisition as nq, rework, testdesign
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

    def freeze(self, source, statuses):
        rel = 'nicks_adversarial/contract/test_case.py'
        frozen = testdesign.adv_dir(self.plan)/'frozen'
        (frozen/'contract').mkdir(parents=True, exist_ok=True)
        (frozen/'contract/test_case.py').write_bytes(source.encode())
        tests = {'test_case.'+tid: dict(file=rel, category='contract', status=status,
                 basis='request', quote=REQUIREMENT) for tid, status in statuses.items()}
        raw = json.dumps(dict(files={rel: dev._sha(source)}, tests=tests))
        (frozen/'manifest.json').write_text(raw)
        self.plan['detail']['adversarial'] = dict(status='frozen', manifest_sha256=dev._sha(raw))

    def integrated(self):
        with mock.patch.object(dev, 'ensure_state', return_value=(self.root/'repo/.git', self.root/'repo', self.plan['head'])), \
             mock.patch.object(dev, 'verify', return_value={'passed': True, 'runs': []}), \
             mock.patch.object(dev, 'integration_commands', return_value=[]), \
             mock.patch.object(dev, '_event'), mock.patch.object(dev, 'write_plan_md'), \
             mock.patch('nicks.sandbox.wrap', side_effect=lambda argv, **_: argv):
            return dev._verify_integration(self.db, self.settings, self.plan)

    def exporter(self, close='raise OSError("flush error")', test='pass'):
        return ('import unittest\nclass Exporter:\n def close(self): '+close+'\n'
                'class C(unittest.TestCase):\n @classmethod\n def setUpClass(cls): cls.exporter = Exporter()\n'
                ' @classmethod\n def tearDownClass(cls): cls.exporter.close()\n'
                ' def test_export(self): '+test+'\n')

    def test_teardownclass_flush_failure_blocks_passing_accepted_method(self):
        self.freeze(self.exporter(), {'C.test_export': 'accepted'})
        result = self.integrated()
        self.assertFalse(result['passed'])
        self.assertEqual(result['adversarial_contract_failed'], ['test_case.C.test_export'])
        run = self.db.set_dev_plan.call_args.kwargs['detail']['adversarial']['contract_run']
        self.assertEqual(run['results']['test_case.C.test_export'], 'ok')
        self.assertEqual(run['results']['tearDownClass (test_case.C)'], 'ERROR')
        self.assertIn('flush error', run['tails']['tearDownClass (test_case.C)'])
        self.assertEqual(run['fixture_failures'], {'tearDownClass (test_case.C)': ['test_case.C.test_export']})

    def test_class_fixture_failure_only_affects_its_own_accepted_tests(self):
        source = self.exporter() + 'class Other(unittest.TestCase):\n def test_export(self): pass\n'
        self.freeze(source, {'C.test_export': 'uncertain', 'Other.test_export': 'accepted'})
        self.assertTrue(self.integrated()['passed'])

    def test_class_cleanup_associates_all_affected_accepted_tests(self):
        source = self.exporter(close='pass').replace('cls.exporter = Exporter()',
            'cls.exporter = Exporter(); cls.addClassCleanup(cls.fail_cleanup)')
        source += (' def test_second(self): pass\n @classmethod\n'
                   ' def fail_cleanup(cls): raise OSError("cleanup flush error")\n')
        self.freeze(source, {'C.test_export': 'accepted', 'C.test_second': 'accepted'})
        result = self.integrated()
        self.assertFalse(result['passed'])
        self.assertEqual(result['adversarial_contract_failed'], ['test_case.C.test_export', 'test_case.C.test_second'])

    def test_success_uncertain_only_and_explicit_skip_remain_nonblocking(self):
        for close, status, statement in [('pass', 'accepted', 'pass'),
                ('raise OSError("flush error")', 'uncertain', 'pass'),
                ('raise OSError("flush error")', 'accepted', 'self.skipTest("explicit skip")')]:
            with self.subTest(close=close, status=status, statement=statement):
                self.freeze(self.exporter(close, statement), {'C.test_export': status})
                self.assertTrue(self.integrated()['passed'])

    def correction(self, newline, *, legacy=False):
        command = 'python3 -c ' + shlex.quote('import sys; sys.stdout.buffer.write('+repr((('Verified ä'+newline)*200).encode())+')')
        task = self.db.dev_tasks.return_value[0]
        task.update(status='verified'); task['spec']['verify'] = [command]
        c = dict(id='correction', frozen=auto.metadata(self.db, self.plan, 'T1'),
                 parent=dict(head=self.plan['base_sha'], tree=self.job['params']['rework']['parent']['tree'],
                             job='rejected', round=1, artifact='original-artifact'),
                 blockers=self.job['params']['rework']['blockers'], previous_verdict='original rejection',
                 original_task=deepcopy(task), original_attempts=[], limits={}, deadline=time.time()+3600, test_cmd=None)
        cycle = dict(contract=c, sha256=rework.digest(c), job=self.job['id'], status='reviewing', task='T1')
        ledger = dict(scope='task:T1', limit=1, used=1, cycle=cycle)
        def save_plan(_, **changes): self.plan.update(changes)
        self.db.set_dev_plan.side_effect = save_plan
        self.db.get_job.return_value = None
        self.db.slots.return_value = [dict(status='done')]*3
        if legacy:
            raw = ('$ '+command+'\n'+('Verified ä'+newline)*200).encode()
            path = self.root/'original.log'; path.write_bytes(raw)
            run = dict(command=command, exit_code=0, log=str(path), log_sha256=dev._sha(raw),
                       integrity='verified', full_log=path.read_text(), delivered_sha256=dev._sha(raw),
                       output_tail=('Verified ä'+newline)*200)
            cycle['verification'] = dict(reviewed_head=self.plan['head'], integration=dict(
                head=self.plan['head'], tree=self.job['snapshot']['head_tree'], passed=True, runs=[run]))
            self.job['params'].update(rework=c, development=c['frozen'], development_verification=deepcopy(cycle['verification']),
                                      verification_rendering=1)
            self.db.get_job.return_value = self.job
        return ledger

    def resume(self, ledger):
        c = ledger['cycle']['contract']; packets = []
        def review(db, settings, plan, cycle, wt, log):
            if not db.get_job(cycle['job']):
                self.job['params'].update(rework=c, development=c['frozen'],
                    development_verification=deepcopy(cycle['verification']), verification_rendering=1)
                db.get_job.return_value = self.job
        with ExitStack() as stack:
            for name in ('recover', '_execute', 'integrate_task'):
                stack.enter_context(mock.patch.object(dev, name))
            stack.enter_context(mock.patch.object(dev, 'ensure_state', return_value=(self.root/'repo/.git', self.root/'repo', self.plan['head'])))
            stack.enter_context(mock.patch.object(dev, 'bwrap_path', return_value='/usr/bin/bwrap'))
            stack.enter_context(mock.patch.object(dev, 'wrap', side_effect=lambda argv, **_: argv))
            stack.enter_context(mock.patch.object(rework, 'rejection', return_value=(dict(artifact='original-artifact'), c['blockers'], c['previous_verdict'])))
            stack.enter_context(mock.patch.object(auto, '_review', side_effect=review))
            stack.enter_context(mock.patch.object(auto, '_reconcile', side_effect=lambda *a: packets.append(rework.packet(a[2]))))
            stack.enter_context(mock.patch.object(nq, 'require_council', side_effect=lambda db, jid: rework.packet(db.get_job(jid))))
            stack.enter_context(mock.patch.object(auto, '_judge'))
            stack.enter_context(mock.patch.object(nq, 'verify', return_value=dict(verdict='APPROVED', integrity='ok', delivery_integrity='ok', round=1)))
            stack.enter_context(mock.patch.object(nq, 'publication_ready', return_value=True))
            stack.enter_context(mock.patch.object(auto, '_approved'))
            auto._resume(self.db, self.settings, self.plan['id'], ledger, lambda _: None)
            dev._execute.assert_not_called(); dev.integrate_task.assert_not_called()
        return packets

    def test_new_partial_task_evidence_keeps_lf_crlf_and_cr_bytes(self):
        for newline in ('\n', '\r\n', '\r'):
            with self.subTest(newline=repr(newline)):
                ledger = self.correction(newline)
                packets = self.resume(ledger)
                self.assertEqual(ledger['cycle']['status'], 'approved')
                run = ledger['cycle']['verification']['integration']['runs'][0]
                self.assertEqual(run['full_log'].encode(), Path(run['log']).read_bytes())
                self.assertEqual(dev._sha(run['full_log']), run['delivered_sha256'])
                self.assertIn(json.dumps(run['full_log'], ensure_ascii=False), packets[0])
                self.assertEqual(packets[0].count(json.dumps(run['output_tail'], ensure_ascii=False)[1:-1]), 1)

    def test_new_evidence_rejects_log_changes_before_review(self):
        verify = dev.verify
        def altered(*args, **kwargs):
            result = verify(*args, **kwargs)
            Path(result['runs'][0]['log']).write_bytes(b'changed after command completion')
            return result
        ledger = self.correction('\r\n')
        with mock.patch.object(dev, 'verify', side_effect=altered), \
             self.assertRaisesRegex(dev.DevError, 'log changed after execution'):
            self.resume(ledger)
        self.assertNotIn('verification', ledger['cycle'])
        self.assertIsNone(self.db.get_job.return_value)

    def test_paused_normalized_evidence_recovers_without_repeating_work(self):
        for newline in ('\n', '\r\n', '\r'):
            with self.subTest(newline=repr(newline)):
                ledger = self.correction(newline, legacy=True)
                old_job = deepcopy(self.job); old_verification = deepcopy(ledger['cycle']['verification'])
                artifact = nq.artifact_identity(self.job)
                raw = Path(old_verification['integration']['runs'][0]['log']).read_bytes()
                with mock.patch.object(dev, 'verify', side_effect=AssertionError('verification repeated')):
                    first = self.resume(ledger); second = self.resume(ledger)
                self.assertEqual(ledger['cycle']['status'], 'approved')
                self.assertEqual(first, second)
                self.assertEqual(self.job, old_job)
                self.assertEqual(ledger['cycle']['verification'], old_verification)
                self.assertEqual(nq.artifact_identity(self.job), artifact)
                self.assertIn(json.dumps(raw.decode(), ensure_ascii=False), first[0])
                self.assertEqual(Path(old_verification['integration']['runs'][0]['log']).read_bytes(), raw)

    def test_recovery_rejects_modified_missing_symlinked_or_unrelated_logs(self):
        for change in ('content', 'newlines', 'missing', 'symlink', 'frozen_text', 'digest', 'whole_plan'):
            with self.subTest(change=change):
                self.correction('\r\n', legacy=True)
                run = self.job['params']['development_verification']['integration']['runs'][0]
                path = Path(run['log']); raw = path.read_bytes()
                if change == 'content': path.write_bytes(raw+b'tampered')
                elif change == 'newlines': path.write_bytes(raw.replace(b'\r\n', b'\n'))
                elif change == 'missing': path.unlink()
                elif change == 'symlink':
                    target = self.root/'target.log'; target.write_bytes(raw); path.unlink(); path.symlink_to(target)
                elif change == 'frozen_text': run['full_log'] += 'forged'
                elif change == 'digest': run['log_sha256'] = '0'*64
                elif change == 'whole_plan': self.job['params']['rework']['frozen']['task'] = None
                with self.assertRaises((dev.DevError, OSError)):
                    rework.packet(self.job)
                if path.is_symlink(): path.unlink()


if __name__ == '__main__':
    unittest.main()
