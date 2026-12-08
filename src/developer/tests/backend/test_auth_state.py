"""Unified auth, topology guard, L1/L2/L3 state machine and ordered abort tests."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.adapters.base import AuthMode
from backend.app.auth import AuthManager
from backend.app.orchestrator.abort_coordinator import AbortCoordinator
from backend.app.orchestrator.state_machine import HighOrderMode, InvalidTransition, SessionMachine, State
from backend.app.orchestrator.topology import CrossLevelCall, Topology, child_first, validate_invocation
from backend.app.security import Route


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.routes = [Route('p1', 'https://one.example/v1', 'm1', 'chat', 'k1')]
        self.manager = AuthManager(self.temp.name, route_reader=lambda: self.routes[0])

    def tearDown(self):
        self.temp.cleanup()

    def test_account_has_no_secret(self):
        profile = self.manager.resolve('qoder', AuthMode.ACCOUNT)
        self.assertEqual(profile.secret, '')

    def test_api_key_roundtrip_dpapi(self):
        with self.assertRaises(ValueError):
            self.manager.resolve('openai_compat', AuthMode.API_KEY)
        self.manager.save_key('sk-live')
        profile = self.manager.resolve('openai_compat', AuthMode.API_KEY)
        self.assertEqual(profile.secret, 'sk-live')
        self.assertNotIn('sk-live', repr(profile))
        self.manager.clear_key()
        with self.assertRaises(ValueError):
            self.manager.resolve('openai_compat', AuthMode.API_KEY)

    def test_ccswitch_is_reread_each_time(self):
        first = self.manager.resolve('openai_compat', AuthMode.CCSWITCH)
        self.assertEqual(first.options['wire'], 'chat')
        self.routes[0] = Route('p2', 'https://two.example/v1', 'm2', 'responses', 'k2')
        second = self.manager.resolve('openai_compat', AuthMode.CCSWITCH)
        self.assertEqual(second.options['base_url'], 'https://two.example/v1')
        self.assertEqual(second.options['model'], 'm2')
        self.assertEqual(second.secret, 'k2')
        self.assertNotEqual(first.options['route_stamp'], second.options['route_stamp'])


class TopologyTest(unittest.TestCase):
    def test_three_agent_delegation_only_goes_downward(self):
        self.assertTrue(validate_invocation(Topology.THREE, 'Top', 'Mid'))
        self.assertTrue(validate_invocation(Topology.THREE, 'Top', 'Low'))
        self.assertTrue(validate_invocation(Topology.THREE, 'Mid', 'Low'))
        for caller, callee in [('Low', 'Mid'), ('Low', 'Top'), ('Mid', 'Top'), ('Mid', 'Mid'), ('Top', 'unknown')]:
            with self.subTest(caller=caller, callee=callee), self.assertRaises(CrossLevelCall):
                validate_invocation(Topology.THREE, caller, callee)

    def test_two_agent_disables_mid(self):
        self.assertTrue(validate_invocation(Topology.TWO, 'Top', 'Low'))
        with self.assertRaises(CrossLevelCall):
            validate_invocation(Topology.TWO, 'Top', 'Mid')

    def test_child_first_order(self):
        self.assertEqual(child_first(Topology.THREE, ('Top', 'Mid', 'Low')), ('Low', 'Mid', 'Top'))
        self.assertEqual(child_first(Topology.TWO, ('Top', 'Low')), ('Low', 'Top'))
        self.assertEqual(child_first(Topology.THREE, ('Top', 'Low')), ('Low', 'Top'))


class StateMachineTest(unittest.TestCase):
    def test_l1_dynamic_orchestration(self):
        m = SessionMachine()
        m.start()
        self.assertEqual(m.triage('L1'), State.ORCHESTRATE)
        m.orchestration_done()
        self.assertEqual(m.state, State.DONE)

    def test_l2_uses_same_dynamic_execution_state(self):
        for topology in (Topology.THREE, Topology.TWO):
            machine = SessionMachine(topology)
            machine.start()
            self.assertEqual(machine.triage('L2'), State.ORCHESTRATE)
            machine.orchestration_done()
            self.assertEqual(machine.state, State.DONE)

    def test_l3_double_gate_three_agent(self):
        m = SessionMachine(Topology.THREE)
        m.start()
        m.triage('L3')
        m.plan_done()
        m.approve()
        self.assertEqual(m.state, State.L3_ADVISE_MID)
        m.advice_done()
        m.return_to_top()
        m.plan_done()
        m.approve()
        m.advice_done()
        m.approve()
        self.assertEqual(m.state, State.L3_EXEC_CHAIN)
        m.orchestration_done()
        self.assertEqual(m.state, State.DONE)

    def test_l3_two_agent_merges_gates(self):
        m = SessionMachine(Topology.TWO)
        m.start()
        m.triage('L3')
        m.plan_done()
        m.approve()
        self.assertEqual(m.state, State.L3_EXEC_CHAIN)

    def test_gate_reject_returns_to_plan(self):
        m = SessionMachine()
        m.start()
        m.triage('L3')
        m.plan_done()
        m.reject()
        self.assertEqual(m.state, State.L3_PLAN_TOP)

    def test_roundtable_order_and_round_cap(self):
        m = SessionMachine(Topology.THREE, HighOrderMode.ROUNDTABLE_CONSENSUS, max_discussion_rounds=2)
        m.start()
        m.triage('L3')
        self.assertEqual((m.round, m.speaker), (1, 'Top'))
        m.advance_roundtable()
        self.assertEqual(m.speaker, 'Mid')
        m.advance_roundtable()
        self.assertEqual(m.speaker, 'Low')
        m.advance_roundtable()
        self.assertEqual((m.round, m.speaker), (2, 'Top'))
        m.advance_roundtable()
        m.advance_roundtable()
        m.advance_roundtable()
        self.assertEqual(m.state, State.L3_WAIT_ROUNDTABLE_APPROVAL)
        m.reject()
        self.assertEqual(m.state, State.L3_ROUNDTABLE_TURN)
        m.advance_roundtable(consensus=True)
        self.assertEqual((m.state, m.speaker), (State.L3_ROUNDTABLE_TURN, 'Mid'))
        m.advance_roundtable(consensus=True)
        self.assertEqual(m.speaker, 'Low')
        m.advance_roundtable(consensus=True)
        m.approve()
        self.assertEqual(m.state, State.L3_EXEC_CHAIN)

    def test_roundtable_two_agent_order(self):
        m = SessionMachine(Topology.TWO, HighOrderMode.ROUNDTABLE_CONSENSUS)
        m.start()
        m.triage('L3')
        self.assertEqual(m.speaker, 'Top')
        m.advance_roundtable()
        self.assertEqual(m.speaker, 'Low')

    def test_permission_suspend_resume(self):
        m = SessionMachine(Topology.TWO)
        m.start()
        m.triage('L3')
        m.plan_done()
        m.approve()
        m.request_permission()
        self.assertEqual(m.state, State.WAIT_PERMISSION)
        m.resolve_permission()
        self.assertEqual(m.state, State.L3_EXEC_CHAIN)

    def test_invalid_transition_raises(self):
        m = SessionMachine()
        with self.assertRaises(InvalidTransition):
            m.triage('L1')
        m.start()
        m.triage('L1')
        with self.assertRaises(InvalidTransition):
            m.approve()

    def test_intervention(self):
        m = SessionMachine()
        m.start()
        m.triage('L1')
        m.abort()
        m.abort_complete()
        m.intervene()
        self.assertEqual(m.state, State.INTERVENTION)
        m.end_intervention()
        self.assertEqual(m.state, State.ABORTED_PAUSED)

    def test_done_intervention_permission_and_abort_have_independent_return_states(self):
        m = SessionMachine()
        m.restore(State.DONE)
        m.intervene()
        m.request_permission()
        self.assertEqual(m.state, State.WAIT_PERMISSION)
        m.resolve_permission()
        self.assertEqual(m.state, State.INTERVENTION)
        m.end_intervention()
        self.assertEqual(m.state, State.DONE)
        m.intervene()
        m.abort()
        m.abort_complete()
        self.assertEqual(m.state, State.ABORTED_PAUSED)
        with self.assertRaises(InvalidTransition):
            m.end_intervention()

    def test_restore_normalizes_unfinished_execution_to_paused(self):
        for state in (State.TRIAGE_LOW, State.WAIT_PERMISSION, State.ABORTING, State.INTERVENTION):
            with self.subTest(state=state):
                m = SessionMachine()
                m.restore(state)
                self.assertEqual(m.state, State.ABORTED_PAUSED)


class RecordingAdapter:
    def __init__(self, log, name, fail=False):
        self.log, self.name, self.fail = log, name, fail

    def abort(self):
        self.log.append(self.name)
        if self.fail:
            raise RuntimeError('boom')


class AbortTest(unittest.TestCase):
    def test_child_first_abort(self):
        log = []
        machine = SessionMachine(Topology.THREE)
        machine.start()
        machine.triage('L1')
        coordinator = AbortCoordinator({slot: RecordingAdapter(log, slot) for slot in ('Top', 'Mid', 'Low')})
        report = coordinator.abort(machine, ('Top', 'Mid', 'Low'))
        self.assertEqual(log, ['Low', 'Mid', 'Top'])
        self.assertEqual(report.order, ('Low', 'Mid', 'Top'))
        self.assertEqual(machine.state, State.ABORTED_PAUSED)
        self.assertTrue(report.ok)

    def test_abort_from_permission_and_error_isolation(self):
        log = []
        machine = SessionMachine(Topology.TWO)
        machine.start()
        machine.triage('L1')
        machine.request_permission()
        coordinator = AbortCoordinator({'Low': RecordingAdapter(log, 'Low', fail=True),
                                        'Top': RecordingAdapter(log, 'Top')})
        report = coordinator.abort(machine, ('Top', 'Low'))
        self.assertEqual(log, ['Low', 'Top'])
        self.assertEqual(machine.state, State.ABORTED_PAUSED)
        self.assertFalse(report.ok)
        self.assertEqual(len(report.errors), 1)


if __name__ == '__main__':
    unittest.main()
