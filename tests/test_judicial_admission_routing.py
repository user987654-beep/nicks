"""Exercise judicial transport against the real serialized execution budget."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nicks import evidence_delivery as delivery
from nicks.evidence_bundle import load_bundle, manifest_hash
from nicks.evil import EvilResult
from nicks.request_context import check, sizes, RUNNER_RESERVE


class AdmittedRunner:
    model = 'test-model'
    provider = 'openai'

    def __init__(self):
        self.calls = []

    def run(self, prompt, snapshot, out, timeout):
        # A mocked model, but the same real admission check as the leaf runner.
        check(prompt, [self.model, []])
        self.calls.append(prompt)
        page = re.search(r'ORIGINAL EVIDENCE PAGE (\w+) BEGIN', prompt)
        root = re.search(r'Immutable evidence manifest: (\w+)\.', prompt)
        if page:
            response = json.dumps({'ack': page[1], 'manifest': root[1], 'notes': 'Original read.'})
        elif root:
            response = json.dumps({'complete': root[1], 'response': 'Independent synthetic assessment.'})
        else:
            response = 'Independent synthetic assessment.'
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / 'response.txt').write_text(response)
        return EvilResult(ok=True, model=self.model)


class JudicialAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.snapshot = self.root / 'snapshot'
        self.snapshot.mkdir()
        self.job = {'id': 'job', 'params': {}, 'snapshot': {'snapshot_dir': str(self.snapshot)}}
        self.runner = AdmittedRunner()

    def run_transport(self, prompt, sources=()):
        with patch('nicks.review.job_dir', return_value=self.root / 'job'), \
             patch('nicks.nickquisition.artifact_identity', return_value=('artifact', {})), \
             patch('nicks.evidence_sources.changed_sources', return_value=list(sources)):
            return delivery.transport(prompt, self.job, 'good', 'investigation', self.runner,
                                      'openai', self.runner.model, self.root / 'output', 60)

    def assert_original(self, prompt):
        paths = list((self.root / 'job').rglob('bundle/manifest.json'))
        self.assertEqual(len(paths), 1)
        manifest = json.loads(paths[0].read_text())
        load_bundle(paths[0].parent, manifest_hash(manifest), 'artifact')
        original = manifest['documents'][0]
        self.assertEqual((paths[0].parent / 'sources' / original['sha256']).read_bytes(), prompt.encode())
        reference = json.loads((self.root / 'output' / 'delivery-ref.json').read_text())
        scope = json.loads(Path(reference['receipt']).read_text())['scope']
        self.assertEqual(scope['member'], 'good')
        self.assertEqual(scope['stage'], 'investigation')
        self.assertTrue(delivery.verify_receipt(
            self.root / 'output' / 'delivery-ref.json', manifest_hash(manifest), 'artifact',
            'good', 'Independent synthetic assessment.', self.runner.model, scope=scope))
        return paths[0].parent, manifest

    def test_small_request_remains_byte_identical_inline(self):
        prompt = 'Review the complete synthetic change: €10, no invented evidence.'
        result = self.run_transport(prompt)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(self.runner.calls, [prompt])
        self.assertFalse((self.root / 'output' / 'delivery-ref.json').exists())

    def test_exact_serialized_boundary_is_inline_and_one_more_byte_is_paged(self):
        from nicks.request_context import LIMIT, HEADROOM
        length = LIMIT - HEADROOM - RUNNER_RESERVE - sizes('')['serialized_bytes']
        prompt = 'x' * length
        check(prompt, pending_metadata=RUNNER_RESERVE)
        self.assertTrue(self.run_transport(prompt).ok)
        self.assertEqual(self.runner.calls, [prompt])
        self.runner.calls.clear()
        result = self.run_transport(prompt + 'x')
        self.assertTrue(result.ok, result.error)
        self.assertGreater(len(self.runner.calls), 1)
        self.assert_original(prompt + 'x')

    def test_raw_size_between_execution_and_transport_limits_is_delivered_losslessly(self):
        prompt = 'x' * 579251
        self.assertLess(len(prompt.encode()), delivery.MAX_REQUEST)
        with self.assertRaises(ValueError):
            check(prompt)
        result = self.run_transport(prompt)
        self.assertTrue(result.ok, result.error)
        self.assertGreater(len(self.runner.calls), 1)
        self.assert_original(prompt)

    def test_unicode_serialization_expansion_uses_bounded_delivery(self):
        prompt = '☃' * 100000
        self.assertLess(len(prompt.encode()), delivery.MAX_REQUEST)
        self.assertGreater(sizes(prompt)['serialized_bytes'], 540000)
        result = self.run_transport(prompt)
        self.assertTrue(result.ok, result.error)
        self.assert_original(prompt)

    def test_json_escaping_expansion_uses_bounded_delivery(self):
        prompt = '\\' * 280000
        result = self.run_transport(prompt)
        self.assertTrue(result.ok, result.error)
        self.assert_original(prompt)

    def test_downstream_reserve_is_kept_before_inline_dispatch(self):
        prompt = 'x' * 530000
        check(prompt)
        with self.assertRaises(ValueError):
            check(prompt, pending_metadata=RUNNER_RESERVE)
        result = self.run_transport(prompt)
        self.assertTrue(result.ok, result.error)
        self.assert_original(prompt)
        for request in self.runner.calls:
            check(request, pending_metadata=RUNNER_RESERVE)

    def test_composed_source_context_is_budgeted_without_losing_source(self):
        raw = b'x' * 579251
        result = self.run_transport('Review this source.', [('example.txt', raw)])
        self.assertTrue(result.ok, result.error)
        root, manifest = self.assert_original('Review this source.')
        originals = [(root / 'sources' / row['sha256']).read_bytes() for row in manifest['documents']]
        self.assertTrue(any(raw in original for original in originals))

    def test_completed_bounded_delivery_resumes_without_inference_or_rewriting(self):
        prompt = 'x' * 579251
        self.assertTrue(self.run_transport(prompt).ok)
        before = {p: p.read_bytes() for p in (self.root / 'job').rglob('*') if p.is_file()}
        calls = len(self.runner.calls)
        self.assertTrue(self.run_transport(prompt).ok)
        self.assertEqual(len(self.runner.calls), calls)
        self.assertEqual(before, {p: p.read_bytes() for p in (self.root / 'job').rglob('*') if p.is_file()})

    def test_redundant_purpose_is_removed_at_serialized_budget_not_raw_limit(self):
        from nicks.evidence_bundle import create_bundle
        root = self.root / 'bundle'
        manifest = create_bundle(root, 'artifact', [{'label': 'original', 'data': b'evidence'}])
        purpose = 'good ' + '\\' * 145000
        request = delivery._request(manifest, manifest_hash(manifest), purpose, [], task_contract='Keep the whole task.')
        check(request, pending_metadata=RUNNER_RESERVE)
        self.assertIn(purpose, request)
        self.assertEqual(request.count(purpose), 1)


class FinalPeerAdmissionTests(unittest.TestCase):
    def exercise(self, shared):
        from nicks import judicial_evidence as je, judicial_protocol as protocol
        from nicks.evidence_bundle import create_bundle
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            peer = root / 'round' / 'peer'
            manifest = create_bundle(peer / 'peer-bundle', 'artifact', [{'label': 'shared originals', 'data': shared.encode()}])
            row = {'path': str(peer / 'packet.json'), 'sha256': delivery.digest(shared.encode()),
                   'manifest_sha256': manifest_hash(manifest)}
            job = {'id': 'job', 'params': {}, 'snapshot': {'snapshot_dir': str(root)}}
            rnd = {'job_id': 'job', 'round': 1, 'artifact': 'artifact', 'evidence_path': str(root / 'round' / 'evidence.md')}
            purpose = 'Independent private final response on the frozen peer packet.'
            prompt = purpose+'\n\n=== FINAL SHARED PEER PACKET '+row['sha256']+' START ===\n'+shared+'\n=== FINAL SHARED PEER PACKET END ==='
            self.assertLess(len(prompt.encode()), delivery.MAX_REQUEST)
            self.assertFalse(delivery.fits_execution_budget(prompt))
            runner = AdmittedRunner()
            runner.version = lambda: 'mock admitted runner'
            record = {'id': 'run', 'job_id': 'job', 'stage': 'nq1-vote', 'member': 'good',
                      'dir': str(root / 'output'), 'prompt_sha256': delivery.digest(purpose.encode()),
                      'status': 'ok', 'model': runner.model}
            with patch.object(protocol, 'packet', return_value=(row, {'shared': shared})), \
                 patch.object(je, 'bundle_row', return_value=None), \
                 patch('nicks.evil._new_run', return_value=record), \
                 patch('nicks.evil._finish_run', side_effect=lambda db, run, result: result), \
                 patch('nicks.nickquisition._execute', side_effect=AssertionError('wrong generic final transport')):
                result = je.final_response(None, job, rnd, 'good', runner, 'openai', runner.model, 60, purpose)
            self.assertTrue(result.ok, result.error)
            self.assertGreater(len(runner.calls), 1)
            reference = json.loads((root / 'output' / 'delivery-ref.json').read_text())
            self.assertEqual(Path(reference['bundle']).resolve(), (peer / 'peer-bundle').resolve())
            self.assertEqual((root / 'output' / 'response.txt').read_text(), 'Independent synthetic assessment.')
            with patch.object(protocol, 'packet', return_value=(row, {'shared': shared})), \
                 patch.object(protocol, 'response', return_value={'text': 'Independent synthetic assessment.'}), \
                 patch.object(je, 'replacement_review', return_value=None), \
                 patch('nicks.ballot_recovery.final_purpose', return_value=purpose):
                verified = je.final_delivery(None, job, rnd, 'good', record)
            self.assertTrue(verified['delivery_sha256'])
            self.assertEqual(verified['manifest_sha256'], manifest_hash(manifest))

    def test_final_peer_raw_under_transport_limit_uses_verifiable_canonical_bundle(self):
        self.exercise('x' * 579251)

    def test_final_peer_serialized_unicode_expansion_uses_canonical_bundle(self):
        self.exercise('☃' * 100000)


if __name__ == '__main__':
    unittest.main()
