"""Child-First ordered abort (README §2.8).

Step 1 locks the state machine into ABORTING so no further dispatch happens;
Step 2 aborts active adapters from the bottom of the chain upwards; Step 3 moves
to ABORTED_PAUSED. One adapter's failure never skips the remaining levels.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .state_machine import SessionMachine
from .topology import child_first


@dataclass
class AbortReport:
    order: tuple
    errors: tuple = field(default_factory=tuple)

    @property
    def ok(self):
        return not self.errors


class AbortCoordinator:
    def __init__(self, adapters):
        self.adapters = dict(adapters)

    def abort(self, machine: SessionMachine, active_slots):
        machine.abort()
        order = child_first(machine.topology, active_slots)
        errors = []
        for slot in order:
            configured = self.adapters.get(slot)
            if configured is None:
                continue
            adapters = configured if isinstance(configured, (set, list, tuple)) else (configured,)
            for adapter in adapters:
                try:
                    adapter.abort()
                except Exception as error:
                    errors.append(f'{slot}: {error}')
        machine.abort_complete()
        return AbortReport(order=order, errors=tuple(errors))
