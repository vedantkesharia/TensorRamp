"""Deterministic ordering and placement policy, independent of storage and clocks."""
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

ORDERINGS = ("fifo", "priority", "aging", "fair_share")
PLACEMENTS = ("first_fit", "best_fit", "compatibility")


@dataclass(frozen=True)
class QueueEntry:
    job_id: str
    tenant_id: Optional[str]
    submitted_at: datetime
    priority: int
    wait_us: int
    deadline_at: Optional[datetime] = None


def effective_priority(entry, aging_seconds):
    return min(100, entry.priority + entry.wait_us // (aging_seconds * 1_000_000))


def protected(entry, ordering, starvation_seconds):
    return ordering in ("aging", "fair_share") and entry.wait_us >= starvation_seconds * 1_000_000


def order_key(entry, ordering, aging_seconds, starvation_seconds, scores):
    fifo = (entry.submitted_at, entry.job_id)
    if ordering == "fifo":
        return (0, *fifo)
    if protected(entry, ordering, starvation_seconds):
        return (0, *fifo)
    priority = entry.priority if ordering == "priority" else effective_priority(entry, aging_seconds)
    # Deadlines break equal priorities; protection and tenant entitlement come first.
    deadline = (entry.deadline_at is None, entry.deadline_at)
    if ordering == "fair_share":
        return (1, scores.get(entry.tenant_id, 0), -priority, deadline, *fifo)
    return (1, -priority, deadline, *fifo)


def dominant_score(resource_time, capacities, weight):
    """Dominant normalized resource-seconds per unit of tenant weight."""
    return max((used / capacity for used, capacity in zip(resource_time, capacities) if capacity), default=0) / weight


def device_order(device, request_vram, placement, compatible_demand):
    if placement == "first_fit":
        return (device["id"],)
    slack = device["allocatable_vram_bytes"] - request_vram
    if placement == "compatibility":
        return (compatible_demand, slack, device["id"])
    return (slack, device["id"])
