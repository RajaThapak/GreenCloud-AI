"""Organization-scoped monitoring and orphan cleanup."""
from __future__ import annotations

import logging

from sqlalchemy import select

from ..models.core import Workload
from ..models.execution import ExecutionRun
from .states import ACTIVE

log = logging.getLogger(__name__)


def monitor_all(session, manager_for_org, org_id: int | None = None) -> int:
    query = (
        select(ExecutionRun.id, Workload.org_id)
        .join(Workload, Workload.run_id == ExecutionRun.id)
        .where(ExecutionRun.status.in_(ACTIVE))
    )
    if org_id is not None:
        query = query.where(Workload.org_id == org_id)
    checked = 0
    for run_id, run_org in session.execute(query).all():
        try:
            manager_for_org(run_org).tick(run_id)
            checked += 1
        except Exception:
            log.exception("Monitoring run %s failed", run_id)
    return checked


def reap_all(session, manager_for_org) -> int:
    killed, seen = 0, set()
    for (org_id,) in session.execute(select(Workload.org_id).distinct()).all():
        try:
            manager = manager_for_org(org_id)
            if id(manager.cloud) in seen:
                continue
            seen.add(id(manager.cloud))
            killed += manager.reap()
        except Exception:
            log.exception("Reaping for organization %s failed", org_id)
    return killed
