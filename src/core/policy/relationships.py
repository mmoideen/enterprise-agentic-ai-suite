"""Viewer-to-target relationship resolution over the supervisory chain (PRD §3.3).

Structurally typed against anything exposing ``manager_id_of`` so this
module never imports ``core.data`` (built in a parallel workstream).
"""

from typing import Literal, Protocol

type Relationship = Literal["self", "report", "other"]

_MAX_CHAIN_DEPTH = 20


class SupervisoryStore(Protocol):
    """Anything that can answer "who is this worker's manager?"."""

    def manager_id_of(self, worker_id: str) -> str | None: ...


def resolve_relationship(store: SupervisoryStore, viewer_sub: str, target_sub: str) -> Relationship:
    """Resolve how *viewer_sub* relates to *target_sub*.

    ``report`` means the viewer appears anywhere in the target's upward
    management chain (direct or skip-level). The walk is cycle-guarded via
    a seen-set and capped at 20 hops; anything unresolved is ``other``.
    """
    if viewer_sub == target_sub:
        return "self"
    seen: set[str] = {target_sub}
    current = target_sub
    for _ in range(_MAX_CHAIN_DEPTH):
        manager = store.manager_id_of(current)
        if manager is None or manager in seen:
            return "other"
        if manager == viewer_sub:
            return "report"
        seen.add(manager)
        current = manager
    return "other"
