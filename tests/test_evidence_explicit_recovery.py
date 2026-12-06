"""One-shot authorization and final-output crash recovery, without inference."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nicks import evidence_delivery as delivery, evidence_recovery as recovery
from test_evidence_ack_recovery import DeliveryFixture, EvilResult


class ExplicitRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = DeliveryFixture(Path(self.tmp.name))

    def exhaust(self):
        self.f.replies = ['bad first', 'bad retry']
        self.assertFalse(self.f.run().ok)
        return self.f.steps()[-1]

    def test_exact_grant_recovers_once_preserving_automatic_reservation(self):
        f = self.f
        failed = self.exhaust()
        automatic = (f.store / 'ack-retry.json').read_bytes()
        grant = recovery.authorize(f.store, failed, f.scope, 'user requested recovery')
        grant_bytes = Path(grant['path']).read_bytes()
        self.assertTrue(recovery.authorize(f.store, failed, f.scope, 'user requested recovery')['reused'])
        result = f.run()
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(f.calls), 4)
        self.assertTrue(f.verify())
        self.assertEqual((f.store / 'ack-retry.json').read_bytes(), automatic)
        self.assertEqual(Path(grant['path']).read_bytes(), grant_bytes)
        self.assertTrue(recovery.authorize(f.store, failed, f.scope, 'user requested recovery')['used'])
        self.assertTrue(f.run().ok)
        self.assertEqual(len(f.calls), 4)

    def test_explicit_retry_failure_does_not_grant_another_attempt(self):
        f = self.f
        failed = self.exhaust()
        recovery.authorize(f.store, failed, f.scope, 'user requested recovery')
        f.replies = ['bad explicit retry']
        self.assertFalse(f.run().ok)
        recovery.authorize(f.store, failed, f.scope, 'user requested recovery')
        self.assertFalse(f.run().ok)
        self.assertEqual(len(f.calls), 3)

    def test_failed_explicit_retry_on_later_page_cannot_repeat_on_resume(self):
        f = self.f
        f.replies = ['bad first page', f.ack(f.required),
                     json.dumps({'requests': [f.optional]}), 'bad later page']
        self.assertFalse(f.run().ok)
        failed = f.steps()[-1]
        recovery.authorize(f.store, failed, f.scope, 'authorized later page')
        f.replies = [EvilResult(ok=False, error_class='timeout', error='failed explicit invocation')]
        self.assertFalse(f.run().ok)
        for _ in range(3):
            self.assertFalse(f.run().ok)
        self.assertEqual(len(f.calls), 5)

    def test_grant_rejects_stale_accepted_tampered_and_wrong_scope_steps(self):
        f = self.f
        failed = self.exhaust()
        for directory, scope in [(f.steps()[0], f.scope), (failed, dict(f.scope, member='evil'))]:
            with self.assertRaises(ValueError):
                recovery.authorize(f.store, directory, scope, 'authorized')
        with self.assertRaises(ValueError):
            recovery.authorize(f.store, failed, f.scope, '')
        original = (failed / 'response.txt').read_bytes()
        (failed / 'response.txt').write_text('tampered')
        with self.assertRaises(ValueError):
            recovery.authorize(f.store, failed, f.scope, 'authorized')
        (failed / 'response.txt').write_bytes(original)
        (failed / 'receipt.json').write_text('{}')
        with self.assertRaises(ValueError):
            recovery.authorize(f.store, failed, f.scope, 'authorized')

    def test_explicit_grant_is_consumed_before_uncertain_inference(self):
        f = self.f
        failed = self.exhaust()
        grant = recovery.authorize(f.store, failed, f.scope, 'authorized')
        f.replies = [KeyboardInterrupt('unknown result')]
        with self.assertRaises(KeyboardInterrupt):
            f.run()
        self.assertTrue(Path(grant['path']).with_suffix('.used.json').exists())
        self.assertFalse(f.run().ok)
        self.assertEqual(len(f.calls), 3)

    def test_grant_cannot_be_changed_or_transplanted(self):
        f = self.f
        failed = self.exhaust()
        grant = recovery.authorize(f.store, failed, f.scope, 'authorized')
        with self.assertRaises(ValueError):
            recovery.authorize(f.store, failed, f.scope, 'changed authorization')
        p = Path(grant['path'])
        record = json.loads(p.read_text())
        record['scope']['member'] = 'evil'
        p.write_text(json.dumps(record))
        self.assertFalse(f.run().ok)
        self.assertEqual(len(f.calls), 2)

    def test_native_cli_authorizes_without_inference_and_checks_locked_ballots(self):
        from nicks import cli, nickquisition, policy, review
        f = self.f
        f.scope['stage'] = 'nq1-vote'
        failed = self.exhaust()
        job = {'id': 'job', 'params': {}}
        rnd = {'round': 1, 'artifact': f.artifact}
        args = ['nickquisition', 'retry-page', 'job', '--failed-step',
                str(failed.relative_to(Path(self.tmp.name))), '--reason', 'explicit user request']
        with (patch.object(cli, 'open_db'), patch.object(cli, '_resolve_job', return_value=job),
              patch.object(cli, '_settings'), patch.object(cli, '_restore_policy'),
              patch.object(review, 'job_dir', return_value=Path(self.tmp.name)),
              patch.object(nickquisition, 'current_round', return_value=rnd),
              patch.object(nickquisition, 'ballots', return_value={}) as ballots,
              patch.object(policy, 'RoleRunner', side_effect=AssertionError('no inference runner')),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(cli.main(args), 0)
            self.assertEqual(cli.main(args), 0)
            ballots.return_value = {'neutral': {'sealed': True}}
            self.assertNotEqual(cli.main(args), 0)
            ballots.return_value = {}
            rnd['round'] = 2
            self.assertNotEqual(cli.main(args), 0)
        self.assertEqual(len(f.calls), 2)

    def test_correction_is_budgeted_and_page_ranges_remain_complete(self):
        from nicks import request_context
        from nicks.evidence_bundle import create_bundle, manifest_hash
        f = self.f
        # Force correction to shrink a page into ranges. Both page identity and
        # all original bytes must survive; no truncation is accepted.
        f.bundle = Path(self.tmp.name) / 'large-bundle'
        raw = b'x' * 1600
        f.manifest = create_bundle(f.bundle, f.artifact, [{'label': 'large original', 'data': raw}], page_bytes=2000)
        f.manifest_hash = manifest_hash(f.manifest)
        f.required = f.manifest['documents'][0]['pages'][0]
        original_check = request_context.check
        def small_budget(text, *args, **kwargs):
            if len(text.encode()) > 4000:
                raise ValueError('synthetic request limit')
            return original_check(text, *args, **kwargs)
        f.replies = ['bad']
        with patch.object(request_context, 'check', side_effect=small_budget):
            result = f.run()
        self.assertTrue(result.ok, result.error)
        self.assertTrue(all(len(prompt.encode()) <= 4000 for prompt, _ in f.calls))
        self.assertTrue(f.verify())
        spans = [json.loads((p / 'receipt.json').read_text()).get('page_range')
                 for p in f.steps() if (p / 'receipt.json').exists()]
        spans = [span for span in spans if span]
        self.assertGreaterEqual(len(spans), 2)
        self.assertEqual(spans[0][0], 0)
        self.assertEqual(spans[-1][1], len(raw))
        self.assertTrue(all(a[1] == b[0] for a, b in zip(spans, spans[1:])))


class FinalRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = DeliveryFixture(Path(self.tmp.name))

    def seed_final(self, *, request=False):
        f = self.f
        if request:
            f.replies = [f.ack(f.required), json.dumps({'requests': [f.optional]})]
        real_save = delivery.save
        def crash(path, value):
            real_save(path, value)
            if Path(path).name == 'pending-step.json' and value['kind'] == 'final':
                raise KeyboardInterrupt('saved final before acceptance')
        with patch.object(delivery, 'save', side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                f.run()

    def test_saved_completion_is_reused_without_another_final_call(self):
        f = self.f
        self.seed_final()
        before = (f.steps()[-1] / 'response.txt').read_bytes()
        self.assertTrue(f.run().ok)
        self.assertEqual(len(f.calls), 2)
        self.assertEqual((f.steps()[-1] / 'response.txt').read_bytes(), before)
        self.assertTrue(f.verify())

    def test_saved_request_is_reused_before_delivering_requested_original(self):
        f = self.f
        self.seed_final(request=True)
        result = f.run()
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(f.calls), 4)  # required, saved request, optional, completion
        self.assertTrue(f.verify())

    def test_uncertain_or_failed_final_execution_is_not_replayed(self):
        for failure in [KeyboardInterrupt('unknown'), EvilResult(ok=False, error_class='timeout', error='unknown')]:
            with self.subTest(failure=type(failure).__name__), tempfile.TemporaryDirectory() as root:
                f = DeliveryFixture(Path(root))
                f.replies = [f.ack(f.required), failure]
                if isinstance(failure, BaseException):
                    with self.assertRaises(KeyboardInterrupt):
                        f.run()
                else:
                    self.assertFalse(f.run().ok)
                result = f.run()
                self.assertFalse(result.ok)
                self.assertIn('no duplicate inference', result.error)
                self.assertEqual(len(f.calls), 2)

    def test_malformed_pending_final_is_never_retried(self):
        f = self.f
        f.replies = [f.ack(f.required), f.body]
        self.assertFalse(f.run().ok)
        self.assertFalse(f.run().ok)
        self.assertEqual(len(f.calls), 2)
        self.assertFalse((f.store / 'ack-retry.json').exists())

    def test_tampered_pending_final_is_not_accepted_or_replayed(self):
        f = self.f
        self.seed_final()
        (f.steps()[-1] / 'response.txt').write_text('tampered')
        self.assertFalse(f.run().ok)
        self.assertEqual(len(f.calls), 2)
        self.assertFalse((f.store / 'complete.json').exists())


if __name__ == '__main__':
    unittest.main()
