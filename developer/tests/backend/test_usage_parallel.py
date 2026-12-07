"""Usage normalization/aggregation and parallel Low dispatch tests."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.adapters import AgentAdapter, EventKind, ProviderMetadata, StreamEvent
from backend.app.attachments import AttachmentRef
from backend.app.orchestrator.parallel import WorkerTask, dispatch_parallel
from backend.app.orchestrator.usage import UsageAccumulator, normalize_usage


class NormalizeTest(unittest.TestCase):
    def test_codex_tokens(self):
        out = normalize_usage({'input_tokens': 100, 'output_tokens': 20, 'cached_input_tokens': 40})
        self.assertEqual(out['total_tokens'], 120)
        self.assertEqual(out['cached_tokens'], 40)
        self.assertIsNone(out['credits'])

    def test_qoder_credits(self):
        out = normalize_usage({'credits': 0.01, 'usage': {'input_tokens': 0, 'output_tokens': 0}})
        self.assertEqual(out['credits'], 0.01)
        self.assertEqual(out['total_tokens'], 0)

    def test_openai_tokens_cost(self):
        out = normalize_usage({'prompt_tokens': 10, 'completion_tokens': 5, 'total_cost_usd': 0.002})
        self.assertEqual(out['input_tokens'], 10)
        self.assertEqual(out['total_tokens'], 15)
        self.assertEqual(out['cost_usd'], 0.002)


class AccumulatorTest(unittest.TestCase):
    def test_accumulate_and_totals(self):
        acc = UsageAccumulator()
        acc.record('s1', 'codex_cli', {'input_tokens': 100, 'output_tokens': 20}, slot='Low', worker_id='C1')
        acc.record('s1', 'codex_cli', {'input_tokens': 50, 'output_tokens': 10}, slot='Low', worker_id='C1')
        acc.record('s1', 'qoder', {'credits': 0.01}, slot='Low', worker_id='C2')
        rec = [r for r in acc.records('s1') if r['worker_id'] == 'C1'][0]
        self.assertEqual(rec['calls'], 2)
        self.assertEqual(rec['input_tokens'], 150)
        totals = acc.totals('s1')
        self.assertEqual(totals['calls'], 3)
        self.assertEqual(totals['output_tokens'], 30)
        self.assertAlmostEqual(totals['credits'], 0.01)
        self.assertEqual(acc.totals('other')['calls'], 0)
    def test_same_route_is_split_by_harness(self):
        acc = UsageAccumulator()
        acc.record('s1', 'relay', {'input_tokens': 1}, slot='Mid', harness_id='codex_cli')
        acc.record('s1', 'relay', {'input_tokens': 2}, slot='Low', harness_id='openai_compat')
        records = acc.records('s1')
        self.assertEqual(len(records), 2)
        self.assertEqual({r['harness_id'] for r in records}, {'codex_cli', 'openai_compat'})
        self.assertEqual(acc.totals('s1')['input_tokens'], 3)


class FakeWorker(AgentAdapter):
    metadata = ProviderMetadata(provider_id='fake', display_name='Fake', supports_file_references=True)

    def __init__(self, text, fail=False, raise_exc=False):
        self._text, self._fail, self._raise = text, fail, raise_exc
        self.aborted = False
        self.calls = []

    async def stream_turn(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        if self._raise:
            raise RuntimeError('worker crashed')
        yield StreamEvent(EventKind.NATIVE_SESSION_ID, {'session_id': 'sid-' + self._text})
        yield StreamEvent.message(self._text)
        yield StreamEvent(EventKind.USAGE, {'input_tokens': 1, 'output_tokens': 1})
        if self._fail:
            yield StreamEvent.error('boom')

    def abort(self):
        self.aborted = True


class DeltaWorker(FakeWorker):
    async def stream_turn(self, prompt, **kwargs):
        for character in self._text:
            yield StreamEvent(EventKind.MESSAGE, {'text': character, 'delta': True})
        yield StreamEvent.message(self._text)


class ParallelTest(unittest.TestCase):
    def test_message_deltas_do_not_duplicate_worker_result(self):
        results = asyncio.run(dispatch_parallel(
            lambda worker_id: DeltaWorker('并行'), [WorkerTask('C1', 'a')]))
        self.assertEqual(results['C1'].text, '并行')

    def test_concurrent_dispatch_and_isolation(self):
        instances = []

        def factory(worker_id):
            adapter = FakeWorker(worker_id, fail=(worker_id == 'C2'))
            instances.append(adapter)
            return adapter

        tasks = [WorkerTask('C1', 'a'), WorkerTask('C2', 'b'), WorkerTask('C3', 'c')]
        seen = []
        results = asyncio.run(dispatch_parallel(factory, tasks, on_event=lambda w, e: seen.append(w)))
        self.assertTrue(results['C1'].ok)
        self.assertFalse(results['C2'].ok)  # failure isolated
        self.assertTrue(results['C3'].ok)
        self.assertEqual(results['C1'].text, 'C1')
        self.assertEqual(len(instances), 3)  # own adapter per worker
        self.assertEqual(len({id(a) for a in instances}), 3)
        self.assertTrue(results['C1'].usages)
        self.assertIn('C2', seen)

    def test_parallel_workers_receive_attachment_paths(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'stored.txt'
            path.write_text('attachment-check-2026', encoding='utf-8')
            attachment = AttachmentRef('a', 'requirements.txt', 'text/plain', path.stat().st_size, path)
            instances = []

            def factory(worker_id):
                adapter = FakeWorker(worker_id)
                instances.append(adapter)
                return adapter

            tasks = [WorkerTask('C1', 'a', attachments=(attachment,)),
                     WorkerTask('C2', 'b', attachments=(attachment,))]
            results = asyncio.run(dispatch_parallel(factory, tasks))
            self.assertTrue(all(result.ok for result in results.values()))
            for adapter in instances:
                self.assertIn(json.dumps(str(path), ensure_ascii=False), adapter.calls[0][0])
                self.assertNotIn('attachment-check-2026', adapter.calls[0][0])
                self.assertIn('分块或限定范围读取', adapter.calls[0][0])
                self.assertEqual(adapter.calls[0][1]['attachments'], ())

    def test_exception_does_not_break_others(self):
        def factory(worker_id):
            return FakeWorker(worker_id, raise_exc=(worker_id == 'C1'))
        results = asyncio.run(dispatch_parallel(factory, [WorkerTask('C1', 'a'), WorkerTask('C2', 'b')]))
        self.assertFalse(results['C1'].ok)
        self.assertIn('crashed', results['C1'].error)
        self.assertTrue(results['C2'].ok)


if __name__ == '__main__':
    unittest.main()
