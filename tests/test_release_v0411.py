"""Published offline regressions: no credentials, providers or private fixtures."""
from copy import deepcopy
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from nicks import auto_rework, cli, dev, intake, request_context, rework, update

EXCLUSION = 'Do not change addition, even when repairing subtraction.'


def fixture(root, size=0):
    request = ('Original requirement marker. ' + 'Preserve signed arithmetic and its tests. ' * size
               if size else 'Add signed subtraction.')
    spec = {key: [] for key in intake.FIELDS}
    spec.update(original_request=request, behavior=['Subtract signed integers.'], exclusions=[EXCLUSION])
    raw = (json.dumps(spec, ensure_ascii=False, indent=2) + '\r\n').encode()
    path = root / 'feature-spec.json'; path.write_bytes(raw)
    task = dict(id='T1', story='S1', goal='Implement signed subtraction.', context_files=['calc.py'],
                scope=['calc.py'], acceptance=['subtract(-2, 3) == -5'], verify=['python3 -m unittest'],
                out_of_scope=['Multiplication'], depends_on=[], context='Preserve the public interface.')
    manifest = dict(feature='Signed arithmetic', stories=[dict(id='S1', title='Subtract',
                    acceptance=['Keep arbitrary precision.'])], tasks=[task])
    plan = dict(id='parent', request=request, manifest=manifest, base_sha='a'*40, head='b'*40,
                dir=str(root), detail={'intake': dict(id='accepted', status='accepted', path=str(path),
                    spec_file=str(path), spec_id=intake.digest(raw), approval='explicit')})
    db = mock.Mock()
    db.dev_tasks.return_value = [dict(task_id='T1', spec=task, status='verified', result={})]
    db.dev_plan.return_value = plan
    frozen = auto_rework.metadata(db, plan, None)
    contract = dict(version=1, id='correction', original_request=request, original_requirements=frozen,
                    parent=dict(head='b'*40, tree='c'*40, job='rejected'),
                    blockers=[dict(id='B1', evidence='Signed subtraction returns an absolute value.')],
                    previous_verdict='REJECT: fix B1; retain all existing behavior.',
                    obligations=[dict(task='T1', acceptance=task['acceptance'], verify=task['verify'],
                                      scope=task['scope'])], integration_verify=['python3 -m unittest'],
                    scope=rework.SCOPE, deadline=1234567890, repository=str(root))
    return db, plan, contract


def prompt_measurements(root):
    db, plan, contract = fixture(root, size=3000)
    child = dict(plan, id='child', request=rework.delivery_request(contract), detail={'rework': contract})
    db.dev_plan.return_value = child
    prompts = {'delivery': rework.delivery_request(contract),
               'implementation': dev.build_task_prompt(child, plan['manifest']['tasks'][0]),
               'review': dev.review_brief(db, child, ['T1'])}
    return {key: dict(request_context.sizes(value), original_request_copies=value.count(plan['request']))
            for key, value in prompts.items()}


class RequirementsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db, self.plan, self.contract = fixture(self.root)

    def test_historical_delivery_identity_is_unchanged(self):
        self.contract['repository'] = '/repo'
        self.assertEqual(hashlib.sha256(rework.delivery_request(self.contract).encode()).hexdigest(),
                         'bd4ed61498fc2a3b98a66476b9e2726e1e5e0323b4b37cdf0fd40ae5e765da4b')

    def test_new_delivery_is_compact_and_deterministic_after_contract_reload(self):
        _, plan, contract = fixture(self.root, size=3000)
        contract['context_rendering'] = 1
        before = deepcopy(contract)
        request = rework.delivery_request(contract)
        self.assertEqual(request.count(plan['request']), 1)
        self.assertLess(request_context.sizes(request)['serialized_bytes'], 200000)
        self.assertEqual(request, rework.delivery_request(json.loads(json.dumps(contract, sort_keys=True))))
        self.assertEqual(contract, before)

    def test_initial_shorty_receives_validated_clarification_only_exclusion(self):
        prompt = dev.build_task_prompt(self.plan, self.plan['manifest']['tasks'][0])
        self.assertIn(EXCLUSION, prompt)
        self.assertIn(self.plan['detail']['intake']['spec_id'], prompt)
        Path(self.plan['detail']['intake']['spec_file']).write_text('changed')
        with self.assertRaises((dev.PlanError, dev.DevError)):
            dev.build_task_prompt(self.plan, self.plan['manifest']['tasks'][0])

    def test_invalid_specification_does_not_mark_a_worker_running(self):
        Path(self.plan['detail']['intake']['spec_file']).write_text('changed')
        self.db.dev_attempts.return_value = []
        settings = mock.Mock(dev_max_attempts=1, dev_max_impl_failures=2)
        pool = mock.Mock()
        with self.assertRaises((dev.PlanError, dev.DevError)):
            dev._execute(self.db, settings, self.plan,
                         {'task_id': 'T1', 'spec': self.plan['manifest']['tasks'][0]}, pool, lambda _: None)
        self.db.set_dev_task.assert_not_called()
        pool.pick.assert_not_called()

    def test_rendered_references_preserve_exact_code_and_distinct_text(self):
        from nicks.requirements_context import Renderer
        body = 'def f():\r\n    return "Original user requirements: do not replace templates"\r\n' * 3
        changed = body + '# Distinct obligation: retain this exact line.\r\n'
        original = {'source': body, 'same_source': body, 'different_source': changed}
        shown = json.loads(Renderer().json(original, 'context'))
        self.assertEqual(shown['different_source'].encode(), changed.encode())
        # Sorted rendering first emits the identical body at same_source.
        self.assertEqual(shown['same_source'].encode(), body.encode())
        self.assertEqual(shown['source'], '[Same exact text as context.same_source]')
        self.assertEqual(original['source'].encode(), body.encode())

    def test_equal_frozen_records_share_one_rendered_value(self):
        from nicks.requirements_context import Renderer
        renderer = Renderer()
        original = self.contract['original_requirements']
        renderer.json(original, 'original frozen requirements')
        repeated = json.loads(renderer.json(deepcopy(original), 'second frozen requirements'))
        self.assertEqual(repeated, {'same_exact_value_as': 'original frozen requirements'})
        changed = deepcopy(original); changed['specs']['T1']['out_of_scope'].append('Do not add division.')
        self.assertIn('Do not add division.', renderer.json(changed, 'distinct frozen requirements'))

    def test_completed_reviews_and_interrupted_reconciliation_do_not_dispatch(self):
        self.db.get_job.return_value = {'id': 'existing', 'prompt': 'immutable original prompt'}
        self.db.slots.return_value = [{'status': 'done'}] * 3
        with mock.patch('nicks.cli._dev_council') as council:
            auto_rework._review(self.db, mock.Mock(), self.plan,
                               {'job': 'existing', 'contract': self.contract}, self.root,
                               lambda _: None, frozen=self.contract['original_requirements'])
            council.assert_not_called()
        self.db.latest_decision.return_value = None
        folder = self.root / 'reconciliation'; folder.mkdir()
        receipt = folder / 'started.json'; receipt.write_text('{"original": true}')
        with mock.patch('nicks.policy.RoleRunner') as runner, self.assertRaisesRegex(dev.DevError, 'interrupted'):
            auto_rework._reconcile(self.db, mock.Mock(), {'id': 'existing'}, self.contract, self.root)
        runner.assert_not_called()
        self.assertEqual(receipt.read_text(), '{"original": true}')

    def test_child_implementation_and_review_render_original_request_once(self):
        for key, row in prompt_measurements(self.root).items():
            if key == 'delivery':
                continue  # Historical delivery identity must remain byte-identical.
            with self.subTest(stage=key):
                self.assertEqual(row['original_request_copies'], 1)
                self.assertLess(row['serialized_bytes'], request_context.LIMIT - request_context.HEADROOM)

    def test_rendering_keeps_contract_and_all_distinct_obligations(self):
        before = deepcopy(self.contract)
        child = dict(self.plan, request=rework.delivery_request(self.contract), detail={'rework': self.contract})
        self.db.dev_plan.return_value = child
        for prompt in (dev.build_task_prompt(child, self.plan['manifest']['tasks'][0]),
                       dev.review_brief(self.db, child, ['T1'])):
            for value in (EXCLUSION, 'B1', 'Keep arbitrary precision.', 'subtract(-2, 3) == -5',
                          'python3 -m unittest', 'Multiplication', self.contract['previous_verdict']):
                self.assertIn(value, prompt)
        self.assertEqual(self.contract, before)

    def test_first_manual_rework_freezes_approved_specification_and_reuses_contract(self):
        repo = self.root / 'repo'; repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo), '-c', 'user.name=Test',
                '-c', 'user.email=test@example.invalid', '-c', 'commit.gpgsign=false', *args],
                stderr=subprocess.DEVNULL, text=True).strip()
        git('init', '-q'); (repo / 'calc.py').write_text('pass\n'); git('add', '.')
        git('commit', '-qm', 'baseline'); head = git('rev-parse', 'HEAD')
        self.plan['head'] = head
        self.plan['detail']['integration'] = dict(head=head, passed=True)
        parent = (self.plan, {'id': 'job', 'snapshot': {'head_tree': git('rev-parse', 'HEAD^{tree}')}},
                  repo / '.git', {'round': 1, 'artifact': 'artifact'}, self.contract['blockers'], 'REJECT')
        with mock.patch('nicks.architect.durable_state', return_value=self.root / 'state'), \
             mock.patch.object(rework, '_parent', return_value=parent), \
             mock.patch.object(rework, 'nq_round_hash', return_value='evidence'), \
             mock.patch.object(dev, 'integration_commands', return_value=['python3 -m unittest']), \
             mock.patch.dict(os.environ, NICKS_DELIVERY_HOST='0'):
            contract, ref = rework.prepare(self.db, mock.Mock(), 'parent', 'job', 60)
            self.assertEqual(contract['original_requirements']['approved_specification'],
                             self.contract['original_requirements']['approved_specification'])
            raw = Path(ref['path']).read_bytes()
            again, again_ref = rework.prepare(self.db, mock.Mock(), 'parent', 'job', 60)
            self.assertEqual((again, again_ref), (contract, ref))
            self.assertEqual(Path(ref['path']).read_bytes(), raw)
            child = dict(self.plan, request=rework.delivery_request(contract), detail={'rework': contract})
            self.db.dev_plan.return_value = child
            self.assertIn(EXCLUSION, dev.build_task_prompt(child, self.plan['manifest']['tasks'][0]))
            self.assertIn(EXCLUSION, dev.review_brief(self.db, child, ['T1']))
            child['id'] = 'child'
            second = (child, {'id': 'second', 'snapshot': parent[1]['snapshot']}, repo / '.git',
                      {'round': 1, 'artifact': 'second-artifact'}, self.contract['blockers'], 'REJECT again')
            with mock.patch.object(rework, '_parent', return_value=second):
                descendant, _ = rework.prepare(self.db, mock.Mock(), 'child', 'second', 60)
            self.assertEqual(descendant['original_requirements'], contract['original_requirements'])

    def test_manual_rework_refuses_changed_clarification_before_any_host_call(self):
        # Rendering a saved child must verify its inherited bytes too.
        self.contract['original_requirements']['approved_specification']['text'] += ' '
        child = dict(self.plan, detail={'rework': self.contract})
        self.db.dev_plan.return_value = child
        with self.assertRaisesRegex(dev.DevError, 'identity mismatch'):
            dev.build_task_prompt(child, self.plan['manifest']['tasks'][0])
        with self.assertRaisesRegex(dev.DevError, 'identity mismatch'):
            dev.review_brief(self.db, child, ['T1'])


class UpdateBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.dict(os.environ, XDG_CACHE_HOME=self.tmp.name, NICKS_NO_UPDATE_CHECK='0',
                                NICKS_HOST='codex', _NICKS_UPDATE_CHECKED='', NICKS_DELIVERY_HOST='')
        patch.start(); self.addCleanup(patch.stop)
        update.cache_dir().mkdir()
        self.latest = dict(tag='v0.4.11', version='0.4.11', type='tag', sha='a'*40)

    def test_explicit_retry_after_failed_background_check_is_immediate(self):
        with mock.patch.object(update, '_bounded_fetch', side_effect=update.UpdateError('offline')):
            update._refresh({})
        with mock.patch.object(update, '_bounded_fetch', return_value=self.latest) as fetch:
            self.assertTrue(update.check('0.4.10')['update_available'])
            fetch.assert_called_once()

    def test_explicit_retry_after_launch_failure_and_expired_reservation(self):
        with mock.patch.object(update.subprocess, 'Popen', side_effect=OSError('cannot start')):
            update.automatic(['--version'])
        with mock.patch.object(update, '_bounded_fetch', return_value=self.latest) as fetch:
            update.check('0.4.10'); fetch.assert_called_once()
        value = update._read(); value.update(lease='old', lease_until=time.time()-1)
        update._write(value)
        with mock.patch.object(update, '_bounded_fetch', return_value=self.latest) as fetch:
            update.check('0.4.10'); update.refresh_worker('old')
            fetch.assert_called_once()

    def test_starting_background_check_is_not_duplicated_even_with_force(self):
        with mock.patch.object(update.subprocess, 'Popen'):
            update.automatic(['--version'])
        with mock.patch.object(update, '_bounded_fetch') as fetch:
            with self.assertRaisesRegex(update.UpdateError, 'pending'): update.check('0.4.10', force=True)
            fetch.assert_not_called()

    def test_forced_cli_lookup_never_bypasses_installation_safety(self):
        with mock.patch('nicks.__version__', '0.4.10'), \
             mock.patch.object(update, '_bounded_fetch', return_value=self.latest) as fetch, \
             mock.patch.object(update, 'install', side_effect=update.UpdateError('local changes')) as install:
            update.check('0.4.10')
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(['update', '--check', '--force', '--json']), 0)
            self.assertTrue(json.loads(out.getvalue())['update_available'])
            install.assert_not_called()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(['update', '--force', '--json']), 1)
            self.assertEqual(json.loads(out.getvalue())['error'], 'local changes')
            self.assertEqual(fetch.call_count, 3)
            install.assert_called_once()

    def test_network_deadline_remains_bounded(self):
        self.assertGreater(update.TIMEOUT, 2)
        self.assertLessEqual(update.TIMEOUT, 15)
        stop = threading.Event()
        with mock.patch.object(update, 'fetch_latest', side_effect=lambda: stop.wait(5)), \
             mock.patch.object(update, 'TIMEOUT', .02):
            start = time.monotonic()
            try:
                with self.assertRaisesRegex(update.UpdateError, 'timed out'): update._bounded_fetch()
                self.assertLess(time.monotonic()-start, .5)
            finally:
                stop.set()

    def test_force_bypasses_success_cache_but_not_an_active_check(self):
        with mock.patch.object(update, '_bounded_fetch', return_value=self.latest) as fetch:
            update.check('0.4.10'); update.check('0.4.10')
            self.assertEqual(fetch.call_count, 1)
            update.check('0.4.10', force=True)
            self.assertEqual(fetch.call_count, 2)
            with update._lock(update.cache_dir() / 'updates.lock') as acquired:
                self.assertTrue(acquired)
                with self.assertRaises(update.UpdateError): update.check('0.4.10', force=True)
            self.assertEqual(fetch.call_count, 2)

    def test_identical_notices_are_not_repeated_by_sibling_invocations(self):
        with mock.patch.object(update, '_bounded_fetch', return_value=self.latest): update.check('0.4.10')
        out = io.StringIO()
        with mock.patch('nicks.__version__', '0.4.10'), contextlib.redirect_stderr(out):
            for _ in range(3):
                with mock.patch.dict(os.environ, _NICKS_UPDATE_CHECKED=''):
                    update.automatic(['--version'])
        self.assertEqual(out.getvalue().count('Update available'), 1)

    def test_update_json_describes_the_resulting_installation(self):
        out = io.StringIO()
        with mock.patch('nicks.__version__', '0.4.10'), \
             mock.patch.object(update, '_bounded_fetch', return_value=self.latest), \
             mock.patch.object(update, 'install', return_value=Path(self.tmp.name)), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(['update', '--json']), 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result['previous_version'], '0.4.10')
        self.assertEqual(result['installed'], '0.4.11')
        self.assertFalse(result['update_available'])


if __name__ == '__main__':
    unittest.main()
