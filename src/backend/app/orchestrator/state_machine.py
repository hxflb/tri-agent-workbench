"""L1/L2/L3 session state machine (README §2.4 / §2.5).

Pure logic: no CLI, network or UI dependencies. Covers both topologies, the two
L3 high-order modes, runtime permission suspension, intervention and abort.
Invalid transitions raise InvalidTransition instead of being silently ignored.
"""
from __future__ import annotations

from .topology import Topology, chain


class State:
    IDLE = 'IDLE'
    TRIAGE_LOW = 'TRIAGE_LOW'
    ORCHESTRATE = 'ORCHESTRATE'
    L3_PLAN_TOP = 'L3_PLAN_TOP'
    L3_WAIT_GATE_1 = 'L3_WAIT_GATE_1'
    L3_ADVISE_MID = 'L3_ADVISE_MID'
    L3_REFINE_MID = 'L3_REFINE_MID'
    L3_ROUNDTABLE_TURN = 'L3_ROUNDTABLE_TURN'
    L3_WAIT_ROUNDTABLE_APPROVAL = 'L3_WAIT_ROUNDTABLE_APPROVAL'
    L3_EXEC_CHAIN = 'L3_EXEC_CHAIN'
    WAIT_PERMISSION = 'WAIT_PERMISSION'
    ABORTING = 'ABORTING'
    ABORTED_PAUSED = 'ABORTED_PAUSED'
    INTERVENTION = 'INTERVENTION'
    DONE = 'DONE'


class HighOrderMode:
    HIERARCHICAL_GATE = 'hierarchical_gate'
    ROUNDTABLE_CONSENSUS = 'roundtable_consensus'


class InvalidTransition(ValueError):
    pass


_TERMINAL = {State.IDLE, State.DONE, State.ABORTING, State.ABORTED_PAUSED}


class SessionMachine:
    def __init__(self, topology=Topology.THREE, high_order_mode=HighOrderMode.HIERARCHICAL_GATE,
                 max_discussion_rounds=3):
        if high_order_mode not in (HighOrderMode.HIERARCHICAL_GATE, HighOrderMode.ROUNDTABLE_CONSENSUS):
            raise ValueError(f'未知高阶模式：{high_order_mode}')
        self.topology = topology
        self.high_order_mode = high_order_mode
        self.max_discussion_rounds = max(1, int(max_discussion_rounds))
        self.state = State.IDLE
        self.round = 0
        self.speaker_index = 0
        self._permission_return_to = None
        self._intervention_return_to = None
        self.history = [State.IDLE]

    def _go(self, state):
        self.state = state
        self.history.append(state)
        return state

    def _require(self, *states):
        if self.state not in states:
            raise InvalidTransition(f'{self.state} 不允许该操作（期望 {" / ".join(states)}）')

    @property
    def speaker(self):
        return chain(self.topology)[self.speaker_index]

    def start(self, *, retry_stopped=False):
        if retry_stopped:
            self._require(State.ABORTED_PAUSED)
        else:
            self._require(State.IDLE, State.DONE, State.ABORTED_PAUSED)
        self.round = 0
        self.speaker_index = 0
        return self._go(State.TRIAGE_LOW)

    def triage(self, level):
        self._require(State.TRIAGE_LOW)
        if level in ('L1', 'L2') or (level == 'L3' and self.topology == Topology.ONE):
            return self._go(State.ORCHESTRATE)
        if level == 'L3':
            if self.high_order_mode == HighOrderMode.ROUNDTABLE_CONSENSUS:
                self.round = 1
                self.speaker_index = 0
                return self._go(State.L3_ROUNDTABLE_TURN)
            return self._go(State.L3_PLAN_TOP)
        raise ValueError(f'未知定级：{level}')

    def plan_done(self):
        self._require(State.L3_PLAN_TOP)
        return self._go(State.L3_WAIT_GATE_1)

    def approve(self):
        self._require(State.L3_WAIT_GATE_1, State.L3_REFINE_MID, State.L3_WAIT_ROUNDTABLE_APPROVAL)
        if self.state == State.L3_WAIT_GATE_1 and self.topology == Topology.THREE:
            return self._go(State.L3_ADVISE_MID)
        return self._go(State.L3_EXEC_CHAIN)

    def reject(self):
        self._require(State.L3_WAIT_GATE_1, State.L3_WAIT_ROUNDTABLE_APPROVAL)
        if self.state == State.L3_WAIT_GATE_1:
            return self._go(State.L3_PLAN_TOP)
        self.round += 1
        self.speaker_index = 0
        return self._go(State.L3_ROUNDTABLE_TURN)

    def advice_done(self):
        self._require(State.L3_ADVISE_MID)
        return self._go(State.L3_REFINE_MID)

    def return_to_top(self):
        self._require(State.L3_REFINE_MID)
        return self._go(State.L3_PLAN_TOP)

    def advance_roundtable(self, consensus=False):
        self._require(State.L3_ROUNDTABLE_TURN)
        last = self.speaker_index == len(chain(self.topology)) - 1
        if last and (consensus or self.round >= self.max_discussion_rounds):
            return self._go(State.L3_WAIT_ROUNDTABLE_APPROVAL)
        if last:
            self.round += 1
            self.speaker_index = 0
        else:
            self.speaker_index += 1
        return self._go(State.L3_ROUNDTABLE_TURN)

    def orchestration_done(self):
        self._require(State.ORCHESTRATE, State.L3_EXEC_CHAIN)
        return self._go(State.DONE)

    def request_permission(self):
        if self.state in _TERMINAL or self.state == State.WAIT_PERMISSION:
            raise InvalidTransition(f'{self.state} 不能挂起权限审批')
        self._permission_return_to = self.state
        return self._go(State.WAIT_PERMISSION)

    def resolve_permission(self):
        self._require(State.WAIT_PERMISSION)
        target, self._permission_return_to = self._permission_return_to, None
        return self._go(target)

    def intervene(self, *, retry_stopped=False):
        if retry_stopped:
            self._require(State.ABORTED_PAUSED)
        if self.state in (State.TRIAGE_LOW, State.WAIT_PERMISSION, State.ABORTING, State.INTERVENTION):
            raise InvalidTransition(f'{self.state} 不允许人工直连')
        self._intervention_return_to = State.DONE if retry_stopped else self.state
        return self._go(State.INTERVENTION)

    def end_intervention(self):
        self._require(State.INTERVENTION)
        target, self._intervention_return_to = self._intervention_return_to, None
        return self._go(target)

    def restore(self, state):
        if state in (State.TRIAGE_LOW, State.WAIT_PERMISSION, State.ABORTING, State.INTERVENTION):
            state = State.ABORTED_PAUSED
        self.state = state
        self.round = 0
        self.speaker_index = 0
        self._permission_return_to = None
        self._intervention_return_to = None
        self.history = [state]

    def abort(self):
        if self.state in (State.IDLE, State.DONE, State.ABORTING, State.ABORTED_PAUSED):
            raise InvalidTransition(f'{self.state} 无需中止')
        self._permission_return_to = None
        self._intervention_return_to = None
        return self._go(State.ABORTING)

    def abort_complete(self):
        self._require(State.ABORTING)
        return self._go(State.ABORTED_PAUSED)
