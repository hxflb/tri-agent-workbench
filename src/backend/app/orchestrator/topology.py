"""Enabled slots and downward delegation rules (README §2.1 / §2.6)."""
from __future__ import annotations


class Topology:
    THREE = '3-agent'
    TWO = '2-agent'
    ONE = '1-agent'


def task_level_for_topology(topology, level):
    if level not in ('L1', 'L2', 'L3'):
        raise ValueError('定级必须为 L1/L2/L3。')
    return 'L1' if topology == Topology.TWO and level == 'L2' else level


CHAINS = {Topology.ONE: ('Top',), Topology.TWO: ('Top', 'Low'), Topology.THREE: ('Top', 'Mid', 'Low')}


class CrossLevelCall(ValueError):
    pass


def chain(topology):
    try:
        return CHAINS[topology]
    except KeyError:
        raise ValueError(f'未知拓扑：{topology}') from None


def delegation_targets(topology, caller):
    slots = chain(topology)
    return slots[slots.index(caller) + 1:] if caller in slots else ()


def validate_invocation(topology, caller, callee):
    if callee not in delegation_targets(topology, caller):
        raise CrossLevelCall(f'只能向已启用的下级分派：{caller} → {callee}（{topology}）')
    return True


def child_first(topology, active_slots):
    """Order active slots from the bottom of the chain upwards (README §2.8)."""
    return tuple(slot for slot in reversed(chain(topology)) if slot in active_slots)
