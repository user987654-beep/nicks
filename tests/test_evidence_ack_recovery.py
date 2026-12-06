"""Offline regression coverage for durable page acknowledgment recovery."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nicks import evidence_delivery as delivery
from nicks.evidence_bundle import create_bundle, manifest_hash
from nicks.evil import EvilResult


class DeliveryFixture:
    def __init__(self, root):
        self.bundle = root / 'bundle'
        self.store = root / 'delivery'
        self.output = root / 'output'
        self.artifact = 'test-artifact'
        self.purpose = 'neutral final vote on the supplied originals'
        self.manifest = create_bundle(self.bundle, self.artifact, [
            {'label': 'required evidence', 'data': b'original required evidence'},
            {'label': 'optional evidence', 'data': b'original optional evidence', 'required': False},
        ])
        self.manifest_hash = manifest_hash(self.manifest)
        self.required = self.manifest['documents'][0]['pages'][0]
        self.optional = self.manifest['documents'][1]['pages'][0]
        self.scope = delivery.production_scope('job', self.artifact, 1, 'neutral', 'vote',
                                               delivery.digest(self.purpose.encode()))
        self.calls = []
        self.replies = []
        self.body = json.dumps({'artifact': self.artifact, 'vote': 'APPROVE',
                                'justification': 'synthetic offline test ballot'})

    def ack(self, page):
        return json.dumps({'ack': page, 'manifest': self.manifest_hash, 'notes': 'page notes'})

    def invoke(self, prompt, directory):
        self.calls.append((prompt, directory))
        page = re.search(r'ORIGINAL EVIDENCE PAGE (\w+) BEGIN', prompt)
        default = self.ack(page[1]) if page else json.dumps({
            'complete': self.manifest_hash, 'response': self.body})
        reply = self.replies.pop(0) if self.replies else default
        if callable(reply):
            reply = reply(prompt, directory)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, EvilResult):
            return reply
        (directory / 'response.txt').write_text(reply, encoding='utf-8')
        return EvilResult(ok=True, model='test-model', tokens_in=10, tokens_out=5)

    def run(self, **kwargs):
        return delivery.run(self.bundle, self.manifest_hash, self.artifact, self.store,
                            self.purpose, self.invoke, identity=lambda: 'openai',
                            scope=self.scope, output=self.output, **kwargs)

    def verify(self):
        return delivery.verify_receipt(self.output / 'delivery-ref.json', self.manifest_hash,
                                       self.artifact, 'neutral', self.body, 'test-model',
                                       scope=self.scope)

    def steps(self):
        return sorted((self.store / 'steps').glob('*'))


class AcknowledgmentRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_malformed_page_responses_receive_one_retry_and_verify(self):
        malformed = [
            '', 'not JSON', 'Premature conclusion:\n{"artifact":"test-artifact","vote":"REJECT"}',
            '{"requests":["some-page"]}', '{"complete":"hash","response":"ballot"}',
            '{"ack":"page","manifest":"hash"}',
            '{"ack":"page","manifest":"hash","notes":42}',
            '{"ack":42,"manifest":null,"notes":"notes"}',
            '{"ack":"page","manifest":"hash","notes":"notes","vote":"APPROVE"}',
            '{"ack":"page","manifest":"hash","notes":"notes"}\n{"requests":["page"]}',
            json.dumps({'ack': 'page', 'manifest': 'hash', 'notes': 'x' * (delivery.MAX_NOTE + 1)}),
        ]
        for i, bad in enumerate(malformed):
            with self.subTest(response=i):
                f = DeliveryFixture(self.root / str(i))
                f.replies = [bad]
                result = f.run()
                self.assertTrue(result.ok, result.error)
                self.assertEqual(len(f.calls), 3)  # bad page, good page, actual completion
                first, retry, final = f.steps()
                self.assertEqual((first / 'response.txt').read_text(), bad)
                self.assertTrue((first / 'protocol-failure.json').exists())
                self.assertFalse((first / 'receipt.json').exists())
                self.assertTrue((retry / 'receipt.json').exists())
                self.assertIn((first / 'prompt.txt').read_bytes(), (retry / 'prompt.txt').read_bytes())
                self.assertIn('TRANSPORT CORRECTION', (retry / 'prompt.txt').read_text())
                self.assertEqual(json.loads((f.store / 'ack-retry.json').read_text())['used'], 1)
                self.assertEqual(result.tokens_in, 30)
                self.assertTrue(f.verify())
                before = {p: p.read_bytes() for p in f.store.rglob('*') if p.is_file()}
                self.assertTrue(f.run().ok)
                self.assertEqual(len(f.calls), 3)
                self.assertEqual(before, {p: p.read_bytes() for p in f.store.rglob('*') if p.is_file()})

    def seed_pending(self, f, response, *, optional=False):
        """Simulate a legacy execution that saved bytes then stopped before acceptance."""
        if optional:
            f.replies = [f.ack(f.required), json.dumps({'requests': [f.optional]}), response]
        else:
            f.replies = [response]
        real_save = delivery.save
        target = f.optional if optional else f.required

        def stop_after_pending(path, value):
            real_save(path, value)
            if Path(path).name == 'pending-step.json' and value.get('page') == target:
                raise KeyboardInterrupt('simulated interruption after durable response')

        with patch.object(delivery, 'save', side_effect=stop_after_pending):
            with self.assertRaises(KeyboardInterrupt):
                f.run()

    def test_legacy_malformed_pending_optional_page_resumes_preserving_originals(self):
        f = DeliveryFixture(self.root)
        self.seed_pending(f, 'Premature ballot:\n' + f.body, optional=True)
        originals = {p: p.read_bytes() for p in f.store.rglob('*') if p.is_file()}
        self.assertFalse((f.store / 'ack-retry.json').exists())
        result = f.run()
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(f.calls), 5)
        for path, content in originals.items():
            self.assertEqual(path.read_bytes(), content, str(path))
        self.assertEqual([s.name for s in f.steps() if (s / 'receipt.json').exists()],
                         ['000001', '000002', '000004', '000005'])
        self.assertTrue(f.verify())

    def test_valid_pending_is_accepted_without_repeating_page_inference(self):
        f = DeliveryFixture(self.root)
        self.seed_pending(f, f.ack(f.required))
        self.assertTrue(f.run().ok)
        self.assertEqual(len(f.calls), 2)
        self.assertFalse((f.store / 'ack-retry.json').exists())
        self.assertTrue(f.verify())

    def test_two_bad_responses_exhaust_shared_allowance_across_resume(self):
        for first, second in [('bad', 'bad'), ('wrong-id', 'bad'), ('bad', 'wrong-id')]:
            with self.subTest(first=first, second=second):
                f = DeliveryFixture(self.root / (first + second))
                wrong = json.dumps({'ack': 'wrong-page', 'manifest': f.manifest_hash, 'notes': ''})
                f.replies = [wrong if x == 'wrong-id' else x for x in (first, second)]
                self.assertFalse(f.run().ok)
                retry = (f.store / 'ack-retry.json').read_bytes()
                for _ in range(2):
                    result = f.run()
                    self.assertFalse(result.ok)
                    self.assertIn('allowance exhausted', result.error)
                self.assertEqual(len(f.calls), 2)
                self.assertEqual((f.store / 'ack-retry.json').read_bytes(), retry)
                self.assertFalse(any((p / 'receipt.json').exists() for p in f.steps()))

    def test_allowance_is_shared_across_pages(self):
        f = DeliveryFixture(self.root)
        f.replies = ['bad', f.ack(f.required), json.dumps({'requests': [f.optional]}), 'bad']
        result = f.run()
        self.assertFalse(result.ok)
        self.assertIn('allowance exhausted', result.error)
        self.assertEqual(len(f.calls), 4)
        self.assertFalse(f.run().ok)
        self.assertEqual(len(f.calls), 4)

    def test_failed_retry_invocation_does_not_get_another_attempt(self):
        f = DeliveryFixture(self.root)
        f.replies = ['bad', EvilResult(ok=False, error_class='timeout', error='test timeout')]
        result = f.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.error_class, 'timeout')
        result = f.run()
        self.assertFalse(result.ok)
        self.assertIn('allowance exhausted after failed invocation', result.error)
        self.assertEqual(len(f.calls), 2)

    def test_interrupted_retry_inference_is_not_replayed(self):
        f = DeliveryFixture(self.root)
        f.replies = ['bad', KeyboardInterrupt('uncertain inference')]
        with self.assertRaises(KeyboardInterrupt):
            f.run()
        result = f.run()
        self.assertFalse(result.ok)
        self.assertIn('no duplicate inference', result.error)
        self.assertEqual(len(f.calls), 2)

    def test_crash_after_retry_reservation_does_not_renew_allowance(self):
        f = DeliveryFixture(self.root)
        f.replies = ['bad']
        real_save = delivery.save

        def stop_after_reservation(path, value):
            real_save(path, value)
            if Path(path).name == 'ack-retry.json':
                raise KeyboardInterrupt('reservation is durable')

        with patch.object(delivery, 'save', side_effect=stop_after_reservation):
            with self.assertRaises(KeyboardInterrupt):
                f.run()
        result = f.run()
        self.assertFalse(result.ok)
        self.assertIn('allowance exhausted', result.error)
        self.assertEqual(len(f.calls), 1)

    def test_valid_retry_pending_survives_crash_without_extra_inference(self):
        f = DeliveryFixture(self.root)
        f.replies = ['bad']
        real_save = delivery.save

        def stop_after_retry_response(path, value):
            real_save(path, value)
            if Path(path).name == 'pending-step.json' and value['execution_dir'] == 2:
                raise KeyboardInterrupt('valid retry saved')

        with patch.object(delivery, 'save', side_effect=stop_after_retry_response):
            with self.assertRaises(KeyboardInterrupt):
                f.run()
        self.assertTrue(f.run().ok)
        self.assertEqual(len(f.calls), 3)  # bad + good page + completion
        self.assertTrue(f.verify())

    def test_expired_deadline_does_not_dispatch_or_reserve_retry(self):
        f = DeliveryFixture(self.root)
        self.seed_pending(f, 'bad')
        with patch.object(delivery.time, 'monotonic', return_value=100):
            result = f.run(deadline=99)
        self.assertFalse(result.ok)
        self.assertIn('time budget exhausted', result.error)
        self.assertEqual(len(f.calls), 1)
        self.assertFalse((f.store / 'ack-retry.json').exists())

    def test_tampered_pending_bytes_or_scope_fail_without_retry(self):
        for target in ('response.txt', 'prompt.txt', 'pending-step.json'):
            with self.subTest(target=target):
                f = DeliveryFixture(self.root / target)
                self.seed_pending(f, 'bad')
                path = f.steps()[0] / target
                if target == 'pending-step.json':
                    value = json.loads(path.read_text())
                    value['scope']['member'] = 'another-judge'
                    path.write_text(json.dumps(value))
                else:
                    path.write_text('tampered bytes')
                result = f.run()
                self.assertFalse(result.ok)
                self.assertEqual(len(f.calls), 1)
                self.assertFalse((f.store / 'ack-retry.json').exists())

    def test_changed_model_on_retry_is_rejected(self):
        f = DeliveryFixture(self.root)
        f.replies = ['bad', EvilResult(ok=True, model='different-model')]
        result = f.run()
        self.assertFalse(result.ok)
        self.assertIn('actual model/provider changed', result.error)
        self.assertFalse(any((p / 'receipt.json').exists() for p in f.steps()))

    def test_pending_requires_successful_model_matching_invocation(self):
        invalid = [None, {}, [], {'ok': False, 'model': 'test-model'},
                   {'ok': 1, 'model': 'test-model'}, {'ok': True, 'model': 'other-model'}]
        for i, value in enumerate(invalid):
            with self.subTest(invocation=value):
                f = DeliveryFixture(self.root / str(i))
                self.seed_pending(f, 'bad')
                path = f.steps()[0] / 'invocation.json'
                if value is None:
                    path.unlink()
                else:
                    path.write_text(json.dumps(value))
                result = f.run()
                self.assertFalse(result.ok)
                self.assertIn('no duplicate inference', result.error)
                self.assertEqual(len(f.calls), 1)
                self.assertFalse((f.store / 'ack-retry.json').exists())

    def test_malformed_actual_completion_does_not_use_page_retry(self):
        f = DeliveryFixture(self.root)
        f.replies = [f.ack(f.required), f.body]
        result = f.run()
        self.assertFalse(result.ok)
        self.assertEqual(len(f.calls), 2)
        self.assertFalse((f.store / 'ack-retry.json').exists())
        self.assertFalse((f.store / 'complete.json').exists())


if __name__ == '__main__':
    unittest.main()
