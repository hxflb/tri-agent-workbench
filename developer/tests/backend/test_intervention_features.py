import asyncio
import unittest

from test_dispatcher import build, respond, Topology


class InterventionFeatures(unittest.TestCase):
    def test_gate_feedback_reaches_new_plan(self):
        history = []
        approvals = iter([False, True])
        def decide(name, payload):
            dispatcher.gate_feedback = '请补充预算'
            return next(approvals)
        dispatcher = build(Topology.TWO, {'Top':['原方案','修改方案',respond('完成')]}, history, gate_handler=decide)
        asyncio.run(dispatcher.run('任务', level='L3'))
        self.assertIn('请补充预算', history[1][1])
        self.assertIn('原方案', history[1][1])

