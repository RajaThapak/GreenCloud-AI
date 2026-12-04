"""Celery tasks for real AWS monitoring and orphan cleanup."""
import logging

from ..api.deps import get_cloud, make_manager
from ..celery_app import celery
from ..config import settings
from ..db import SessionLocal
from .monitor import monitor_all, reap_all

log = logging.getLogger(__name__)


def _skip() -> bool:
    if settings.cloud_provider != "aws":
        log.info("Background monitoring is only used with CLOUD_PROVIDER=aws")
        return True
    return False


@celery.task
def start_run(run_id: int):
    if _skip():
        return
    with SessionLocal.begin() as s:
        from sqlalchemy import select
        from ..models.execution import ExecutionRun
        run = s.get(ExecutionRun, run_id)
        if run:
            make_manager(s, get_cloud(s, run.user_id)).start(run_id)


@celery.task
def monitor_runs():
    if _skip():
        return 0
    with SessionLocal.begin() as s:
        return monitor_all(s, lambda org_id: make_manager(s, get_cloud(s, org_id)))


@celery.task
def reap_orphans():
    if _skip():
        return 0
    with SessionLocal.begin() as s:
        return reap_all(s, lambda org_id: make_manager(s, get_cloud(s, org_id)))
