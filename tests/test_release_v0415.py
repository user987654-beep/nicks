"""Offline module-fixture regressions through the actual runner and integration gate."""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock

from nicks import dev, testdesign
from nicks.config import Settings
from nicks.db import DB
from test_release_v0412 import fixture


def csv_test(*, setup='pass', close='pass', cleanup='pass', method='pass', marker='csv'):
    return f'''import csv
import io
import unittest

def event(name):
    with open('callbacks.txt', 'a', encoding='utf-8') as stream:
        stream.write({marker!r} + ':' + name + '\\n')

class Exporter:
    def render(self):
        stream = io.StringIO(newline='')
        csv.writer(stream).writerow(['name', 'value'])
        return stream.getvalue()
    def close(self):
        event('close')
        {close}

exporter = Exporter()

def cleanup():
    event('cleanup')
    {cleanup}

def setUpModule():
    event('setup')
    unittest.addModuleCleanup(event, 'cleanup-last')
    unittest.addModuleCleanup(cleanup)
    {setup}

def tearDownModule():
    event('teardown')
    exporter.close()

class C(unittest.TestCase):
    def test_export(self):
        event('test')
        self.assertEqual(exporter.render(), 'name,value\\r\\n')
        {method}
'''


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = mock.patch.dict(os.environ, NICKS_HOME=str(self.root/'home'), NICKS_NO_UPDATE_CHECK='1')
        env.start(); self.addCleanup(env.stop)
        _, self.seed, _ = fixture(self.root)
        self.settings = Settings(dev_plan_critic=False, dev_adversarial_tests=False, dev_verify_timeout=30)
        self.db = DB(self.root/'home/nicks.db'); self.addCleanup(self.db.close)

    def compare(self, files, events, failures=()):
        """Use identical source bytes with real subprocesses and the real verification jail."""
        trees = [self.root/'runner', self.root/'ordinary']
        for tree in trees:
            tree.mkdir()
            for name, source in files.items():
                path = tree/'nicks_adversarial/contract'/name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(source.encode())
        rels = ['nicks_adversarial/contract/'+name for name in files]
        actual = testdesign.run_tests(trees[0], self.seed, rels, 30)
        # Separate ordinary discovery runs support equal filenames in separate
        # directories, while retaining the same public file-stem test IDs.
        ordinary = [subprocess.run(['python3', '-m', 'unittest', 'discover', '-s',
                    str(Path(rel).parent), '-p', Path(rel).name, '-v'],
                    cwd=trees[1], capture_output=True, text=True, timeout=30) for rel in rels]
        ordinary_errors = ''.join(p.stderr for p in ordinary)
        self.assertTrue(actual['finished'], actual)
        self.assertEqual(actual['load_errors'], {})
        self.assertEqual(any(p.returncode for p in ordinary), bool(failures), ordinary_errors)
        for tree in trees:
            path = tree/'callbacks.txt'
            self.assertEqual(path.read_text().splitlines() if path.exists() else [], events)
        for fixture_id in failures:
            self.assertIn('ERROR: '+fixture_id, ordinary_errors)
            self.assertEqual(actual['results'][fixture_id], 'ERROR')
            self.assertIn('flush error', actual['tails'][fixture_id])
        for tid, outcome in actual['results'].items():
            if outcome in ('ok', 'skipped') and not tid.startswith(('setUpModule ', 'tearDownModule ')):
                self.assertIn('('+tid+')', ordinary_errors)
        return actual

    def integration(self, files, *, admit=False, basis='request'):
        """Frozen accepted/uncertain tests, SQLite, canonical clone and both real gates."""
        manifest = deepcopy(self.seed['manifest'])
        manifest['integration_verify'] = ['python3 -c "assert 2 + 2 == 4"']
        plan = dev.create_plan(self.db, self.settings, self.seed['repo'], 'Export CSV and flush on close.', manifest)
        dev.ensure_state(self.db, plan)
        self.db.set_dev_task(plan['id'], 'T1', 'verified', result={'commit': plan['base_sha']})
        frozen = testdesign.adv_dir(plan)/'frozen'
        digests, tests = {}, {}
        for name, (source, status) in files.items():
            rel = 'nicks_adversarial/contract/'+name
            path = frozen/'contract'/name; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(source.encode()); digests[rel] = dev._sha(path.read_bytes())
            cls = re.search(r'class (\w+)\(unittest.TestCase\)', source)[1]
            tests[Path(name).stem+'.'+cls+'.test_export'] = dict(file=rel, category='contract', status=status,
                basis=basis, quote='Export CSV and flush on close.')
        raw = json.dumps(dict(files=digests, tests=tests)).encode()
        if admit:
            proposed = testdesign.adv_dir(plan)/'generation-1/proposed'
            proposed.parent.mkdir(parents=True)
            frozen.rename(proposed)
            (proposed/'nicks_adversarial').mkdir()
            (proposed/'contract').rename(proposed/'nicks_adversarial/contract')
            validation = testdesign.validate(plan,
                {'nicks_adversarial/contract/'+name: source for name, (source, _) in files.items()},
                {'tests': [dict(id=tid, **rec) for tid, rec in tests.items()]}, self.settings)
            self.assertEqual(set(validation['tests']), set(tests))
            for tid, rec in tests.items():
                self.assertEqual(validation['tests'][tid]['status'], rec['status'], validation)
                self.assertEqual(validation['tests'][tid]['file'], rec['file'])
            self.last_validation = validation
            testdesign.freeze(plan, {'validation': validation,
                'generations': [{'dir': str(proposed.parent)}]}, {}, 'Fixture regression')
            raw = (frozen/'manifest.json').read_bytes()
        else:
            (frozen/'manifest.json').write_bytes(raw)
        detail = dict(plan['detail'], adversarial=dict(status='frozen', manifest_sha256=dev._sha(raw)))
        self.db.set_dev_plan(plan['id'], detail=detail)
        original = {p: p.read_bytes() for p in frozen.rglob('*') if p.is_file()}
        result = dev.verify_integration(self.db, self.settings, self.db.dev_plan(plan['id']))
        saved = self.db.dev_plan(plan['id'])
        self.assertEqual({p: p.read_bytes() for p in original}, original)
        self.assertEqual(saved['detail']['integration']['passed'], result['passed'])
        self.assertEqual(saved['status'], 'integration-verified' if result['passed'] else 'integration-failed')
        self.assertEqual(saved['detail']['adversarial']['contract_run']['head'], result['head'])
        self.assertEqual(saved['detail']['adversarial']['contract_run']['manifest_sha256'], dev._sha(raw))
        self.assertEqual(len(result['runs']), 1)
        self.assertEqual(result['runs'][0]['exit_code'], 0)
        self.assertTrue(Path(saved['detail']['adversarial']['holdout_first_run_path']).is_file())
        return result, saved['detail']['adversarial']['contract_run']

    def test_failing_csv_close_matches_unittest_and_blocks_integration(self):
        source = csv_test(close='raise OSError("flush error in close")')
        result, record = self.integration({'test_csv.py': (source, 'accepted')})
        self.assertFalse(result['passed'])
        actual = self.compare({'test_csv.py': source},
            ['csv:setup', 'csv:test', 'csv:teardown', 'csv:close', 'csv:cleanup', 'csv:cleanup-last'],
            ['tearDownModule (test_csv)'])
        self.assertEqual(actual['results']['test_csv.C.test_export'], 'ok')
        self.assertEqual(record['results'], actual['results'])
        self.assertEqual(record['failed_accepted'], ['test_csv.C.test_export'])
        self.assertEqual(record['fixture_failures'], {'tearDownModule (test_csv)': ['test_csv.C.test_export']})
        self.assertIn('flush error in close', record['tails']['tearDownModule (test_csv)'])

    def test_successful_callbacks_and_cleanup_order_match_unittest(self):
        source = csv_test()
        actual = self.compare({'test_csv.py': source},
            ['csv:setup', 'csv:test', 'csv:teardown', 'csv:close', 'csv:cleanup', 'csv:cleanup-last'])
        self.assertEqual(actual['results'], {'test_csv.C.test_export': 'ok'})
        result, record = self.integration({'test_csv.py': (source, 'accepted')})
        self.assertTrue(result['passed'])
        self.assertEqual(record['failed_accepted'], [])
        self.assertEqual(record['fixture_failures'], {})

    def test_module_is_registered_before_its_top_level_code_executes(self):
        source = 'import sys\nassert sys.modules[__name__].__dict__ is globals()\n' + csv_test()
        self.compare({'test_csv.py': source},
            ['csv:setup', 'csv:test', 'csv:teardown', 'csv:close', 'csv:cleanup', 'csv:cleanup-last'])

    def test_failed_import_does_not_leave_a_partial_module_for_later_tests(self):
        tree = self.root/'load-failure'; tree.mkdir()
        (tree/'test_broken.py').write_text('raise RuntimeError("import failure sentinel")\n')
        (tree/'test_csv.py').write_text('import sys\nassert "test_broken" not in sys.modules\n'+csv_test())
        result = testdesign.run_tests(tree, self.seed, ['test_broken.py','test_csv.py'], 30)
        self.assertTrue(result['finished'])
        self.assertEqual(set(result['load_errors']), {'test_broken.py'})
        self.assertEqual(result['load_errors']['test_broken.py']['type'], 'RuntimeError')
        self.assertIn('import failure sentinel', result['load_errors']['test_broken.py']['trace'])
        self.assertEqual(result['results'], {'test_csv.C.test_export': 'ok'})
        self.assertEqual((tree/'callbacks.txt').read_text().splitlines(),
            ['csv:setup', 'csv:test', 'csv:teardown', 'csv:close', 'csv:cleanup', 'csv:cleanup-last'])

    def test_failed_setup_runs_cleanups_without_test_or_teardown(self):
        source = csv_test(setup='raise OSError("flush error in setup")')
        actual = self.compare({'test_csv.py': source},
            ['csv:setup', 'csv:cleanup', 'csv:cleanup-last'], ['setUpModule (test_csv)'])
        self.assertNotIn('test_csv.C.test_export', actual['results'])
        result, record = self.integration({'test_csv.py': (source, 'accepted')})
        self.assertFalse(result['passed'])
        self.assertEqual(record['fixture_failures'], {'setUpModule (test_csv)': ['test_csv.C.test_export']})
        self.assertEqual(record['failed_accepted'], ['test_csv.C.test_export'])

    def test_cleanup_failure_retains_raw_error_and_blocks_accepted_test(self):
        source = csv_test(cleanup='raise OSError("flush error in cleanup")')
        self.compare({'test_csv.py': source},
            ['csv:setup', 'csv:test', 'csv:teardown', 'csv:close', 'csv:cleanup', 'csv:cleanup-last'],
            ['tearDownModule (test_csv)'])
        result, record = self.integration({'test_csv.py': (source, 'accepted')})
        self.assertFalse(result['passed'])
        self.assertEqual(record['failed_accepted'], ['test_csv.C.test_export'])
        self.assertIn('flush error in cleanup', record['tails']['tearDownModule (test_csv)'])

    def test_uncertain_only_setup_teardown_and_cleanup_failures_remain_nonblocking(self):
        for key in ('setup', 'close', 'cleanup'):
            with self.subTest(callback=key):
                source = csv_test(**{key: 'raise OSError("flush error in '+key+'")'})
                result, record = self.integration({'test_csv.py': (source, 'uncertain')})
                self.assertTrue(result['passed'])
                self.assertEqual(record['failed_accepted'], [])
                self.assertEqual(record['failed_uncertain'], ['test_csv.C.test_export'])
                self.assertEqual(list(record['fixture_failures'].values()), [['test_csv.C.test_export']])

    def test_module_fixtures_are_isolated_and_failures_attributed_to_the_right_tests(self):
        first = csv_test(close='raise OSError("flush error in first module")', marker='first')
        second = csv_test(marker='second')
        self.compare({'test_first.py': first, 'test_second.py': second},
            [prefix+':'+event for prefix in ('first','second')
             for event in ('setup','test','teardown','close','cleanup','cleanup-last')],
            ['tearDownModule (test_first)'])
        result, record = self.integration({'test_first.py': (first, 'uncertain'), 'test_second.py': (second, 'accepted')})
        self.assertTrue(result['passed'])
        self.assertEqual(record['failed_accepted'], [])
        self.assertEqual(record['failed_uncertain'], ['test_first.C.test_export'])
        self.assertEqual(record['fixture_failures'], {'tearDownModule (test_first)': ['test_first.C.test_export']})

    def test_explicit_method_skip_remains_nonblocking_after_teardown_failure(self):
        source = csv_test(method='self.skipTest("explicit skip")', close='raise OSError("flush error")')
        self.compare({'test_csv.py': source},
            ['csv:setup', 'csv:test', 'csv:teardown', 'csv:close', 'csv:cleanup', 'csv:cleanup-last'],
            ['tearDownModule (test_csv)'])
        result, record = self.integration({'test_csv.py': (source, 'accepted')})
        self.assertTrue(result['passed'])
        self.assertEqual(record['results']['test_csv.C.test_export'], 'skipped')
        self.assertEqual(record['failed_accepted'], [])

    def test_same_stem_files_execute_their_own_fixtures_and_attribute_only_the_affected_tests(self):
        first = csv_test(close='raise OSError("flush error in first module")', marker='first')
        second = csv_test(marker='second').replace('class C(', 'class Second(')
        self.compare({'a/test_csv.py': first, 'b/test_csv.py': second},
            [prefix+':'+event for prefix in ('first','second')
             for event in ('setup','test','teardown','close','cleanup','cleanup-last')],
            ['tearDownModule (test_csv)'])
        for status in ('accepted', 'uncertain'):
            with self.subTest(status=status):
                result, record = self.integration({'a/test_csv.py': (first, status),
                                                  'b/test_csv.py': (second, 'accepted')})
                self.assertEqual(result['passed'], status == 'uncertain')
                self.assertEqual(record['failed_accepted'], ['test_csv.C.test_export'] if status == 'accepted' else [])
                self.assertEqual(record['fixture_failures'], {'tearDownModule (test_csv)': ['test_csv.C.test_export']})

    def test_admission_freeze_and_integration_retain_fixture_failures_on_real_test_ids(self):
        for key in ('setup', 'close', 'cleanup'):
            with self.subTest(callback=key):
                source = csv_test(**{key: 'raise OSError("flush error in '+key+'")'})
                result, record = self.integration({'test_csv.py': (source, 'accepted')}, admit=True)
                self.assertFalse(result['passed'])
                self.assertEqual(record['failed_accepted'], ['test_csv.C.test_export'])
                baseline = self.last_validation['tests']['test_csv.C.test_export']
                self.assertEqual(baseline['baseline'], 'ERROR')
                self.assertIn('flush error in '+key, baseline['baseline_tail'])

    def test_admission_preserves_uncertain_and_existing_behavior_semantics(self):
        for key in ('setup', 'close', 'cleanup'):
            for basis, status in (('ambiguous', 'uncertain'), ('existing-behavior', 'rejected')):
                with self.subTest(callback=key, basis=basis):
                    source = csv_test(**{key: 'raise OSError("flush error in '+key+'")'})
                    result, record = self.integration({'test_csv.py': (source, status)}, admit=True, basis=basis)
                    self.assertTrue(result['passed'])
                    self.assertEqual(record['failed_accepted'], [])
                    self.assertEqual(record['failed_uncertain'], ['test_csv.C.test_export'] if status == 'uncertain' else [])

    def test_admission_success_control_and_same_stem_failure_isolation(self):
        first = csv_test(setup='raise OSError("flush error in first module")')
        second = csv_test().replace('class C(', 'class Second(')
        result, record = self.integration({'a/test_csv.py': (first, 'rejected'),
                                          'b/test_csv.py': (second, 'accepted')},
                                         admit=True, basis='existing-behavior')
        self.assertTrue(result['passed'])
        self.assertEqual(record['results'], {'test_csv.Second.test_export': 'ok'})
        self.assertEqual(record['failed_accepted'], [])

    def test_equal_fixture_ids_keep_each_files_raw_evidence(self):
        first = csv_test(close='raise OSError("first flush error")')
        second = csv_test(cleanup='raise OSError("second flush error")').replace('class C(', 'class Second(')
        result, record = self.integration({'a/test_csv.py': (first, 'accepted'),
                                          'b/test_csv.py': (second, 'uncertain')})
        self.assertFalse(result['passed'])
        self.assertEqual(record['failed_accepted'], ['test_csv.C.test_export'])
        self.assertEqual(record['failed_uncertain'], ['test_csv.Second.test_export'])
        self.assertEqual(record['fixture_failures'], {'tearDownModule (test_csv)':
            ['test_csv.C.test_export', 'test_csv.Second.test_export']})
        self.assertEqual(len(record['fixture_errors']), 2)
        for event, path, message in zip(record['fixture_errors'], ('a', 'b'), ('first', 'second')):
            self.assertEqual(event['file'], 'nicks_adversarial/contract/'+path+'/test_csv.py')
            self.assertIn(message+' flush error', event['trace'])


if __name__ == '__main__':
    unittest.main()
