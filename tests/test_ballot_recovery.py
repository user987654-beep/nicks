"""Offline authorization, clock, identity and immutable-round recovery tests."""
import copy
import hashlib
import json
import sqlite3
import tempfile
import types
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import patch

from nicks import ballot_recovery as recovery, nickquisition as nq
from nicks.db import DB
from nicks.dev import PlanError


class BallotRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.stack.enter_context(patch('nicks.review.job_dir', return_value=self.root))
        self.db = DB(Path(folder) / 'state.sqlite')
        self.addCleanup(self.db.close)
        self.job = {'id': 'job', 'params': {'judicial_protocol': {'bound': True},
                    'rework': {'deadline': 1, 'blockers': [{'id': 'R-one'}, {'id': 'R-two'}]}}}
        self.rounds = {1: {'job_id': 'job', 'round': 1, 'artifact': 'artifact',
                          'evidence_sha256': 'original-evidence', 'opened_at': 10,
                          'gates': json.dumps({'command': 'offline verification', 'blocking': False})}}
        self.current = 1
        self.ballots = {m: {'valid': m == 'good', 'vote': 'APPROVE' if m == 'good' else None,
                            'reason': None if m == 'good' else 'invalid Delta scope evidence: wrong shape',
                            'record_sha256': 'immutable-' + m} for m in nq.MEMBERS}
        self.verdict = {'verdict': 'INCOMPLETE', 'integrity': 'ok', 'delivery_integrity': 'ok', 'missing': []}
        self.clock = self.stack.enter_context(patch.object(recovery.time, 'time', return_value=1000))
        self.stack.enter_context(patch.object(nq, 'require_council'))
        self.stack.enter_context(patch.object(nq, 'verify', side_effect=lambda *a: dict(self.verdict)))
        self.stack.enter_context(patch.object(nq, 'publication_ready', return_value=True))
        self.stack.enter_context(patch.object(nq, 'ballots', side_effect=lambda *a: copy.deepcopy(self.ballots)))
        self.stack.enter_context(patch.object(nq, '_round', side_effect=lambda db, job, number: self.rounds[number]))
        self.stack.enter_context(patch.object(nq, 'current_round', side_effect=lambda *a: self.rounds[self.current]))
        self.open_calls = []
        self.stack.enter_context(patch.object(nq, 'build_evidence', return_value='=== DIFF 0123456789abcdef START ===\nnew evidence'))

        def opened(db, job, **kwargs):
            self.open_calls.append(kwargs)
            if self.current == 1:
                self.current = 2
                evidence = self.root / 'round-2-evidence.md'
                evidence.write_text('=== DIFF 0123456789abcdef START ===\nnew evidence')
                self.rounds[2] = dict(self.rounds[1], round=2, opened_at=self.clock.return_value,
                                      evidence_path=str(evidence),
                                      evidence_sha256=hashlib.sha256(b'=== DIFF 0123456789abcdef START ===\nnew evidence').hexdigest())
            return self.rounds[2]

        self.real_open = nq.open_round
        self.stack.enter_context(patch.object(nq, 'open_round', side_effect=opened))

    def authorize(self, reason='User explicitly authorized another necessary recovery cycle.', seconds=100):
        return recovery.authorize(self.db, self.job, 1, reason, seconds)

    def test_explicit_recovery_preserves_old_records_and_original_budget(self):
        before = copy.deepcopy((self.job, self.rounds[1], self.ballots))
        result = self.authorize()
        self.assertEqual(result['round'], 2)
        self.assertEqual(result['deadline'], 1100)
        self.assertEqual((self.job, self.rounds[1], self.ballots), before)
        self.assertEqual(self.open_calls, [{'new_round': True, 'test_cmd': 'offline verification',
                                           'expected_parent_round': 1}])
        self.assertFalse(any(k.startswith('vote') for k in result))

    def test_repeated_authorization_reuses_budget_and_round(self):
        first = self.authorize()
        self.clock.return_value = 1090
        self.assertEqual(self.authorize(), first)
        self.assertEqual(len(self.open_calls), 1)
        self.assertEqual(len(self.db.all('SELECT * FROM nq_ballot_recoveries')), 1)
        with self.assertRaises(ValueError):
            self.authorize(seconds=200)
        with self.assertRaises(ValueError):
            self.authorize(reason='a different authorization')

    def test_authorization_rows_cannot_be_updated_or_deleted(self):
        self.authorize()
        for sql in ('UPDATE nq_ballot_recoveries SET record=record', 'DELETE FROM nq_ballot_recoveries'):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(sql)
        for sql in ('UPDATE nq_ballot_recovery_targets SET record_sha256=record_sha256',
                    'DELETE FROM nq_ballot_recovery_targets'):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(sql)

    def test_missing_authority_or_bad_budget_never_opens_round(self):
        for source, reason, seconds in ((None, 'user', 100), (1, '', 100), (1, 'user', 59),
                                        (1, 'user', 7201), (True, 'user', 100)):
            with self.subTest(source=source, reason=reason, seconds=seconds), self.assertRaises(ValueError):
                recovery.authorize(self.db, self.job, source, reason, seconds)
        self.assertEqual(self.open_calls, [])
        self.assertIsNone(recovery.row(self.db, 'job', 2))

    def test_only_intact_terminal_format_failures_qualify(self):
        for field, value in (('verdict', 'REJECTED'), ('verdict', 'APPROVED'),
                             ('integrity', 'bad'), ('delivery_integrity', 'bad'), ('missing', ['evil'])):
            prior = self.verdict[field]
            self.verdict[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.authorize()
            self.verdict[field] = prior
        self.ballots['good']['vote'] = 'REJECT'
        with self.assertRaises(ValueError):
            self.authorize()
        self.ballots['good']['vote'] = 'APPROVE'
        self.ballots['evil']['reason'] = 'wrong artifact'
        with self.assertRaises(ValueError):
            self.authorize()
        self.assertEqual(self.open_calls, [])

    def test_gates_and_later_unrelated_round_cannot_be_bypassed(self):
        self.rounds[1]['gates'] = json.dumps({'blocking': True})
        with self.assertRaises(ValueError):
            self.authorize()
        self.rounds[1]['gates'] = json.dumps({'blocking': False})
        self.rounds[2] = dict(self.rounds[1], round=2)
        self.current = 2
        with self.assertRaises(ValueError):
            self.authorize()

    def test_new_clock_is_scoped_to_judging_and_does_not_mutate_runner_policy(self):
        self.authorize()
        settings = types.SimpleNamespace(rework_context={'path': 'old'}, subscriptions='codex-only', mode='restricted')
        runner = types.SimpleNamespace(s=settings, provider='openai', model='pinned', pinned=True)
        self.clock.return_value = 1050
        job, current, seconds = recovery.runtime(self.db, self.job, self.rounds[2], runner, 1000)
        self.assertEqual(seconds, 50)
        self.assertEqual(job['params'], self.job['params'])
        self.assertEqual(job['_ballot_recovery_deadline'], 1100)
        self.assertNotIn('_ballot_recovery_deadline', self.job)
        self.assertIsNone(current.s.rework_context)
        self.assertEqual((current.model, current.provider, current.pinned), ('pinned', 'openai', True))
        self.assertEqual((current.s.subscriptions, current.s.mode), ('codex-only', 'restricted'))
        self.assertEqual(settings.rework_context, {'path': 'old'})
        self.clock.return_value = 1101
        with self.assertRaisesRegex(PlanError, 'deadline exhausted'):
            recovery.runtime(self.db, self.job, self.rounds[2], runner, 1000)
        self.assertEqual(self.authorize()['deadline'], 1100)  # inspection does not renew it

    def test_no_authorization_retains_existing_expired_plan_clock(self):
        with self.assertRaisesRegex(PlanError, 'deadline exhausted'):
            recovery.runtime(self.db, self.job, self.rounds[1], object(), 100)
        self.assertIsNone(recovery.row(self.db, 'job', 1))

    def test_interruption_before_round_creation_preserves_the_reserved_deadline(self):
        with patch.object(nq, 'open_round', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.authorize()
        self.assertEqual(self.current, 1)
        self.clock.return_value = 1050
        result = self.authorize()
        self.assertEqual(result['deadline'], 1100)
        self.assertEqual(len(self.db.all('SELECT * FROM nq_ballot_recoveries')), 1)

    def test_interruption_after_round_creation_does_not_open_another_round(self):
        with patch.object(recovery, 'load', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.authorize()
        self.assertEqual(self.current, 2)
        self.clock.return_value = 1050
        self.assertEqual(self.authorize()['deadline'], 1100)
        self.assertEqual(len(self.open_calls), 1)

    def test_interrupted_target_binding_refuses_dispatch_until_authorization_resumes(self):
        with patch.object(recovery, 'bind_target', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.authorize()
        with self.assertRaisesRegex(ValueError, 'not bound'):
            recovery.runtime(self.db, self.job, self.rounds[2], object(), 100)
        self.assertEqual(self.authorize()['deadline'], 1100)
        self.assertEqual(len(self.open_calls), 1)

    def test_unscoped_or_unorchestrated_jobs_cannot_gain_recovery_budget(self):
        for field in ('rework', 'judicial_protocol'):
            value = self.job['params'].pop(field)
            with self.assertRaises(ValueError):
                self.authorize()
            self.job['params'][field] = value
        self.assertEqual(self.open_calls, [])

    def test_parent_record_or_target_gate_change_blocks_dispatch(self):
        self.authorize()
        self.ballots['good']['record_sha256'] = 'changed'
        with self.assertRaises(ValueError):
            recovery.load(self.db, self.job, self.rounds[2])
        self.ballots['good']['record_sha256'] = 'immutable-good'
        self.rounds[2]['gates'] = json.dumps({'command': 'different'})
        with self.assertRaises(ValueError):
            recovery.load(self.db, self.job, self.rounds[2])

    def test_target_bytes_and_even_rehashed_target_changes_are_rejected(self):
        self.authorize()
        Path(self.rounds[2]['evidence_path']).write_text('altered scope')
        with self.assertRaises(ValueError):
            recovery.load(self.db, self.job, self.rounds[2])
        self.rounds[2]['evidence_sha256'] = hashlib.sha256(b'altered scope').hexdigest()
        with self.assertRaises(ValueError):
            recovery.load(self.db, self.job, self.rounds[2])
        with self.assertRaises(ValueError):
            self.authorize()

    def test_member_session_carries_recovery_clock_into_peer_final_response(self):
        from nicks import judicial_evidence, judicial_protocol
        self.authorize()
        self.clock.return_value = 1050
        settings = types.SimpleNamespace(rework_context={'path': 'expired-plan'}, mode='restricted')
        runner = types.SimpleNamespace(s=settings, provider='openai', model='pinned', pinned=True)
        captured = []

        class StopBeforeInference(Exception):
            pass

        def capture(db, job, rnd, member, actual, provider, model, timeout, purpose):
            captured.append((job, actual, timeout, purpose))
            raise StopBeforeInference

        with patch.object(nq, 'ballots', side_effect=lambda db, job, number: self.ballots if number == 1 else {}), \
             patch.object(nq, '_member_runner', return_value=(runner, 'role', 'pinned')), \
             patch.object(nq, '_blind_reviewer_model', return_value='pinned'), \
             patch.object(judicial_protocol, 'packet', return_value=({'sha256': 'shared'}, {})), \
             patch.object(judicial_protocol, 'final_purpose', return_value='Original final contract'), \
             patch.object(judicial_evidence, 'final_response', side_effect=capture), \
             self.assertRaises(StopBeforeInference):
            nq._member_session(self.db, self.job, self.rounds[2], 'good', {}, 1000, lambda text: None, phase='vote')
        job, current, seconds, purpose = captured[0]
        self.assertEqual(job['_ballot_recovery_deadline'], 1100)
        self.assertIsNone(current.s.rework_context)
        self.assertEqual(seconds, 50)
        self.assertIn('EXPLICIT BALLOT FORMAT RECOVERY', purpose)
        self.assertEqual(runner.s.rework_context, {'path': 'expired-plan'})

    def test_old_purpose_bytes_unchanged_new_guidance_has_no_previous_vote(self):
        with patch('nicks.judicial_protocol.final_purpose', return_value='frozen original purpose'):
            self.assertEqual(recovery.final_purpose(self.db, self.job, self.rounds[1], 'evil', 'packet'),
                             'frozen original purpose')
            self.authorize()
            text = recovery.final_purpose(self.db, self.job, self.rounds[2], 'evil', 'packet')
            self.assertTrue(text.startswith('frozen original purpose'))
            self.assertIn('either APPROVE or REJECT', text)
            self.assertIn('"R-one": "<your assessment>"', text)
            self.assertIn('"R-two": "<your assessment>"', text)
            self.assertNotIn('immutable-good', text)
            self.clock.return_value = 1200
            self.assertEqual(text, recovery.final_purpose(self.db, self.job, self.rounds[2], 'evil', 'packet'))

    def test_open_round_expected_parent_makes_interrupted_creation_idempotent(self):
        self.authorize()
        with patch.object(self.db, 'get_job', return_value=self.job), patch('nicks.nickquisition.job_lock', return_value=nullcontext()):
            result = self.real_open(self.db, 'job', new_round=True, expected_parent_round=1)
            self.assertTrue(result['reused'])
            self.assertEqual(result['round'], 2)
            with self.assertRaises(nq.NickquisitionError):
                self.real_open(self.db, 'job', new_round=True, expected_parent_round=5)

    def test_reservation_blocks_ordinary_round_open_after_interruption(self):
        with patch.object(nq, 'open_round', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.authorize()
        with patch.object(self.db, 'get_job', return_value=self.job):
            with self.assertRaisesRegex(nq.NickquisitionError, 'reserved'):
                self.real_open(self.db, 'job', new_round=True)
        self.assertEqual(self.current, 1)
        self.assertEqual(self.authorize()['round'], 2)

    def test_authorization_and_native_open_share_exclusive_lock(self):
        from nicks.review import JobLocked
        with nq.job_lock('job'):
            with self.assertRaises(JobLocked):
                self.authorize()
            with self.assertRaises(JobLocked):
                self.real_open(self.db, 'job', new_round=True)
        self.assertIsNone(recovery.row(self.db, 'job', 2))
        self.assertEqual(self.authorize()['round'], 2)

    def test_expected_parent_without_authorization_cannot_adopt_existing_round(self):
        self.rounds[2] = dict(self.rounds[1], round=2)
        self.current = 2
        with patch.object(self.db, 'get_job', return_value=self.job):
            with self.assertRaisesRegex(nq.NickquisitionError, 'recorded authorization'):
                self.real_open(self.db, 'job', new_round=True, expected_parent_round=1)

    def test_bounded_final_recomputes_clock_after_packet_preparation(self):
        from nicks import judicial_evidence, judicial_protocol
        self.authorize()
        self.clock.return_value = 1050
        runner = types.SimpleNamespace(version=lambda: 'test')
        job, _, seconds = recovery.runtime(self.db, self.job, self.rounds[2], runner, 1000)
        self.assertEqual(seconds, 50)
        job['snapshot'] = {'snapshot_dir': str(self.root)}
        captured = []

        class StopBeforeInference(Exception):
            pass

        def packet(*args):
            self.clock.return_value = 1095
            return {'path': str(self.root / 'peer.json'), 'sha256': 'shared', 'manifest_sha256': 'manifest'}, {'shared': 'frozen'}

        def run(*args, **kwargs):
            captured.append(kwargs['deadline'])
            raise StopBeforeInference

        for version in (2, 3):
            with self.subTest(delivery_version=version):
                self.clock.return_value = 1050
                with patch.object(judicial_protocol, 'packet', side_effect=packet), \
                     patch.object(judicial_evidence, 'bundle_row', return_value={'delivery_version': version}), \
                     patch.object(judicial_evidence.delivery, 'fits_execution_budget', return_value=False), \
                     patch('nicks.evil._new_run', return_value={'dir': str(self.root)}), \
                     patch.object(judicial_evidence.time, 'monotonic', return_value=2000), \
                     patch.object(judicial_evidence.delivery, 'run', side_effect=run), \
                     self.assertRaises(StopBeforeInference):
                    judicial_evidence.final_response(self.db, job, self.rounds[2], 'good', runner, 'role', 'model', seconds, 'purpose')
        self.assertEqual(captured, [2005, 2005])
        self.clock.return_value = 1050
        with patch.object(judicial_protocol, 'packet', side_effect=packet), \
             patch.object(judicial_evidence, 'bundle_row', return_value={'delivery_version': 3}), \
             patch.object(judicial_evidence.delivery, 'fits_execution_budget', return_value=True), \
             patch.object(nq, '_execute') as execute:
            judicial_evidence.final_response(self.db, job, self.rounds[2], 'good', runner, 'role', 'model', seconds, 'purpose')
        self.assertEqual(execute.call_args.args[-1], 5)  # inline also charges packet preparation

    def test_array_assessments_remain_invalid_no_parser_relaxation(self):
        from nicks.rework import parse_ballot
        text = json.dumps({'artifact': 'a' * 64, 'vote': 'APPROVE', 'justification': 'Own assessment',
                           'scope': 'rework', 'assessments': [{'id': 'R-one', 'assessment': 'closed'},
                           {'id': 'R-two', 'assessment': 'closed'}], 'blockers': [], 'followups': []})
        self.assertIsNotNone(parse_ballot(text, 'a' * 64, self.job, self.rounds[1])[2])


class NativeEvidenceBoundaryTests(unittest.TestCase):
    def test_native_random_boundaries_roundtrip_without_rewriting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = DB(root / 'state.sqlite')
            self.addCleanup(db.close)
            job = {'id': 'job', 'params': {}, 'status': 'complete', 'snapshot': {'snapshot_dir': str(root)}}
            gates = {'command': 'offline', 'blocking': False}
            fake_marker = '=== DIFF abcdef0123456789 START ==='
            with patch('nicks.evil._context', return_value=('head', 'base', fake_marker, 'unchanged original diff')), \
                 patch('nicks.context.for_job', return_value={'included': []}), \
                 patch.object(nq, 'rendered_sources', return_value='exact source bytes'), \
                 patch.object(nq, 'council_responses', return_value=[]), \
                 patch.object(nq, 'neutral_runs', return_value=[]), \
                 patch.object(nq, 'job_dir', return_value=root):
                original = nq.build_evidence(db, job, 'artifact', gates, 2)
                different = nq.build_evidence(db, job, 'artifact', gates, 2)
                self.assertNotEqual(original, different)  # real random native nonce
                ep = root / 'evidence.md'
                ep.write_text(original)
                rnd = {'job_id': 'job', 'round': 2, 'artifact': 'artifact', 'gates': json.dumps(gates),
                       'evidence_path': str(ep), 'evidence_sha256': hashlib.sha256(original.encode()).hexdigest(),
                       'opened_at': 1}
                recovery.bind_target(db, job, rnd)
                self.assertEqual(ep.read_text(), original)
                recovery.bind_target(db, job, rnd)
                self.assertEqual(len(db.all('SELECT * FROM nq_ballot_recovery_targets')), 1)
                # A lookalike delimiter inside the original brief cannot become
                # the section delimiter, and all non-delimiter bytes still bind.
                with self.assertRaises(ValueError):
                    nq.build_evidence(db, job, 'artifact', gates, 2, boundary='abcdef0123456789')
                changed = original.replace('unchanged original diff', 'invented source')
                ep.write_text(changed)
                rnd['evidence_sha256'] = hashlib.sha256(changed.encode()).hexdigest()
                with self.assertRaises(ValueError):
                    recovery.bind_target(db, job, rnd)


if __name__ == '__main__':
    unittest.main()
