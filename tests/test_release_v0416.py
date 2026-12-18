"""Offline v0.4.16 regressions: tool-less context recovery, page rereads and headless Claude debate commands."""
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest import mock

from nicks import architect, debate, request_context as rc
from nicks.evil import EvilResult


class Kill(BaseException):
    """The process is killed at this dispatch."""


def read(collection, page):
    return json.dumps({'read': {'collection': collection, 'page': page}, 'state': 'progress'})


class Leaf:
    """Deterministic tool-less model: notes for original pages, then ``reads[k]`` for read-phase call k."""

    def __init__(self, reads, kill=()):
        self.reads, self.kill, self.calls = reads, set(kill), []

    def __call__(self, prompt, dest, timeout):
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        rc.record(dest, 'dispatch-confirmed', pid=0)
        pages = re.search(r'All (\d+) original pages delivered', prompt)
        k = int(dest.name) - int(pages.group(1)) if pages else None
        self.calls.append((k, prompt, timeout))
        if k in self.kill:
            self.kill.discard(k)
            raise Kill(k)
        text = json.dumps({'notes': 'n', 'state': 's'}) if k is None else self.reads[min(k, len(self.reads) - 1)]
        (dest / 'response.txt').write_text(text)
        return EvilResult(ok=True, model='m', dispatch_state='confirmed')


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='nicks-v0416-'))

    def relay(self, leaf, name='relay', prompt='x' * 30_000, timeout=60):
        with rc.provider_limit('google'):
            return rc.relay(prompt, self.tmp / name, leaf, timeout)


class RereadTests(Case):
    def test_rereads_complete(self):
        for reads in ([read('notes', 0), read('notes', 0)], [read('index', 0), read('notes', 0), read('index', 0)]):
            leaf = Leaf(reads + [json.dumps({'response': 'done'})])
            name = str(len(reads))
            res = self.relay(leaf, name)
            self.assertTrue(res.ok, res.error)
            self.assertEqual((self.tmp / name / 'response.txt').read_text(), 'done')
            self.assertEqual(sum(k is None for k, _, _ in leaf.calls), 1)

    def test_endless_rereads_stop_across_restart(self):
        with self.assertRaises(Kill):
            self.relay(Leaf([read('index', 0)], kill={2}))
        leaf = Leaf([read('index', 0)])
        res = self.relay(leaf)
        self.assertEqual(res.error_class, 'context_no_progress')
        self.assertEqual([k for k, _, _ in leaf.calls], [2, 3])

    def test_v0415_wording_of_completed_calls_is_accepted(self):
        reads = [read('notes', 0), json.dumps({'response': 'kept'})]
        with mock.patch.object(rc, 'READ_RULE', rc.LEGACY_READ_RULE):    # requests as v0.4.15 worded them
            self.assertTrue(self.relay(Leaf(reads)).ok)
        leaf = Leaf(reads)
        self.assertTrue(self.relay(leaf).ok)
        self.assertEqual(leaf.calls, [])


class InterruptedCallTests(Case):
    def test_interrupted_call_is_recovered_once_with_its_exact_request(self):
        reads = [read('notes', 0), json.dumps({'response': 'done'})]
        first = Leaf(reads, kill={1})
        with self.assertRaises(Kill):
            self.relay(first)
        leaf = Leaf(reads)
        self.assertTrue(self.relay(leaf).ok)
        self.assertEqual([k for k, _, _ in leaf.calls], [1])              # its reply completes the delivery
        self.assertEqual(leaf.calls[0][1], first.calls[-1][1])
        call = next(p for p in (self.tmp / 'relay' / 'context-calls').iterdir() if (p / 'interrupted-1').exists())
        self.assertTrue((call / 'interrupted-1' / 'dispatch.jsonl').exists())

    def test_second_interruption_and_drift_are_not_replayed(self):
        with self.assertRaises(Kill):
            self.relay(Leaf([read('notes', 0)], kill={0}))
        changed = self.relay(Leaf([]), prompt='y' * 30_000)
        self.assertIn('changed on resume', changed.error)
        with self.assertRaises(Kill):
            self.relay(Leaf([read('notes', 0)], kill={0}))
        leaf = Leaf([])
        res = self.relay(leaf)
        self.assertIn('no further replay', res.error)
        self.assertEqual(leaf.calls, [])

    def test_resume_charges_time_already_used(self):
        reads = [read('notes', 0), json.dumps({'response': 'done'})]
        with self.assertRaises(Kill):
            self.relay(Leaf(reads, kill={1}))
        for rec in (self.tmp / 'relay' / 'context-calls').glob('*/complete.json'):
            rec.write_text(json.dumps(dict(json.loads(rec.read_text()), elapsed=20)))
        leaf = Leaf(reads)
        self.assertTrue(self.relay(leaf).ok)
        self.assertLessEqual(leaf.calls[0][2], 60 - 2 * 20)


class DebateStateTests(unittest.TestCase):
    def test_retry_feedback_and_attempts_come_from_the_log(self):
        evs = [{'kind': 'start', 'actor': None, 'data': {}},
               {'kind': 'rejected_turn', 'actor': 'evil', 'data': {'reason': 'no control block'}},
               {'kind': 'evil_call', 'actor': 'evil', 'data': {'ok': False}},
               {'kind': 'interrupted', 'actor': None, 'data': {'reason': 'Evil Nick failed: quota'}}]
        self.assertEqual(debate.Debate._retry_state(evs), ('no control block', 1))

    def test_idle_time_before_resume_is_not_charged(self):
        evs = [{'kind': 'start', 'at': 0}, {'kind': 'interrupted', 'at': 500}, {'kind': 'resumed', 'at': 9_000},
               {'kind': 'evil_call', 'at': 9_100}]
        self.assertEqual(debate.active_seconds(evs), 600)


class HeadlessClaudeTests(unittest.TestCase):
    def test_debate_commands_run_as_monitored_background_tasks(self):
        rules = architect.claude_host_rules(architect.claude_background_ms(7200))
        for needle in ('run_in_background set to true', 'timeout 7200000', 'completion notification', 'TaskStop'):
            self.assertIn(needle, rules)
        self.assertNotIn('never in the background', rules)
        for tool in ('Monitor', 'TaskStop'):
            self.assertIn(tool, architect.CLAUDE_HOST_TOOLS.split(','))

    def test_host_without_monitoring_tools_is_stopped(self):
        with tempfile.TemporaryDirectory() as td:
            events = Path(td) / 'events.jsonl'
            events.write_text(json.dumps({'type': 'system', 'subtype': 'init', 'tools': ['Bash', 'Read']}) + '\n')
            stop, launch = threading.Event(), {}
            architect.verify_claude_monitoring(events, stop, launch, wait=5)
            self.assertTrue(stop.is_set())
            self.assertIn('Monitor', launch['host_capability_error'])


if __name__ == '__main__':
    unittest.main()
